#!/usr/bin/env bash
# One-command voice input setup for wbpinyin (FunASR Paraformer engine).
# Run AFTER setup/install.sh. Installs the ASR sidecar venv (torch + funasr),
# downloads the Paraformer model (ModelScope — fast in mainland China),
# configures voice.json (asr_engine=paraformer) and enables the voice daemon.
#
# After it finishes:
#   - keyboard: hold Ctrl+Alt+V to speak (hotkey bound by install.sh)
#   - mouse button (optional): wbpinyin-voice probe --set
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# writable checkout -> venv inside it; system install (deb, read-only) -> user venv
if [ -w "$ROOT" ]; then
    VENV="$ROOT/third_party/paraformer-venv"
else
    VENV="$HOME/.local/lib/wbpinyin-voice-venv"
fi
PYVER=$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')

say()  { printf '\n\033[1m== %s ==\033[0m\n' "$*"; }
warn() { printf '\033[33mWARN:\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[31mERROR:\033[0m %s\n' "$*" >&2; exit 1; }

command -v python3 >/dev/null 2>&1 || die "python3 not found"
if [ ! -x "$HOME/.local/lib/wbpinyin/voice/wbpinyin-voice" ] && \
   [ ! -x /usr/bin/wbpinyin-voice ]; then
    die "voice files not installed (run setup/install.sh or install the deb)"
fi

# ------------------------------------------------------------------ venv
say "preparing python venv"
if ! python3 -c "import ensurepip" 2>/dev/null; then
    warn "python3-venv missing; installing via apt (needs sudo)"
    sudo apt-get install -y "python3${PYVER}-venv" 2>/dev/null \
        || sudo apt-get install -y python3-venv \
        || die "install python3-venv manually, then re-run"
fi
[ -x "$VENV/bin/python" ] || python3 -m venv "$VENV"

# ------------------------------------------------------------------ deps
say "installing torch + funasr (hundreds of MB to ~3 GB download)"
"$VENV/bin/pip" install -q --upgrade pip
if command -v nvidia-smi >/dev/null 2>&1; then
    echo "NVIDIA GPU detected -> CUDA-enabled torch"
    "$VENV/bin/pip" install -q torch torchaudio
else
    echo "No NVIDIA GPU -> CPU torch (smaller; slower inference)"
    "$VENV/bin/pip" install -q torch torchaudio \
        --index-url https://download.pytorch.org/whl/cpu \
        || "$VENV/bin/pip" install -q torch torchaudio
fi
"$VENV/bin/pip" install -q funasr numpy

# ------------------------------------------------------------------ model
say "downloading Paraformer model (ModelScope)"
"$VENV/bin/python" - <<'EOF'
from funasr import AutoModel
AutoModel(model='paraformer-zh', punc_model='ct-punc',
          disable_update=True, device='cpu')
print('paraformer-zh + ct-punc cached')
EOF

# ------------------------------------------------------------------ config
say "configuring voice.json"
mkdir -p "$HOME/.config/wbpinyin"
VENV_PY="$VENV/bin/python" python3 - <<'EOF'
import json, os
path = os.path.expanduser('~/.config/wbpinyin/voice.json')
cfg = {}
if os.path.exists(path):
    try:
        with open(path, encoding='utf-8') as f:
            cfg = json.load(f)
    except Exception:
        cfg = {}
cfg['asr_engine'] = 'paraformer'
cfg['funasr_python'] = os.environ['VENV_PY']
with open(path, 'w', encoding='utf-8') as f:
    json.dump(cfg, f, ensure_ascii=False, indent=2)
print(f'written: {path} (asr_engine=paraformer)')
EOF

# ------------------------------------------------------------------ service
say "enabling voice daemon"
mkdir -p "$HOME/.config/systemd/user"
cp "$ROOT/setup/wbpinyin-voice.service" \
   "$HOME/.config/systemd/user/wbpinyin-voice.service"
systemctl --user daemon-reload
systemctl --user enable wbpinyin-voice.service
systemctl --user restart wbpinyin-voice.service
sleep 2
systemctl --user is-active wbpinyin-voice.service >/dev/null \
    || die "daemon failed to start: journalctl --user -u wbpinyin-voice"
echo "voice daemon active"

say "done"
cat <<'EOF'
Voice input ready (Paraformer, hold-to-talk):
  keyboard : hold Ctrl+Alt+V, speak, release
  mouse    : optional — wbpinyin-voice probe --set to pick a button
  logs     : journalctl --user -u wbpinyin-voice
EOF