#!/usr/bin/env python3
"""Build wbpinyin dictionary data from source dictionaries.

Inputs (default: <repo>/data):
  wubi86ms.txt           Microsoft Wubi 86 table, UTF-16LE, "code<TAB>text"
  pinyin_simp.dict.yaml  Rime pinyin dict, "text<TAB>syllables<TAB>weight"

Outputs (default: <repo>/engine/wbpinyin/dictdata):
  wubi.dat    pickle: codes/texts/weights parallel arrays + top-N prefix cache
  pinyin.dat  pickle: words/chars/syllables maps + top-N prefix cache + readings

Usage: python3 build_dicts.py [--data DIR] [--out DIR]
"""

import argparse
import heapq
import os
import pickle
import re
import sys
from bisect import bisect_left

CJK_RE = re.compile(
    r'^[\u3007\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff'
    r'\U00020000-\U0002ffff]+$'
)

TOP_N = 40          # precomputed top-N per short prefix
WORD_CAP = 20       # max candidates kept per pinyin word key
CHAR_CAP = 40       # max candidates kept per syllable


def load_pinyin_simp(path):
    """Parse pinyin_simp.dict.yaml -> stats used by both dicts."""
    text_weight = {}      # text -> weight (max)
    py_words = {}         # concatenated pinyin -> [(text, weight)]
    py_chars = {}         # syllable -> [(char, weight)]
    char2py = {}          # char -> [syllables]
    word2py = {}          # text -> concatenated pinyin
    syllables = set()

    def add(d, key, item, weight):
        lst = d.get(key)
        if lst is None:
            d[key] = [(item, weight)]
        else:
            lst.append((item, weight))

    with open(path, encoding='utf-8') as f:
        for line in f:
            if line.startswith('#') or not line.strip():
                continue
            if line.startswith(('---', '...', 'name:', 'version:', 'sort:')):
                continue
            parts = line.rstrip('\n').split('\t')
            if len(parts) < 3:
                continue
            text, py, wt = parts[0], parts[1], parts[2]
            try:
                weight = int(float(wt))
            except ValueError:
                continue
            syls = py.split(' ')
            if any(not s or not s.isalpha() for s in syls):
                continue
            key = ''.join(syls)
            syllables.update(syls)
            if len(text) == 1:
                if len(syls) != 1:
                    continue
                add(py_chars, syls[0], text, weight)
                char2py.setdefault(text, [])
                if syls[0] not in char2py[text]:
                    char2py[text].append(syls[0])
            else:
                add(py_words, key, text, weight)
            if text not in text_weight or weight > text_weight[text]:
                text_weight[text] = weight
            if text not in word2py:
                word2py[text] = key

    # sort + cap each candidate list
    for d in (py_words, py_chars):
        for k in d:
            d[k] = _dedup_sort(d[k])
    return {
        'text_weight': text_weight,
        'py_words': py_words,
        'py_chars': py_chars,
        'char2py': char2py,
        'word2py': word2py,
        'syllables': syllables,
    }


def _dedup_sort(pairs):
    """Dedup by text keeping max weight, sort by weight desc, apply cap."""
    best = {}
    for text, weight in pairs:
        if text not in best or weight > best[text]:
            best[text] = weight
    items = sorted(best.items(), key=lambda kv: -kv[1])
    return items


def build_pinyin(src, out_path):
    py_words = {k: v[:WORD_CAP] for k, v in src['py_words'].items()}
    py_chars = {k: v[:CHAR_CAP] for k, v in src['py_chars'].items()}
    wkeys = sorted(py_words)
    syllables = sorted(src['syllables'])

    # precompute top-N for every valid 1-2 char prefix
    prefixes = set()
    for s in syllables:
        for n in (1, 2):
            if len(s) >= n:
                prefixes.add(s[:n])
    top = {}
    for pfx in sorted(prefixes):
        pairs = _prefix_pairs(py_words, wkeys, pfx)
        if pairs:
            top[pfx] = [t for _, t in heapq.nlargest(TOP_N, pairs, key=lambda x: x[0])]

    data = {
        'words': py_words,
        'wkeys': wkeys,
        'chars': py_chars,
        'syllables': syllables,
        'top': top,
        'word2py': src['word2py'],
        'char2py': src['char2py'],
    }
    with open(out_path, 'wb') as f:
        pickle.dump(data, f, protocol=4)
    return {
        'words': len(py_words),
        'chars_syllables': len(py_chars),
        'syllables': len(syllables),
        'prefixes': len(top),
    }


