#!/usr/bin/env bash
# One-time setup for the optional FunASR ASR engines (paraformer /
# sensevoice). The wbpinyin voice daemon stays dependency-free: FunASR
# runs in its own virtualenv as an HTTP sidecar
# (voice/wbpinyin_voice/funasr_server.py), selected via voice.json:
#   "asr_engine": "paraformer" | "sensevoice" | "whisper",
#   "funasr_python": "<repo>/third_party/paraformer-venv/bin/python"
# and activated with: systemctl --user restart wbpinyin-voice
#
# Idempotent: safe to re-run (existing venv/packages/models are kept).
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
VENV="$REPO/third_party/paraformer-venv"
PYVER=$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')

# 1. virtualenv support (Ubuntu names the package after the python version)
if ! python3 -c "import ensurepip" 2>/dev/null; then
    sudo apt-get install -y "python3${PYVER}-venv"
fi

# 2. virtualenv (kept if already present)
[ -x "$VENV/bin/python" ] || python3 -m venv "$VENV"

# 3. PyTorch with CUDA (the default PyPI linux wheel bundles the CUDA libs)
"$VENV/bin/pip" install -q --upgrade pip
"$VENV/bin/pip" install -q torch

# 4. FunASR stack (torchaudio provides the fbank backend funasr needs)
"$VENV/bin/pip" install -q funasr numpy torchaudio

# 5. Pre-download the models so the first start is fast. Separate processes
#    so each model's GPU memory is released before the next loads.
"$VENV/bin/python" -c "from funasr import AutoModel; \
AutoModel(model='paraformer-zh', punc_model='ct-punc', \
disable_update=True, device='cuda:0'); print('paraformer-zh + ct-punc ready')"
"$VENV/bin/python" -c "from funasr import AutoModel; \
AutoModel(model='iic/SenseVoiceSmall', disable_update=True, \
device='cuda:0'); print('SenseVoiceSmall ready')"

echo
echo "Setup complete. To enable, put in ~/.config/wbpinyin/voice.json:"
echo "  \"asr_engine\": \"paraformer\"  (or \"sensevoice\" / \"whisper\","
echo "  \"funasr_python\": \"$VENV/bin/python\""
echo "then: systemctl --user restart wbpinyin-voice"