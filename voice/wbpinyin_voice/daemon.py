"""wbpinyin voice daemon.

Flow: Toggle (CLI / engine hotkey) -> record from the default mic
-> auto-stop on silence -> whisper-server (local, GPU) -> inject the text
into the focused application through the wbpinyin IBus engine.

If the engine is not the active input method, the daemon temporarily
activates it, commits the text and restores the previous engine.

Endpoints: unix socket daemon.sock (JSON lines): toggle / status / transcribe.
Outgoing: engine.sock insert (see wbpinyin_voice.ipc).
"""

import math
import os
import signal
import subprocess
import sys
import threading
import time
import wave

from gi.repository import GLib

from . import config
from .asr import Asr, AsrError
from .evdev_mouse import MouseKeyListener, button_label
from .ipc import DAEMON_SOCK, ENGINE_SOCK, UnixLineServer, unix_call
from .recorder import Recorder, pcm_to_wav

_LOG_DOMAIN = 'wbpinyin-voice'
# one physical Ctrl+Alt+V press can arrive twice (GNOME global shortcut and
# the engine's in-process handler); collapse near-simultaneous duplicates
_TOGGLE_DEBOUNCE_SECONDS = 0.3


def _log(msg, level=GLib.LogLevelFlags.LEVEL_INFO):
    # journald captures the daemon's stderr
    print(f'[{_LOG_DOMAIN}] {msg}', file=sys.stderr, flush=True)


def _make_beep(path, freq, ms=80, volume=0.35):
    rate = 48000
    n = int(rate * ms / 1000)
    frames = bytearray()
    for i in range(n):
        env = min(1.0, i / 240, (n - i) / 240)
        val = int(volume * env * 32767 * math.sin(2 * math.pi * freq * i / rate))
        frames += int(val).to_bytes(2, 'little', signed=True)
    with wave.open(path, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(frames))


