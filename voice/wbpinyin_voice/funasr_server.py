"""FunASR transcription sidecar (paraformer / sensevoice / ...).

Runs in its own virtualenv (torch + funasr), separate from the lightweight
wbpinyin voice daemon; the daemon talks plain HTTP to it (POST /transcribe
with a raw WAV body, plain-text response) — the same sidecar pattern as
whisper-server. One script serves every FunASR-family engine; the daemon
picks model and options per the ``asr_engine`` config value.

Launch (from the funasr venv):
    funasr_server.py --port 27184 --model paraformer-zh \
        --punc ct-punc --vad fsmn-vad [--language zh] [--itn]
"""

import argparse
import os
import sys
import tempfile
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def _write_silent_wav(path, seconds=0.2, rate=16000):
    with wave.open(path, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b'\x00\x00' * int(rate * seconds))


def _load_model(name, punc, vad, device):
    from funasr import AutoModel
    kwargs = {'model': name, 'disable_update': True, 'device': device}
    if punc:
        kwargs['punc_model'] = punc
    if vad:
        kwargs['vad_model'] = vad
    try:
        return AutoModel(**kwargs)
    except Exception as e:  # noqa: BLE001
        if device == 'cpu':
            raise
        print(f'[funasr] device {device} failed ({e}); falling back '
              f'to cpu', file=sys.stderr, flush=True)
        kwargs['device'] = 'cpu'
        return AutoModel(**kwargs)


def main():
    ap = argparse.ArgumentParser(description='FunASR HTTP sidecar')
    ap.add_argument('--host', default='127.0.0.1')
    ap.add_argument('--port', type=int, default=27184)
    ap.add_argument('--model', default='paraformer-zh')
    ap.add_argument('--punc', default='ct-punc',
                    help="punctuation model name, '' disables")
    ap.add_argument('--vad', default='fsmn-vad',
                    help="VAD model name, '' disables; without it pure "
                         "silence hallucinates text")
    ap.add_argument('--language', default='',
                    help="ASR language code (e.g. zh); '' = model default")
    ap.add_argument('--itn', action='store_true',
                    help='inverse text normalization (SenseVoice)')
    ap.add_argument('--device', default='cuda:0')
    args = ap.parse_args()

    print(f'[funasr] loading {args.model} (punc={args.punc!r}, '
          f'vad={args.vad!r}, language={args.language!r}, itn={args.itn}, '
          f'device={args.device}) ...', file=sys.stderr, flush=True)
    model = _load_model(args.model, args.punc, args.vad, args.device)

    gen_kwargs = {}
    if args.language:
        gen_kwargs['language'] = args.language
    if args.itn:
        gen_kwargs['use_itn'] = True

    # warm up so the first real request is not slowed by lazy init
    with tempfile.NamedTemporaryFile(suffix='.wav') as tmp:
        _write_silent_wav(tmp.name)
        model.generate(input=tmp.name, **gen_kwargs)
    print('[funasr] ready', file=sys.stderr, flush=True)

    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == '/health':
                body = b'ok'
                self.send_response(200)
            else:
                body = b'not found'
                self.send_response(404)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if self.path != '/transcribe':
                self.send_response(404)
                self.send_header('Content-Length', '9')
                self.end_headers()
                self.wfile.write(b'not found')
                return
            length = int(self.headers.get('Content-Length', 0))
            data = self.rfile.read(length)
            text = ''
            path = None
            try:
                with tempfile.NamedTemporaryFile(
                        suffix='.wav', delete=False) as tmp:
                    tmp.write(data)
                    path = tmp.name
                with lock:
                    res = model.generate(input=path, **gen_kwargs)
                if res:
                    text = str(res[0].get('text', ''))
            except Exception as e:  # noqa: BLE001
                print(f'[funasr] transcribe error: {e}',
                      file=sys.stderr, flush=True)
            finally:
                if path:
                    try:
                        os.unlink(path)
                    except OSError:
                        pass
            body = text.encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):  # keep journald quiet per request
            pass

    ThreadingHTTPServer((args.host, args.port), Handler).serve_forever()


if __name__ == '__main__':
    main()