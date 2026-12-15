"""whisper-server lifecycle and transcription client (HTTP, localhost)."""

import os
import socket
import subprocess
import threading
import time
import urllib.request
import uuid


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
        self._proc = None
        self._lock = threading.Lock()

    # -- server lifecycle ------------------------------------------------

    def _base_url(self):
        return f"http://{self.cfg['host']}:{self.cfg['port']}"

    def _ready(self, timeout=1.0):
        try:
            with socket.create_connection(
                    (self.cfg['host'], int(self.cfg['port'])), timeout=timeout):
                return True
        except OSError:
            return False

    def ensure_server(self, timeout=None):
        """Start the server if needed; return True once it accepts connections.
        The server loads the model before listening, so ready == model loaded."""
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
                   '--host', self.cfg['host'], '--port', str(self.cfg['port']),
                   '-l', str(self.cfg.get('language', 'auto'))]
            vad_model = self.cfg.get('vad_model', '')
            if self.cfg.get('vad', True) and vad_model and os.path.exists(vad_model):
                cmd += ['--vad', '-vm', vad_model]
            public_dir = self.cfg.get('public_dir', '')
            if public_dir and os.path.isdir(public_dir):
                cmd += ['--public', public_dir]
            self._log('asr: starting whisper-server ...')
            self._proc = subprocess.Popen(
                cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return self._wait_ready(timeout)

    def _wait_ready(self, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._proc is not None and self._proc.poll() is not None:
                self._log('asr: whisper-server exited during startup')
                self._proc = None
                return False
            if self._ready(timeout=2):
                self._log('asr: server ready')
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

    def transcribe(self, wav_bytes: bytes):
        """Transcribe 16k mono WAV bytes; returns recognized text ('' if none)."""
        if not wav_bytes:
            return ''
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
                text = resp.read().decode('utf-8', 'replace')
        except Exception as e:  # noqa: BLE001
            raise AsrError(f'transcription failed: {e}') from e
        text = text.strip()
        return '' if _degenerate(text) else text

    def transcribe_file(self, path: str):
        with open(path, 'rb') as f:
            data = f.read()
        # accept raw s16le by wrapping into WAV when the file has no RIFF header
        if not data[:4] == b'RIFF':
            from .recorder import pcm_to_wav
            data = pcm_to_wav(data, int(self.cfg.get('sample_rate', 16000)))
        return self.transcribe(data)