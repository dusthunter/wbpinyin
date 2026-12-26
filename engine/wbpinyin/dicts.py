"""Dictionary loading and lookup for the wbpinyin engine.

Data files are produced by engine/build/build_dicts.py:
  dictdata/wubi.dat    Wubi 86 code -> text, sorted by code + prefix top-N cache
  dictdata/pinyin.dat  pinyin -> text (words/chars) + readings + prefix top-N
"""

import heapq
import os
import pickle
from bisect import bisect_left

_HERE = os.path.dirname(os.path.abspath(__file__))
_GT = '{'  # sorts after 'z', used as prefix-range upper bound

# Fuzzy-pinyin equivalence groups, selectable by name in the engine config
# (~/.config/wbpinyin/engine.json). 'cons' pairs swap at syllable-initial
# position, 'coda' pairs swap at syllable-final position; each pair applies
# in both directions. Every generated variant must be a real syllable of
# the dictionary, which filters out nonsense such as fo -> ho.
FUZZY_GROUPS = {
    'retroflex': ('cons', (('zh', 'z'), ('ch', 'c'), ('sh', 's'))),
    'nasal': ('cons', (('n', 'l'),)),
    'fh': ('cons', (('f', 'h'),)),
    'coda': ('coda', (('an', 'ang'), ('en', 'eng'), ('in', 'ing'))),
}

_FUZZY_MAX_VARIANTS = 8    # variants returned per query
_FUZZY_NODE_BUDGET = 600   # segmentation-search nodes per query


class WubiDict:
    """Wubi 86 lookup. Codes are 1-4 lowercase letters."""

    def __init__(self, path=None):
        path = path or os.path.join(_HERE, 'dictdata', 'wubi.dat')
        with open(path, 'rb') as f:
            d = pickle.load(f)
        self.codes = d['codes']
        self.texts = d['texts']
        self.weights = d['weights']
        self.top = d['top']
        self.code_of = d.get('code_of', {})  # text -> shortest wubi code
        self._cache = {}

    def lookup(self, prefix, cap=10):
        """Ordered candidate texts for a code prefix (len 1-4).

        Ranking mirrors ibus-table's ``best_candidates`` (the reference used
        by 极点五笔86 / table:wubi-jidian86): an entry whose code *exactly*
        equals the typed prefix leads with hard priority, the rest by freq
        desc, then len(code) asc, code alphabetical, first-char codepoint.
        """
        if not prefix or len(prefix) > 4:
            return []
        if len(prefix) <= 2:
            res = self.top.get(prefix)
            return res[:cap] if res else []
        cached = self._cache.get(prefix)
        if cached is not None:
            return cached[:cap]
        lo = bisect_left(self.codes, prefix)
        hi = bisect_left(self.codes, prefix + _GT)
        best = {}
        for i in range(lo, hi):
            code = self.codes[i]
            text = self.texts[i]
            key = (0 if code == prefix else 1,
                   -self.weights[i], len(code), code, ord(text[0]))
            cur = best.get(text)
            if cur is None or key < cur:
                best[text] = key
        res = [t for t, _ in sorted(best.items(), key=lambda kv: kv[1])]
        if len(self._cache) > 4096:
            self._cache.clear()
        self._cache[prefix] = res
        return res[:cap]


