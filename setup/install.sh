#!/bin/bash
# Install wbpinyin for the current user:
#   - IBus engine (Wubi 86 + Pinyin mixed input)
#   - Voice daemon (local whisper.cpp ASR) + systemd user service
#   - GNOME input source entry + Ctrl+Alt+V voice hotkey
# Idempotent: safe to re-run after changes.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LIBDIR="$HOME/.local/lib/wbpinyin"
BINDIR="$HOME/.local/bin"
COMPONENT_XML="/usr/share/ibus/component/wbpinyin.xml"
ENGINE_ID="wbpinyin"
SERVICE_DST="$HOME/.config/systemd/user/wbpinyin-voice.service"
VOICE_HOTKEY='<Control><Alt>v'

say()  { printf '\n\033[1m== %s ==\033[0m\n' "$*"; }
warn() { printf '\033[33mWARN:\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[31mERROR:\033[0m %s\n' "$*" >&2; exit 1; }

# ------------------------------------------------------------------ deps
say "checking dependencies"
python3 - <<'PYEOF' || die "python3-gi with IBus bindings missing (apt install python3-gi)"
import gi
gi.require_version('IBus', '1.0')
from gi.repository import IBus  # noqa: F401
PYEOF
for tool in pw-record pw-play ibus gsettings; do
    command -v "$tool" >/dev/null 2>&1 || warn "$tool not found; related features may not work"
done

# ------------------------------------------------------------------ dicts
say "preparing dictionaries"
if [ ! -f "$ROOT/engine/wbpinyin/dictdata/wubi.dat" ] || \
   [ ! -f "$ROOT/engine/wbpinyin/dictdata/pinyin.dat" ]; then
    bash "$ROOT/setup/fetch-data.sh"
    python3 "$ROOT/engine/build/build_dicts.py"
fi
python3 "$ROOT/engine/tests/test_dicts.py" >/dev/null || die "dictionary tests failed"
python3 "$ROOT/engine/tests/test_engine.py" >/dev/null || die "engine tests failed"
echo "dictionaries + engine tests OK"

# ------------------------------------------------------------------ files
say "installing files to $LIBDIR"
mkdir -p "$LIBDIR/engine" "$LIBDIR/voice" "$BINDIR"
rm -rf "$LIBDIR/engine" "$LIBDIR/voice"
mkdir -p "$LIBDIR/engine" "$LIBDIR/voice"
cp -r "$ROOT/engine/wbpinyin" "$LIBDIR/engine/wbpinyin"
cp "$ROOT/engine/ibus-engine-wbpinyin" "$ROOT/engine/icon.svg" "$LIBDIR/engine/"
cp -r "$ROOT/voice/wbpinyin_voice" "$LIBDIR/voice/wbpinyin_voice"
cp "$ROOT/voice/wbpinyin-voice" "$LIBDIR/voice/wbpinyin-voice"
chmod +x "$LIBDIR/engine/ibus-engine-wbpinyin" "$LIBDIR/voice/wbpinyin-voice"
ln -sf "$LIBDIR/voice/wbpinyin-voice" "$BINDIR/wbpinyin-voice"
[ -f "$ROOT/README.md" ] && cp "$ROOT/README.md" "$LIBDIR/README.md"

# ------------------------------------------------------------------ voice config
say "writing voice config"
SERVER_BIN="$ROOT/third_party/whisper.cpp/build/bin/whisper-server"
MODEL="$ROOT/third_party/models/ggml-large-v3-turbo.bin"
PUBLIC_DIR="$ROOT/third_party/whisper.cpp/examples/server/public"
VAD_MODEL="$ROOT/third_party/whisper.cpp/models/for-tests-silero-v6.2.0-ggml.bin"
VOICE_OK=1
if [ ! -x "$SERVER_BIN" ]; then
    warn "whisper-server not built at $SERVER_BIN (voice input disabled until built)"
    VOICE_OK=0
fi
if [ ! -f "$MODEL" ]; then
    warn "model not found at $MODEL (voice input disabled)"
    VOICE_OK=0
fi
mkdir -p "$HOME/.config/wbpinyin"
export SERVER_BIN MODEL PUBLIC_DIR VAD_MODEL
python3 - <<'PYEOF'
import json, os
path = os.path.expanduser('~/.config/wbpinyin/voice.json')
cfg = {}
if os.path.exists(path):
    try:
        with open(path, encoding='utf-8') as f:
            cfg = json.load(f)
    except Exception:
        cfg = {}
cfg['server_bin'] = os.environ['SERVER_BIN']
cfg['model'] = os.environ['MODEL']
cfg['public_dir'] = os.environ['PUBLIC_DIR']
cfg['vad_model'] = os.environ['VAD_MODEL']
with open(path, 'w', encoding='utf-8') as f:
    json.dump(cfg, f, ensure_ascii=False, indent=2)
