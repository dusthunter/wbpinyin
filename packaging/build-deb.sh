#!/usr/bin/env bash
# Build the ibus-wbpinyin .deb (dpkg-deb only, no debhelper).
#
# Stages the repository into a system-layout tree (/usr/lib/wbpinyin),
# generates the ibus component XML and the systemd user unit for system
# paths, then builds with dpkg-deb --root-owner-group.
#
# Usage: packaging/build-deb.sh [output-dir]     (default: repo root)
# Env:   VERSION=x.y overrides the package version (default 0.1)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="${1:-$ROOT}"
VERSION="${VERSION:-0.1}"
PKGNAME="ibus-wbpinyin"
LIBDIR="/usr/lib/wbpinyin"

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
PKG="$STAGE/${PKGNAME}_${VERSION}_all"
STAGED="$PKG$LIBDIR"

mkdir -p "$STAGED/engine" "$STAGED/voice" "$STAGED/setup" \
         "$PKG/usr/bin" "$PKG/usr/share/ibus/component" \
         "$PKG/usr/share/doc/$PKGNAME" "$PKG/DEBIAN"

# ---- engine (launcher is layout-independent: sys.path from its own dirname)
cp -r "$ROOT/engine/wbpinyin" "$STAGED/engine/wbpinyin"
cp "$ROOT/engine/ibus-engine-wbpinyin" "$ROOT/engine/icon.svg" "$STAGED/engine/"
chmod +x "$STAGED/engine/ibus-engine-wbpinyin"

# ---- voice daemon + CLI (+ /usr/bin symlink)
cp -r "$ROOT/voice/wbpinyin_voice" "$STAGED/voice/wbpinyin_voice"
cp "$ROOT/voice/wbpinyin-voice" "$STAGED/voice/wbpinyin-voice"
chmod +x "$STAGED/voice/wbpinyin-voice"
ln -s "$LIBDIR/voice/wbpinyin-voice" "$PKG/usr/bin/wbpinyin-voice"

# ---- setup scripts; systemd user unit rewritten for system paths
cp "$ROOT/setup/setup-voice.sh" "$STAGED/setup/setup-voice.sh"
chmod +x "$STAGED/setup/setup-voice.sh"
sed "s|%h/\.local/lib/wbpinyin|$LIBDIR|g" \
    "$ROOT/setup/wbpinyin-voice.service" > "$STAGED/setup/wbpinyin-voice.service"
cp "$ROOT/packaging/wbpinyin-setup" "$PKG/usr/bin/wbpinyin-setup"
chmod +x "$PKG/usr/bin/wbpinyin-setup"

# ---- ibus component XML with system paths
sed "s|@LIBDIR@|$LIBDIR|g" "$ROOT/engine/component/wbpinyin.xml.in" \
    > "$PKG/usr/share/ibus/component/wbpinyin.xml"

# ---- prebuilt dictionaries must be present (install skips dict build then)
if [ ! -f "$STAGED/engine/wbpinyin/dictdata/wubi.dat" ] || \
   [ ! -f "$STAGED/engine/wbpinyin/dictdata/pinyin.dat" ]; then
    echo "ERROR: dictdata missing — run: python3 engine/build/build_dicts.py" >&2
    exit 1
fi

# ---- docs
cp "$ROOT/README.md" "$STAGED/README.md"
cp "$ROOT/LICENSE" "$PKG/usr/share/doc/$PKGNAME/copyright"
{
    echo "$PKGNAME ($VERSION) experimental; urgency=medium"
    echo ""
    echo "  * First public release package."
    echo ""
    echo " -- dusthunter <dusthunter@126.com>  $(date -R)"
} > "$PKG/usr/share/doc/$PKGNAME/changelog"
gzip -9n "$PKG/usr/share/doc/$PKGNAME/changelog"

# ---- DEBIAN metadata
sed "s/@VERSION@/$VERSION/" "$ROOT/packaging/deb-meta/control" \
    > "$PKG/DEBIAN/control"
cp "$ROOT/packaging/deb-meta/postinst" "$PKG/DEBIAN/postinst"
cp "$ROOT/packaging/deb-meta/postrm" "$PKG/DEBIAN/postrm"
chmod 755 "$PKG/DEBIAN/postinst" "$PKG/DEBIAN/postrm"

# ---- no bytecode in the package
find "$PKG" -name '__pycache__' -type d -exec rm -rf {} + 2>/dev/null || true

DEB="$OUT/${PKGNAME}_${VERSION}_all.deb"
dpkg-deb --build --root-owner-group "$PKG" "$DEB"
echo "built: $DEB"
dpkg-deb -I "$DEB" | sed -n '1,12p'