class VoiceDaemon:
    def __init__(self):
        self.cfg = config.load()
        self.asr = Asr(self.cfg, log=_log)
        self.state = 'idle'  # idle | recording | stopping | transcribing
        self.last_error = ''
        self._last_toggle = 0.0
        self._lock = threading.Lock()
        self.recorder = Recorder(self.cfg, self._on_recording_complete)
        self._beeps = self._prepare_beeps()
        self.ipc = UnixLineServer(DAEMON_SOCK, self._on_ipc)
        self._mouse = MouseKeyListener(
            self.cfg, self._mouse_press, self._mouse_release, log=_log)

    # -- setup ------------------------------------------------------------

    def _prepare_beeps(self):
        if not self.cfg.get('beep', True):
            return {}
        cache = os.path.join(
            os.environ.get('XDG_CACHE_HOME', os.path.expanduser('~/.cache')),
            'wbpinyin')
        os.makedirs(cache, exist_ok=True)
        try:
            start = os.path.join(cache, 'beep-start.wav')
            stop = os.path.join(cache, 'beep-stop.wav')
            if not os.path.exists(start):
                _make_beep(start, 880)
            if not os.path.exists(stop):
                _make_beep(stop, 587)
            return {'start': start, 'stop': stop}
        except OSError as e:
            _log(f'beep preparation failed: {e}',
                 GLib.LogLevelFlags.LEVEL_WARNING)
            return {}

    def _play(self, name):
        path = self._beeps.get(name)
        if not path:
            return
        try:
            subprocess.Popen(['pw-play', path], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        except OSError:
            pass

    def warm_asr(self):
        """Preload the model in the background at service start."""
        threading.Thread(target=self.asr.ensure_server, daemon=True).start()

    # -- main ---------------------------------------------------------------

    def run(self):
        # refuse to double-start (a stale daemon would own the socket)
        probe = unix_call(DAEMON_SOCK, {'cmd': 'status'}, timeout=1.0)
        if probe.get('state'):
            _log('another voice daemon is already running; exiting')
            sys.exit(0)
        self.ipc.start()
        signal.signal(signal.SIGTERM, self._on_term)
        signal.signal(signal.SIGINT, self._on_term)
        if self.cfg.get('mouse_enabled', True):
            self._mouse.start()
        self.recorder.start_capture()
        self.warm_asr()
        _log('daemon started')
        GLib.MainLoop().run()

    def _on_term(self, signum, frame):
        _log('terminating')
        self._mouse.stop()
        self.recorder.shutdown()
        self.asr.stop_server()
        os._exit(0)

    # -- mouse hold-to-talk -------------------------------------------------

    def _mouse_press(self):
        # works regardless of which input method is active (the daemon reads
        # the mouse directly); insertion falls back to engine switching
        self.start()

    def _mouse_release(self):
        self.stop()

    def _on_ipc(self, sock, obj):
        cmd = obj.get('cmd')
        if cmd == 'toggle':
            return {'state': self.toggle()}
        if cmd == 'start':
            return {'state': self.start()}
        if cmd == 'stop':
            return {'state': self.stop()}
        if cmd == 'status':
            return {'state': self.state, 'error': self.last_error}
        if cmd == 'transcribe':
            path = obj.get('path', '')
            try:
                return {'text': self.asr.transcribe_file(path)}
            except (AsrError, OSError) as e:
                self.last_error = str(e)
                return {'text': '', 'error': str(e)}
        return {'error': f'unknown command: {cmd}'}

    # -- state machine ------------------------------------------------------

    def _begin(self, silence_timeout):
        if not self.recorder.start(silence_timeout=silence_timeout):
            self.last_error = 'recorder failed to start'
            return 'error'
        self.state = 'recording'
        self.last_error = ''
        self._play('start')
        if self.cfg.get('voice_preview', True):
            threading.Thread(target=self._preview_loop, daemon=True).start()
        _log('recording started')
        return 'recording'

    def _end(self):
        self.recorder.stop()
        self.state = 'stopping'
        self._play('stop')
        _log('recording stopped')
        return 'stopping'

    def _preview_loop(self):
        """Live preview while holding (边说边上屏): every preview_interval
        seconds transcribe the audio collected so far and show it as engine
        preedit; the final pass after release commits the definitive text."""
        interval = float(self.cfg.get('preview_interval', 1.5))
        rate = int(self.cfg['sample_rate'])
        min_bytes = int(rate * float(
            self.cfg.get('preview_min_seconds', 1.0))) * 2
        while self.state == 'recording':
            time.sleep(interval)
            if self.state != 'recording':
                break
            pcm = self.recorder.snapshot()
            if len(pcm) < min_bytes:
                continue
            try:
                text = self.asr.transcribe(pcm_to_wav(pcm, rate))
            except Exception:  # noqa: BLE001
                continue
            if text and self.state == 'recording':
                try:
                    resp = unix_call(ENGINE_SOCK,
                                     {'cmd': 'preview', 'text': text},
                                     timeout=8.0)
                    _log(f'preview sent: {text[:30]!r} ok={resp.get("ok")}')
                except Exception as e:  # noqa: BLE001
                    _log(f'preview send failed: {e}')

    def toggle(self):
        with self._lock:
            now = time.monotonic()
            if now - self._last_toggle < _TOGGLE_DEBOUNCE_SECONDS:
                _log(f'duplicate toggle ignored (state={self.state})')
                return self.state
            self._last_toggle = now
            if self.state == 'idle':
                return self._begin(float(self.cfg['silence_timeout']))
            if self.state == 'recording':
                return self._end()
            return self.state  # busy: ignore

    def start(self):
        """Hold-to-talk: begin recording with the generous silence backstop.
        Idempotent: a second start while recording is ignored."""
        with self._lock:
            if self.state == 'idle':
                return self._begin(float(self.cfg['hold_silence_timeout']))
            return self.state

    def stop(self):
        """Hold-to-talk: end the current recording."""
        with self._lock:
            if self.state == 'recording':
                return self._end()
            return self.state

    def _on_recording_complete(self, wav, reason):
        # runs on the recorder thread
        _log(f'recording ended ({reason}, {len(wav)} bytes, '
             f'peak_rms={self.recorder.last_peak_rms:.0f}, '
             f'voice_threshold={self.cfg["silence_threshold"]})')
        if len(wav) <= 44 + 12800:  # under ~0.4s: key tap / noise, skip ASR
            with self._lock:
                self.state = 'idle'
            return
        with self._lock:
            self.state = 'transcribing'
        threading.Thread(target=self._finalize, args=(wav,), daemon=True).start()

    def _finalize(self, wav):
        try:
            text = self.asr.transcribe(wav)
            if text:
                self._insert(text)
            else:
                self.last_error = 'no speech recognized'
                _log('empty transcript', GLib.LogLevelFlags.LEVEL_WARNING)
        except AsrError as e:
            self.last_error = str(e)
            _log(str(e), GLib.LogLevelFlags.LEVEL_ERROR)
        except Exception as e:  # noqa: BLE001
            self.last_error = f'unexpected: {e}'
            _log(f'transcription pipeline failed: {e}',
                 GLib.LogLevelFlags.LEVEL_ERROR)
        finally:
            with self._lock:
                self.state = 'idle'
            # clear any leftover live preview (also covers empty transcripts)
            try:
                unix_call(ENGINE_SOCK, {'cmd': 'preview', 'text': ''},
                          timeout=2.0)
            except Exception:  # noqa: BLE001
                pass

    # -- text injection -----------------------------------------------------

    def _insert(self, text):
        _log(f'inserting: {text[:60]}')
        if self._engine_insert(text):
            return True
        return self._insert_via_engine_switch(text)

    def _engine_insert(self, text):
        resp = unix_call(ENGINE_SOCK, {'cmd': 'insert', 'text': text},
                         timeout=3.0)
        return bool(resp.get('ok'))

    def _insert_via_engine_switch(self, text):
        """Engine not focused: activate it briefly, commit, restore."""
        eng = self.cfg.get('engine_name', 'wbpinyin')
        prev = self._current_engine()
        if prev is None:
            self.last_error = 'cannot query current ibus engine'
            return False
        if prev != eng:
            self._set_engine(eng)
            if not self._wait_engine(eng, 3.0):
                self.last_error = f'engine {eng} did not activate'
                self._set_engine(prev)
                return False
            time.sleep(0.15)
        ok = self._engine_insert(text)
        if not ok:
            self.last_error = 'engine committed nothing'
        if prev != eng:
            self._set_engine(prev)
        return ok

    def _current_engine(self):
        try:
            out = subprocess.run(['ibus', 'engine'], capture_output=True,
                                 text=True, timeout=3)
            name = out.stdout.strip().splitlines()[-1].strip() \
                if out.stdout.strip() else ''
            return name or None
        except (subprocess.SubprocessError, OSError, IndexError):
            return None

    def _set_engine(self, name):
        try:
            subprocess.run(['ibus', 'engine', name], capture_output=True,
                           timeout=3)
        except (subprocess.SubprocessError, OSError):
            pass

    def _wait_engine(self, name, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._current_engine() == name:
                return True
            time.sleep(0.1)
        return False


def main():
    VoiceDaemon().run()


if __name__ == '__main__':
    main()