class PinyinDict:
    """Pinyin lookup: word candidates + single-char fallback."""

    def __init__(self, path=None):
        path = path or os.path.join(_HERE, 'dictdata', 'pinyin.dat')
        with open(path, 'rb') as f:
            d = pickle.load(f)
        self.words = d['words']        # concatenated pinyin -> [(text, weight)]
        self.wkeys = d['wkeys']        # sorted word keys
        self.chars = d['chars']        # syllable -> [(char, weight)]
        self.syllables = d['syllables']
        self.syllable_set = set(self.syllables)
        self.top = d['top']            # 1-2 char prefix -> [text]
        self.word2py = d['word2py']    # text -> pinyin (auxiliary display)
        self.char2py = d['char2py']    # char -> [syllables]
        self._cache = {}

    def lookup(self, s, cap=12, prefer_words=False):
        """Ordered candidate texts for a pinyin string (a-z, no tones).

        prefer_words: syllable boundaries were given explicitly (apostrophe),
        so word candidates outrank single chars (xi'an -> 西安).
        """
        if not s or len(s) > 12 or not s.isalpha() or not s.islower():
            return []
        out = []
        seen = set()

        def add(texts):
            for t in texts:
                if t not in seen:
                    seen.add(t)
                    out.append(t)
                    if len(out) >= cap:
                        return

        if prefer_words:
            # explicit syllable boundary (apostrophe): words whose pinyin is
            # exactly these syllables lead (xi'an -> 西安); prefix expansion
            # and single chars only fill the remaining slots
            w = self.words.get(s)
            if w:
                add([t for t, _ in w])
            add(self._word_prefix(s, cap))
            if len(out) < cap:
                chars = self.chars.get(s)
                if chars:
                    add([t for t, _ in chars])
                else:
                    syl = self._longest_syllable_prefix(s)
                    if syl:
                        add([t for t, _ in self.chars.get(syl, ())])
        elif s in self.syllable_set:
            # single syllable: prefer single chars, then words
            chars = self.chars.get(s)
            if chars:
                add([t for t, _ in chars])
            w = self.words.get(s)
            if w:
                add([t for t, _ in w])
            if len(out) < cap:
                add(self._word_prefix(s, cap))
        else:
            add(self._word_prefix(s, cap))
            if not out:
                chars = self.chars.get(s)
                if chars:
                    add([t for t, _ in chars])
                else:
                    syl = self._longest_syllable_prefix(s)
                    if syl:
                        add([t for t, _ in self.chars.get(syl, ())])
        return out[:cap]

    def reading(self, text):
        """Pinyin reading of a candidate (for auxiliary display)."""
        py = self.word2py.get(text)
        if py:
            return py
        syls = self.char2py.get(text)
        if syls:
            return '/'.join(syls[:2])
        return None

    def fuzzy_variants(self, s, groups, cap=_FUZZY_MAX_VARIANTS):
        """Fuzzy-pinyin variants of a query string, excluding s itself.

        The query is segmented against the syllable set; only valid syllable
        segments are expanded (initial/coda swaps per ``groups``, both
        directions), and every variant is checked against the syllable set.
        Results are deduplicated, discovery-ordered and capped; a node
        budget bounds the search on long ambiguous queries.
        """
        if (not s or not groups or cap <= 0 or len(s) > 12
                or not s.isalpha() or not s.islower()):
            return []
        variants = []
        seen = {s}
        budget = [_FUZZY_NODE_BUDGET]

        def dfs(pos, cur):
            if budget[0] <= 0 or len(variants) >= cap:
                return
            budget[0] -= 1
            if pos == len(s):
                if cur != s and cur not in seen:
                    seen.add(cur)
                    variants.append(cur)
                return
            # raw char: keeps non-syllable tails intact, so prefix queries
            # like 'zhongg' stay matchable
            dfs(pos + 1, cur + s[pos])
            # syllable segments, longest first
            for n in range(min(6, len(s) - pos), 1, -1):
                tok = s[pos:pos + n]
                if tok not in self.syllable_set:
                    continue
                dfs(pos + n, cur + tok)
                for v in self._syllable_fuzzy_variants(tok, groups):
                    dfs(pos + n, cur + v)

        dfs(0, '')
        return variants

    def _syllable_fuzzy_variants(self, syl, groups):
        out = set()
        for g in groups:
            spec = FUZZY_GROUPS.get(g)
            if spec is None:
                continue
            kind, pairs = spec
            for a, b in pairs:
                for x, y in ((a, b), (b, a)):
                    if kind == 'cons':
                        if not syl.startswith(x):
                            continue
                        v = y + syl[len(x):]
                    else:
                        if not syl.endswith(x):
                            continue
                        v = syl[:-len(x)] + y
                    if v != syl and v in self.syllable_set:
                        out.add(v)
        return out

    def _word_prefix(self, pfx, cap):
        if len(pfx) <= 2:
            res = self.top.get(pfx)
            return res[:cap] if res else []
        cached = self._cache.get(pfx)
        if cached is not None:
            return cached[:cap]
        lo = bisect_left(self.wkeys, pfx)
        hi = bisect_left(self.wkeys, pfx + _GT)
        best = {}
        for key in self.wkeys[lo:hi]:
            for t, w in self.words[key]:
                if t not in best or w > best[t]:
                    best[t] = w
        res = [t for t, _ in heapq.nlargest(cap * 2, best.items(), key=lambda kv: kv[1])]
        if len(self._cache) > 4096:
            self._cache.clear()
        self._cache[pfx] = res
        return res[:cap]

    def _longest_syllable_prefix(self, s):
        for n in range(min(6, len(s)), 0, -1):
            if s[:n] in self.syllable_set:
                return s[:n]
        return None