def _prefix_pairs(py_words, wkeys, pfx):
    """Collect (weight, text) pairs for all word keys starting with pfx."""
    lo = bisect_left(wkeys, pfx)
    hi = bisect_left(wkeys, pfx + '{')  # '{' sorts after 'z'
    pairs = []
    seen = set()
    for key in wkeys[lo:hi]:
        for text, weight in py_words[key]:
            if text not in seen:
                seen.add(text)
                pairs.append((weight, text))
    return pairs


def build_wubi(src_path, text_weight, out_path):
    # detect UTF-16 (BOM) vs UTF-8
    with open(src_path, 'rb') as f:
        head = f.read(2)
    encoding = 'utf-16' if head in (b'\xff\xfe', b'\xfe\xff') else 'utf-8'

    entries = {}  # (code, text) -> weight
    total = skipped = 0
    with open(src_path, encoding=encoding) as f:
        first = True
        for line in f:
            line = line.rstrip('\r\n')
            if first:
                line = line.lstrip('\ufeff')
                first = False
            if not line:
                continue
            parts = line.split('\t')
            if len(parts) < 2:
                parts = line.split(None, 1)
            if len(parts) < 2:
                continue
            code, text = parts[0].strip(), parts[1].strip()
            total += 1
            if len(code) < 1 or len(code) > 4 or not code.islower() or not code.isalpha():
                skipped += 1
                continue
            if not CJK_RE.match(text):
                skipped += 1
                continue
            weight = text_weight.get(text)
            if weight is None:
                # estimate from constituent single chars; unknown phrases are
                # mostly auto-generated junk in the source table, so discount
                # the sum heavily to keep real words and frequent chars on top
                if len(text) == 1:
                    weight = 5
                else:
                    weight = sum(text_weight.get(c, 5) for c in text) // 1000
            key = (code, text)
            if key not in entries or weight > entries[key]:
                entries[key] = weight

    # parallel arrays sorted by code
    items = sorted(entries.items(), key=lambda kv: (kv[0][0], -kv[1]))
    codes = [k[0] for k, _ in items]
    texts = [k[1] for k, _ in items]
    weights = [w for _, w in items]

    # precompute top-N for 1-2 char prefixes
    prefixes = {c[:n] for c in codes for n in (1, 2) if len(c) >= n}
    top = {}
    for pfx in sorted(prefixes):
        lo = bisect_left(codes, pfx)
        hi = bisect_left(codes, pfx + '{')
        if hi <= lo:
            continue
        best = {}
        for i in range(lo, hi):
            code = codes[i]
            score = weights[i] * (2 if len(code) == len(pfx) else 1)
            text = texts[i]
            if text not in best or score > best[text]:
                best[text] = score
        pairs = [(s, t) for t, s in best.items()]
        top[pfx] = [t for _, t in heapq.nlargest(TOP_N, pairs)]

    data = {
        'codes': codes,
        'texts': texts,
        'weights': weights,
        'top': top,
    }
    with open(out_path, 'wb') as f:
        pickle.dump(data, f, protocol=4)
    return {
        'total_lines': total,
        'skipped': skipped,
        'entries': len(items),
        'single_char': sum(1 for t in texts if len(t) == 1),
        'prefixes': len(top),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap.add_argument('--data', default=os.path.join(root, '..', 'data'))
    ap.add_argument('--out', default=os.path.join(root, 'wbpinyin', 'dictdata'))
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    wubi_src = os.path.join(args.data, 'wubi86ms.txt')
    pinyin_src = os.path.join(args.data, 'pinyin_simp.dict.yaml')
    for p in (wubi_src, pinyin_src):
        if not os.path.exists(p):
            sys.exit(f'missing source: {p} (run setup/fetch-data.sh first)')

    print('parsing pinyin_simp.dict.yaml ...')
    src = load_pinyin_simp(pinyin_src)
    print('building pinyin.dat ...')
    stats_py = build_pinyin(src, os.path.join(args.out, 'pinyin.dat'))
    print('building wubi.dat ...')
    stats_wb = build_wubi(wubi_src, src['text_weight'], os.path.join(args.out, 'wubi.dat'))

    print('\n--- pinyin ---')
    for k, v in stats_py.items():
        print(f'  {k}: {v}')
    print('--- wubi86 ---')
    for k, v in stats_wb.items():
        print(f'  {k}: {v}')
    print(f'output: {args.out}')


if __name__ == '__main__':
    main()