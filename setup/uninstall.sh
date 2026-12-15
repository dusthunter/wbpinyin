#!/bin/bash
# Remove wbpinyin (engine, voice daemon, hotkey, input source entry).
# Your personal config files (~/.config/wbpinyin) are kept.
set -uo pipefail

LIBDIR="$HOME/.local/lib/wbpinyin"
BINDIR="$HOME/.local/bin"
COMPONENT_XML="/usr/share/ibus/component/wbpinyin.xml"
SERVICE_DST="$HOME/.config/systemd/user/wbpinyin-voice.service"
ENGINE_ID="wbpinyin"

say() { printf '\n== %s ==\n' "$*"; }

say "stopping voice service"
systemctl --user disable --now wbpinyin-voice.service 2>/dev/null || true
rm -f "$SERVICE_DST"
systemctl --user daemon-reload 2>/dev/null || true

say "removing files"
rm -rf "$LIBDIR"
rm -f "$BINDIR/wbpinyin-voice"

say "removing ibus component"
[ -f "$COMPONENT_XML" ] && sudo rm -f "$COMPONENT_XML"

say "removing GNOME entries"
python3 - <<'PYEOF'
import ast, os, subprocess
cmd = os.path.expanduser('~/.local/bin/wbpinyin-voice toggle')

# input source
key = 'org.gnome.desktop.input-sources'
cur = subprocess.run(['gsettings', 'get', key, 'sources'],
                     capture_output=True, text=True).stdout.strip()
try:
    sources = ast.literal_eval(cur)
except Exception:
    sources = []
new = [s for s in sources if not (s[0] == 'ibus' and s[1] == 'wbpinyin')]
if new != sources:
    fmt = '[' + ', '.join(f"({s[0]!r}, {s[1]!r})" for s in new) + ']'
    subprocess.run(['gsettings', 'set', key, 'sources', fmt], check=False)
    print('input source removed')

# custom shortcut
BASE = 'org.gnome.settings-daemon.plugins.media-keys'
cur = subprocess.run(['gsettings', 'get', BASE, 'custom-keybindings'],
                     capture_output=True, text=True).stdout.strip()
try:
    paths = ast.literal_eval(cur)
except Exception:
    paths = []
kept = []
for p in paths:
    r = subprocess.run(['gsettings', 'get',
                        f'{BASE}.custom-keybinding:{p}', 'command'],
                       capture_output=True, text=True)
    if r.returncode == 0 and r.stdout.strip() == f"'{cmd}'":
        print(f'removing shortcut {p}')
        continue
    kept.append(p)
if kept != paths:
    subprocess.run(['gsettings', 'set', BASE, 'custom-keybindings',
                    '[' + ', '.join(f"'{p}'" for p in kept) + ']'], check=False)
PYEOF

say "restarting ibus"
ibus restart 2>/dev/null || true
echo "done (config kept at ~/.config/wbpinyin)"