print(f'config written: {path}')
PYEOF

# ------------------------------------------------------------------ ibus component
say "installing ibus component definition"
TMP_XML="$(mktemp)"
sed "s|@LIBDIR@|$LIBDIR|g" "$ROOT/engine/component/wbpinyin.xml.in" > "$TMP_XML"
sudo install -D -m 644 "$TMP_XML" "$COMPONENT_XML"
rm -f "$TMP_XML"
echo "$COMPONENT_XML installed"

# ------------------------------------------------------------------ voice service
if [ "$VOICE_OK" = 1 ]; then
    say "installing voice daemon service"
    mkdir -p "$HOME/.config/systemd/user"
    cp "$ROOT/setup/wbpinyin-voice.service" "$SERVICE_DST"
    systemctl --user daemon-reload
    systemctl --user enable wbpinyin-voice.service
    systemctl --user restart wbpinyin-voice.service
    sleep 1
    systemctl --user is-active wbpinyin-voice.service >/dev/null \
        && echo "voice daemon active" \
        || warn "voice daemon failed to start (journalctl --user -u wbpinyin-voice)"
else
    say "skipping voice service (ASR not ready)"
    echo "Voice input needs an ASR engine; one-command setup (FunASR Paraformer:"
    echo "venv + model download + config + service):  setup/setup-voice.sh"
fi

# ------------------------------------------------------------------ input source
say "adding GNOME input source"
python3 - <<'PYEOF'
import ast, subprocess, sys
key = 'org.gnome.desktop.input-sources'
cur = subprocess.run(['gsettings', 'get', key, 'sources'],
                     capture_output=True, text=True, check=True).stdout.strip()
sources = ast.literal_eval(cur)
entry = ('ibus', 'wbpinyin')
if entry in sources:
    print('input source already present')
    sys.exit(0)
idx = 0
for i, s in enumerate(sources):
    if s[0] == 'xkb':
        idx = i + 1
sources.insert(idx, entry)
fmt = '[' + ', '.join(f"({s[0]!r}, {s[1]!r})" for s in sources) + ']'
subprocess.run(['gsettings', 'set', key, 'sources', fmt], check=True)
print(f'added {entry}')
PYEOF

# ------------------------------------------------------------------ voice hotkey
say "setting voice hotkey ($VOICE_HOTKEY)"
python3 - <<'PYEOF'
import ast, os, subprocess
BASE = 'org.gnome.settings-daemon.plugins.media-keys'
CLI = os.path.expanduser('~/.local/bin/wbpinyin-voice')
COMMAND = f'{CLI} toggle'
BINDING = '<Control><Alt>v'
NAME = 'wbpinyin 语音输入'

def get(path, key):
    r = subprocess.run(['gsettings', 'get',
                        f'{BASE}.custom-keybinding:{path}', key],
                       capture_output=True, text=True)
    if r.returncode != 0:
        return None
    v = r.stdout.strip()
    # gsettings prints strings quoted; unquote for comparison
    if v.startswith("'") and v.endswith("'"):
        v = v[1:-1]
    return v

cur = subprocess.run(['gsettings', 'get', BASE, 'custom-keybindings'],
                     capture_output=True, text=True, check=True).stdout.strip()
paths = ast.literal_eval(cur)

# reuse an existing entry pointing at our CLI, otherwise add a fresh one
target = None
for p in paths:
    if get(p, 'command') == COMMAND:
        target = p
        break
if target is None:
    i = 0
    while f'/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/custom{i}/' in paths:
        i += 1
    target = f'/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/custom{i}/'
    paths.append(target)
    subprocess.run(['gsettings', 'set', BASE, 'custom-keybindings',
                    '[' + ', '.join(f"'{p}'" for p in paths) + ']'], check=True)

for key, value in (('name', NAME), ('command', COMMAND), ('binding', BINDING)):
    subprocess.run(['gsettings', 'set',
                    f'{BASE}.custom-keybinding:{target}', key,
                    f"'{value}'"], check=True)
print(f'hotkey bound: {BINDING} -> {COMMAND}')
PYEOF

# ------------------------------------------------------------------ restart ibus
say "restarting ibus (typing unavailable for a moment)"
ibus restart || true
sleep 2
if ibus list-engine 2>/dev/null | grep -q "^$ENGINE_ID\| $ENGINE_ID "; then
    echo "engine '$ENGINE_ID' registered"
else
    ibus list-engine 2>/dev/null | grep -i wubi && echo "(check engine name above)"
    warn "engine not found in ibus list; try: ibus restart"
fi

say "done"
cat <<EOF
Switch to the new IME: Super+Space (or the GNOME top-bar menu), pick 五笔拼音.
Voice input: hold Ctrl+Alt+V to speak, release to commit.
(If voice was skipped during install: run setup/setup-voice.sh, then
 wbpinyin-voice probe --set to optionally pick a mouse button.)
EOF