"""Microphone recording via a persistent PipeWire capture stream.

pw-record is spawned once at daemon start and runs continuously: while
idle, its chunks land in a small ring buffer (the pre-roll); while a
session is active they accumulate into the session buffer. This removes
the ~100-200 ms process-start dead zone that used to swallow the first
words after the button press; the pre-roll also keeps the audio from
just before the press.

Sessions are bracketed by start()/stop(); on_complete(wav, reason) is
always invoked from the reader thread, preserving the daemon's state
machine ordering (stopping -> transcribing).
"""

import array
import io
import math
import subprocess
import threading
import time
import wave
from collections import deque

_CHUNK_SECONDS = 0.1


def pcm_to_wav(pcm: bytes, rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def rms_s16(data: bytes) -> float:
    n = len(data) - len(data) % 2
    if n <= 0:
        return 0.0
    samples = array.array('h')
    samples.frombytes(data[:n])
    return math.sqrt(sum(s * s for s in samples) / len(samples))


class Recorder:
    """Persistent-capture recorder; see the module docstring."""

    def __init__(self, cfg, on_complete):
        self._cfg = cfg
        self._on_complete = on_complete
        self._proc = None
        self._thread = None
        self._lock = threading.Lock()
        self._shutting_down = False
        self._ring = deque()      # idle: last pre_roll seconds of chunks
        self._pcm = bytearray()   # active session audio
        self._session = None      # session state dict while recording
        self._pending = None      # (pcm, reason) awaiting delivery
        self.recording = False
        self.last_peak_rms = 0.0

    # -- capture stream ---------------------------------------------------

    def start_capture(self):
        """Spawn the persistent reader thread (call once at daemon start)."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._capture_loop,
                                        daemon=True)
        self._thread.start()

    def shutdown(self):
        self._shutting_down = True
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass

    def _capture_loop(self):
        while not self._shutting_down:
            try:
                self._proc = subprocess.Popen(
                    ['pw-record',
                     '--rate', str(int(self._cfg['sample_rate'])),
                     '--channels', '1', '--format', 's16', '-'],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            except (OSError, ValueError):
                time.sleep(1.0)
                continue
            self._read_stream()
            if self._shutting_down:
                break
            # the stream ended (device removal / suspend): respawn shortly;
            # ring and session state survive, so voice keeps working
            time.sleep(0.5)

    def _read_stream(self):
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        rate = int(self._cfg['sample_rate'])
        chunk_bytes = int(rate * _CHUNK_SECONDS) * 2
        threshold = float(self._cfg['silence_threshold'])
        ring_max = max(1, int(float(self._cfg.get('pre_roll', 0.3))
                              / _CHUNK_SECONDS))
        while not self._shutting_down:
            data = proc.stdout.read(chunk_bytes)
            if not data:
                break
            now = time.monotonic()
            with self._lock:
                if self._session is not None:
                    self._feed_session(now, threshold, data)
                if self._session is None:
                    # idle (or a session just closed): keep the tail only
                    self._ring.append(data)
                    while len(self._ring) > ring_max:
                        self._ring.popleft()
                pending, self._pending = self._pending, None
            if pending is not None:
                pcm, reason = pending
                wav = pcm_to_wav(pcm, rate) if pcm else b''
                try:
                    self._on_complete(wav, reason)
                except Exception:  # noqa: BLE001
                    pass

    def _feed_session(self, now, threshold, data):
        """Handle one chunk of the active session; caller holds the lock."""
        sess = self._session
        r = rms_s16(data)
        if r > sess['peak']:
            sess['peak'] = r
        t = now - sess['start_t']
        if r >= threshold:
            sess['last_voice'] = t
            self._pcm.extend(data)
        elif (t - sess['last_voice'] >= sess['silence_limit']
                and t >= sess['min_dur']):
            self._close_session('silence')
        elif t >= sess['max_dur']:
            self._close_session('max')
        else:
            self._pcm.extend(data)

    # -- sessions ----------------------------------------------------------

    def start(self, silence_timeout=None):
        """Begin a session (button press); pre-roll audio is included."""
        with self._lock:
            if self._session is not None:
                return False
            pcm = bytearray()
            for chunk in self._ring:
                pcm.extend(chunk)
            self._ring.clear()
            self._session = {
                'start_t': time.monotonic(),
                'last_voice': 0.0,
                'peak': 0.0,
                'silence_limit': float(
                    silence_timeout if silence_timeout is not None
                    else self._cfg['silence_timeout']),
                'min_dur': float(self._cfg['min_duration']),
                'max_dur': float(self._cfg['max_duration']),
            }
            self._pcm = pcm
            self.recording = True
            return True

    def stop(self):
        """End a session (button release); delivery is asynchronous via
        the reader thread so the daemon state machine keeps its ordering."""
        with self._lock:
            if self._session is None:
                return False
            self._close_session('manual')
            return True

    def snapshot(self):
        """Audio collected so far in the active session (live preview);
        b'' when no session is running."""
        with self._lock:
            if self._session is None:
                return b''
            return bytes(self._pcm)

    def _close_session(self, reason):
        """Caller holds the lock; queue audio for reader-thread delivery."""
        sess = self._session
        if sess is None:
            return
        self._session = None
        self.recording = False
        self.last_peak_rms = sess['peak']
        pcm, self._pcm = bytes(self._pcm), bytearray()
        self._pending = (pcm, reason)