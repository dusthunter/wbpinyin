#!/bin/bash
# Download dictionary sources into data/ (idempotent).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA="$ROOT/data"
mkdir -p "$DATA"

WUBI_URL="https://raw.githubusercontent.com/undus5/rime-wubi86s/main/wubi86ms.txt"
PINYIN_URLS=(
    "https://raw.githubusercontent.com/KyleBing/rime-wubi86-jidian/master/pinyin_simp.dict.yaml"
    "https://raw.githubusercontent.com/rime/rime-pinyin-simp/master/pinyin_simp.dict.yaml"
)

if [ -f "$DATA/wubi86ms.txt" ]; then
    echo "wubi86ms.txt already present"
else
    echo "downloading wubi86ms.txt ..."
    curl -fL "$WUBI_URL" -o "$DATA/wubi86ms.txt"
fi

if [ -f "$DATA/pinyin_simp.dict.yaml" ]; then
    echo "pinyin_simp.dict.yaml already present"
else
    echo "downloading pinyin_simp.dict.yaml ..."
    ok=0
    for url in "${PINYIN_URLS[@]}"; do
        if curl -fL "$url" -o "$DATA/pinyin_simp.dict.yaml"; then
            ok=1
            break
        fi
    done
    [ "$ok" = 1 ] || { echo "failed to download pinyin dictionary" >&2; exit 1; }
fi