"""Microphone recording via PipeWire, started on demand.

Recording begins when the voice key is pressed and ends on release: the
microphone is open only during an actual session. This is the
privacy-first default for the public release — no always-on capture, no
permanent mic indicator. The press-to-capture latency is the PipeWire
stream start (tens of ms, measured); the start beep cues the user, and
VAD/gain preprocessing compensate for quiet onsets.
"""

import array
import io
import math
import subprocess
import threading
import time
import wave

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
    """Records from the default microphone on demand; on_complete(wav_bytes,
    reason) is invoked from the reader thread when recording ends."""

    def __init__(self, cfg, on_complete):
        self._cfg = cfg
        self._on_complete = on_complete
        self._proc = None
        self._pcm = bytearray()
        self._stop_event = threading.Event()
        self._thread = None
        self._silence_override = None
        self.recording = False
        self.last_peak_rms = 0.0

    def start(self, silence_timeout=None):
        """Spawn the capture stream now; False if a session is running."""
        if self.recording:
            return False
        rate = int(self._cfg['sample_rate'])
        self._silence_override = silence_timeout
        self._proc = subprocess.Popen(
            ['pw-record', '--rate', str(rate), '--channels', '1',
             '--format', 's16', '-'],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self._pcm = bytearray()
        self._stop_event.clear()
        self.recording = True
        self._thread = threading.Thread(target=self._run, args=(rate,),
                                        daemon=True)
        self._thread.start()
        return True

    def stop(self):
        """Request a stop; the reader thread delivers the audio via callback."""
        if not self.recording:
            return False
        self._stop_event.set()
        self._terminate()
        return True

    def snapshot(self):
        """Audio collected so far in the active session (live preview).

        A plain bytes() copy of the bytearray is atomic under the GIL, so
        the preview thread can sample it while the reader extends it.
        """
        return bytes(self._pcm)

    def _terminate(self):
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass

    def _run(self, rate):
        chunk_bytes = int(rate * _CHUNK_SECONDS) * 2
        threshold = float(self._cfg['silence_threshold'])
        silence_limit = (float(self._silence_override)
                         if self._silence_override is not None
                         else float(self._cfg['silence_timeout']))
        min_dur = float(self._cfg['min_duration'])
        max_dur = float(self._cfg['max_duration'])
        reason = 'manual'
        start_t = time.monotonic()
        last_voice = 0.0
        peak = 0.0
        try:
            while not self._stop_event.is_set():
                data = self._proc.stdout.read(chunk_bytes)
                if not data:
                    break
                self._pcm.extend(data)
                now = time.monotonic() - start_t
                r = rms_s16(data)
                if r > peak:
                    peak = r
                if r >= threshold:
                    last_voice = now
                elif now - last_voice >= silence_limit and now >= min_dur:
                    reason = 'silence'
                    break
                if now >= max_dur:
                    reason = 'max'
                    break
        finally:
            self.recording = False
            self.last_peak_rms = peak
            self._terminate()
            proc = self._proc
            if proc is not None:
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
            pcm = bytes(self._pcm)
            self._pcm = bytearray()
            wav = pcm_to_wav(pcm, rate) if pcm else b''
            try:
                self._on_complete(wav, reason)
            except Exception:  # noqa: BLE001
                pass