#!/usr/bin/env python3
"""Build wbpinyin dictionary data from source dictionaries.

Inputs (default: <repo>/data):
  wubi-jidian86.db      Jidian 86 ibus-table db (phrases: code/text/freq)
  pinyin_simp.dict.yaml Rime pinyin dict, "text<TAB>syllables<TAB>weight"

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


def build_wubi_jidian(db_path, out_path):
    """Build the Wubi dictionary from the Jidian 86 ibus-table database.

    The phrases table (tabkeys, phrase, freq) is the reference dictionary:
    standard 86 codes ordered by Jidian (极爽词库) frequencies, so candidate
    ranking matches the user's daily IME. The 25 single-key 简码 entries
    carry billion-scale frequencies and naturally rank first.
    """
    import sqlite3
    db = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)
    entries = {}  # (code, text) -> weight
    total = skipped = 0
    for tabkeys, phrase, freq in db.execute(
            'SELECT tabkeys, phrase, freq FROM phrases'):
        total += 1
        code = (tabkeys or '').strip()
        text = (phrase or '').strip()
        if len(code) < 1 or len(code) > 4 or not code.islower() or not code.isalpha():
            skipped += 1
            continue
        if not CJK_RE.match(text):
            skipped += 1
            continue
        weight = int(freq or 0) or 5
        key = (code, text)
        if key not in entries or weight > entries[key]:
            entries[key] = weight
    db.close()
    return _finish_wubi(entries, out_path, total, skipped)


def _finish_wubi(entries, out_path, total, skipped):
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
            text = texts[i]
            # ibus-table best_candidates ranking: exact code match leads with
            # hard priority, then freq desc, len(code) asc, code alphabetical,
            # first-char codepoint. Dedup per text keeping its best entry.
            # (For a 1-key prefix the exact entry is the 一级简码 char, so
            # 简码优先 falls out naturally.)
            key = (0 if code == pfx else 1,
                   -weights[i], len(code), code, ord(text[0]))
            cur = best.get(text)
            if cur is None or key < cur:
                best[text] = key
        ranked = [t for t, _ in sorted(best.items(), key=lambda kv: kv[1])[:TOP_N]]
        top[pfx] = ranked

    # shortest wubi code per text, shown after each candidate (ties: higher
    # weight first, then alphabetical, for determinism)
    best_code = {}
    for (code, text), w in entries.items():
        cand = (len(code), -w, code)
        cur = best_code.get(text)
        if cur is None or cand < cur[0]:
            best_code[text] = (cand, code)
    code_of = {t: c for t, (_, c) in best_code.items()}

    data = {
        'codes': codes,
        'texts': texts,
        'weights': weights,
        'top': top,
        'code_of': code_of,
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
    wubi_src = os.path.join(args.data, 'wubi-jidian86.db')
    pinyin_src = os.path.join(args.data, 'pinyin_simp.dict.yaml')
    for p in (wubi_src, pinyin_src):
        if not os.path.exists(p):
            sys.exit(f'missing source: {p} (run setup/fetch-data.sh first)')

    print('parsing pinyin_simp.dict.yaml ...')
    src = load_pinyin_simp(pinyin_src)
    print('building pinyin.dat ...')
    stats_py = build_pinyin(src, os.path.join(args.out, 'pinyin.dat'))
    print('building wubi.dat (jidian 86) ...')
    stats_wb = build_wubi_jidian(wubi_src, os.path.join(args.out, 'wubi.dat'))

    print('\n--- pinyin ---')
    for k, v in stats_py.items():
        print(f'  {k}: {v}')
    print('--- wubi86 (jidian) ---')
    for k, v in stats_wb.items():
        print(f'  {k}: {v}')
    print(f'output: {args.out}')


if __name__ == '__main__':
    main()