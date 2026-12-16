"""ASR engine lifecycle and transcription clients (HTTP, localhost).

Engines are pluggable sidecar servers selected via the ``asr_engine``
config key:

- ``whisper``: whisper-server (whisper.cpp), multipart POST /inference
- ``paraformer`` / ``sensevoice``: funasr_server.py sidecar (FunASR in
  its own venv), raw-WAV POST /transcribe — one script serves the whole
  FunASR family; the engine value picks model and options

Both return plain text; shared preprocessing (quiet-clip gain) and the
degenerate-output filter apply to every engine. Adding a FunASR-family
engine means one config entry; a new family means one sidecar script.
"""

import array
import io
import os
import socket
import subprocess
import threading
import time
import urllib.request
import uuid
import wave

from .recorder import pcm_to_wav, rms_s16


class AsrError(RuntimeError):
    pass


def _degenerate(text):
    """True for empty or repetition-style hallucination output
    (e.g. subtitle spam like 订阅订阅订阅订阅)."""
    t = text.strip()
    if not t:
        return True
    n = len(t)
    for k in range(1, n // 3 + 1):
        if n % k == 0 and n // k >= 3 and t == t[:k] * (n // k):
            return True
    return False


class Asr:
    def __init__(self, cfg, log=None):
        self.cfg = cfg
        self._log = log or (lambda msg: None)
        self.engine = str(cfg.get('asr_engine', 'whisper')).strip().lower()
        self._proc = None
        self._lock = threading.Lock()
        self._funasr_script = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            'funasr_server.py')

    # -- server lifecycle ------------------------------------------------

    def _host(self):
        return str(self.cfg.get('host', '127.0.0.1'))

    def _port(self):
        if self.engine in ('paraformer', 'sensevoice'):
            return int(self.cfg.get('funasr_port', 27184))
        return int(self.cfg.get('port', 27183))

    def _base_url(self):
        return f"http://{self._host()}:{self._port()}"

    def _ready(self, timeout=1.0):
        try:
            with socket.create_connection(
                    (self._host(), self._port()), timeout=timeout):
                return True
        except OSError:
            return False

    def ensure_server(self, timeout=None):
        """Start the selected engine's server if needed; return True once it
        accepts connections. Both sidecars load the model before listening,
        so ready == model loaded."""
        if self.engine in ('paraformer', 'sensevoice'):
            return self._ensure_funasr(timeout)
        return self._ensure_whisper(timeout)

    def _ensure_whisper(self, timeout=None):
        timeout = timeout or float(self.cfg.get('server_timeout', 60.0))
        with self._lock:
            if self._ready():
                return True
            if self._proc is not None and self._proc.poll() is None:
                return self._wait_ready(timeout)
            bin_path = self.cfg.get('server_bin', '')
            model = self.cfg.get('model', '')
            if not bin_path or not os.path.exists(bin_path):
                self._log(f'asr: whisper-server not found ({bin_path!r})')
                return False
            if not model or not os.path.exists(model):
                self._log(f'asr: model not found ({model!r})')
                return False
            cmd = [bin_path, '-m', model,
                   '--host', self._host(), '--port', str(self._port()),
                   '-l', str(self.cfg.get('language', 'auto'))]
            prompt = str(self.cfg.get('asr_prompt', '')).strip()
            if prompt:
                cmd += ['--prompt', prompt]
            vad_model = self.cfg.get('vad_model', '')
            if self.cfg.get('vad', True) and vad_model and os.path.exists(vad_model):
                cmd += ['--vad', '-vm', vad_model]
                vad_threshold = self.cfg.get('vad_threshold')
                if vad_threshold is not None:
                    cmd += ['--vad-threshold', str(vad_threshold)]
            public_dir = self.cfg.get('public_dir', '')
            if public_dir and os.path.isdir(public_dir):
                cmd += ['--public', public_dir]
            self._log('asr: starting whisper-server ...')
            self._proc = subprocess.Popen(
                cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return self._wait_ready(timeout)

    def _funasr_model(self):
        if self.engine == 'sensevoice':
            return str(self.cfg.get('sensevoice_model', 'iic/SenseVoiceSmall'))
        return str(self.cfg.get('paraformer_model', 'paraformer-zh'))

    def _ensure_funasr(self, timeout=None):
        timeout = timeout or float(self.cfg.get('funasr_timeout', 180.0))
        with self._lock:
            if self._ready():
                return True
            if self._proc is not None and self._proc.poll() is None:
                return self._wait_ready(timeout)
            py = str(self.cfg.get('funasr_python', ''))
            if not py or not os.path.exists(py):
                self._log('asr: funasr venv python not configured '
                          '(set funasr_python in voice.json)')
                return False
            if not os.path.exists(self._funasr_script):
                self._log('asr: funasr sidecar script missing '
                          f'({self._funasr_script!r})')
                return False
            cmd = [py, self._funasr_script,
                   '--host', self._host(), '--port', str(self._port()),
                   '--model', self._funasr_model(),
                   '--punc', str(self.cfg.get('funasr_punc', 'ct-punc')),
                   '--vad', str(self.cfg.get('funasr_vad', 'fsmn-vad'))]
            if self.engine == 'sensevoice':
                language = str(self.cfg.get('sensevoice_language', 'zh'))
                if language:
                    cmd += ['--language', language]
                if self.cfg.get('sensevoice_itn', True):
                    cmd += ['--itn']
            self._log(f'asr: starting funasr sidecar '
                      f'({self._funasr_model()}) ...')
            # stderr stays inherited: model load progress/errors reach journald
            self._proc = subprocess.Popen(cmd, stdout=None, stderr=None)
            return self._wait_ready(timeout)

    def _wait_ready(self, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._proc is not None and self._proc.poll() is not None:
                self._log(f'asr: {self.engine} server exited during startup')
                self._proc = None
                return False
            if self._ready(timeout=2):
                self._log(f'asr: {self.engine} server ready')
                return True
            time.sleep(0.3)
        return False

    def stop_server(self):
        with self._lock:
            proc, self._proc = self._proc, None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()

    # -- transcription ----------------------------------------------------

    def _boost_quiet(self, wav: bytes):
        """Scale up clips recorded too quiet.

        On this laptop mic, quiet speech peaks around 184-313 RMS and
        decodes into homophone errors, while ~865 decodes cleanly; clips
        below the target are boosted (capped) toward it before inference.
        """
        target = float(self.cfg.get('gain_target_rms', 800))
        max_gain = float(self.cfg.get('gain_max', 6.0))
        if len(wav) < 44 + 3200 or wav[:4] != b'RIFF':
            return wav
        try:
            with wave.open(io.BytesIO(wav), 'rb') as w:
                rate = w.getframerate()
                pcm = w.readframes(w.getnframes())
        except (wave.Error, EOFError):
            return wav
        chunk = max(2, int(rate * 0.1) * 2)
        peak = 0.0
        for i in range(0, len(pcm) - chunk + 1, chunk):
            r = rms_s16(pcm[i:i + chunk])
            if r > peak:
                peak = r
        if peak <= 0 or peak >= target:
            return wav
        gain = min(target / peak, max_gain)
        n = len(pcm) - len(pcm) % 2
        samples = array.array('h')
        samples.frombytes(pcm[:n])
        boosted = array.array('h', [
            max(-32768, min(32767, int(s * gain))) for s in samples])
        self._log(f'audio boosted x{gain:.1f} (peak_rms {peak:.0f} '
                  f'-> target {target:.0f})')
        return pcm_to_wav(boosted.tobytes(), rate)

    def transcribe(self, wav_bytes: bytes):
        """Transcribe 16k mono WAV bytes; returns recognized text ('' if none)."""
        if not wav_bytes:
            return ''
        wav_bytes = self._boost_quiet(wav_bytes)
        if self.engine in ('paraformer', 'sensevoice'):
            text = self._funasr_infer(wav_bytes)
        else:
            text = self._whisper_infer(wav_bytes)
        text = text.strip()
        return '' if _degenerate(text) else text

    def _whisper_infer(self, wav_bytes: bytes) -> str:
        if not self.ensure_server():
            raise AsrError('ASR server unavailable')
        boundary = uuid.uuid4().hex
        lang = str(self.cfg.get('language', 'auto'))
        body = b''
        for name, value in (('language', lang), ('response_format', 'text')):
            body += (f'--{boundary}\r\n'
                     f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                     f'{value}\r\n').encode()
        body += (f'--{boundary}\r\n'
                 f'Content-Disposition: form-data; name="file"; '
                 f'filename="clip.wav"\r\n'
                 f'Content-Type: audio/wav\r\n\r\n').encode()
        body += wav_bytes + b'\r\n'
        body += f'--{boundary}--\r\n'.encode()
        req = urllib.request.Request(
            self._base_url() + '/inference', data=body,
            headers={'Content-Type': f'multipart/form-data; boundary={boundary}'})
        try:
            with urllib.request.urlopen(req, timeout=180) as resp:
                return resp.read().decode('utf-8', 'replace')
        except Exception as e:  # noqa: BLE001
            raise AsrError(f'transcription failed: {e}') from e

    def _funasr_infer(self, wav_bytes: bytes) -> str:
        if not self.ensure_server():
            raise AsrError('funasr sidecar unavailable')
        req = urllib.request.Request(
            self._base_url() + '/transcribe', data=wav_bytes,
            headers={'Content-Type': 'audio/wav'})
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                return resp.read().decode('utf-8', 'replace')
        except Exception as e:  # noqa: BLE001
            raise AsrError(f'funasr transcription failed: {e}') from e

    def transcribe_file(self, path: str):
        with open(path, 'rb') as f:
            data = f.read()
        # accept raw s16le by wrapping into WAV when the file has no RIFF header
        if not data[:4] == b'RIFF':
            data = pcm_to_wav(data, int(self.cfg.get('sample_rate', 16000)))
        return self.transcribe(data)