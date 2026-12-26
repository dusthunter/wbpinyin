#!/usr/bin/env python3
"""Sanity tests for wbpinyin dictionaries (no external deps).

Run: python3 engine/tests/test_dicts.py
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from wbpinyin.dicts import FUZZY_GROUPS, PinyinDict, WubiDict  # noqa: E402

FAILURES = []


def check(name, cond, detail=''):
    status = 'PASS' if cond else 'FAIL'
    print(f'[{status}] {name}' + (f'  ({detail})' if detail and not cond else ''))
    if not cond:
        FAILURES.append(name)


def main():
    w = WubiDict()
    p = PinyinDict()

    # --- wubi: 一级简码 must rank first for their single-key codes
    check('wubi q top 我', w.lookup('q', 5)[0] == '我', str(w.lookup('q', 5)))
    check('wubi r top 的', w.lookup('r', 5)[0] == '的', str(w.lookup('r', 5)))
    check('wubi k top 中', w.lookup('k', 5)[0] == '中', str(w.lookup('k', 5)))
    # frequency-ranked: the most frequent w-coded char leads, 简码 人 stays near top
    w_top = w.lookup('w', 5)
    check('wubi w top has 人 in top3', '人' in w_top[:3], str(w_top))
    # junk phrases must not crowd out frequent chars
    top10 = w.lookup('q', 10)
    check('wubi q top10 has 我', '我' in top10, str(top10))
    check('wubi codes >4 rejected', w.lookup('zhong', 5) == [])
    check('wubi empty rejected', w.lookup('', 5) == [])
    check('wubi uppercase rejected', w.lookup('Q', 5) == [])
    # deep prefix still returns something
    deep = w.lookup('wgk', 5)
    check('wubi wgk non-empty', len(deep) > 0, str(deep))

    # --- code display map: text -> shortest wubi code (shown after candidates)
    check('code_of 我 is q', w.code_of.get('我') == 'q', str(w.code_of.get('我')))
    check('code_of 的 is r (shortest of r/rqy/rqyy)',
          w.code_of.get('的') == 'r', str(w.code_of.get('的')))
    check('code_of 办理 is lwgj', w.code_of.get('办理') == 'lwgj',
          str(w.code_of.get('办理')))

    # --- pinyin: word lookup, incremental prefix, single chars
    check('pinyin zhongguo top 中国', p.lookup('zhongguo', 5)[0] == '中国',
          str(p.lookup('zhongguo', 5)))
    check('pinyin incremental zhonggu', '中国' in p.lookup('zhonggu', 5),
          str(p.lookup('zhonggu', 5)))
    check('pinyin nihao has 你好', '你好' in p.lookup('nihao', 5),
          str(p.lookup('nihao', 5)))
    check('pinyin single syllable wan', '万' in p.lookup('wan', 8) or '完' in p.lookup('wan', 8),
          str(p.lookup('wan', 8)))
    check('pinyin invalid rejected', p.lookup('xyzq', 5) == [])
    check('pinyin too-long rejected', p.lookup('a' * 13, 5) == [])
    # readings for auxiliary display
    check('reading 中国', p.reading('中国') == 'zhongguo', str(p.reading('中国')))
    check('reading 我 not None', p.reading('我') is not None)

    # --- mixed-input merge semantics (as the engine does it)
    def merged(buf):
        out, seen = [], set()
        if "'" not in buf and len(buf) <= 4:
            for t in w.lookup(buf, 10):
                if t not in seen:
                    seen.add(t)
                    out.append(t)
        py = buf.replace("'", '')
        if py:
            for t in p.lookup(py, 10):
                if t not in seen:
                    seen.add(t)
                    out.append(t)
        return out

    m = merged('ma')
    check('mixed ma has wubi+py candidates',
          '曲' in m and '马' in m, str(m))
    check('mixed ma deduped', len(m) == len(set(m)))
    m2 = merged('zhongguo')  # >4: pinyin only
    check('mixed long buffer pinyin only', '中国' in m2, str(m2))

    # --- fuzzy pinyin variants (group-selectable syllable swaps)
    ALL = tuple(FUZZY_GROUPS)
    fv = p.fuzzy_variants
    check('fuzzy: zong <-> zhong',
          'zhong' in fv('zong', ALL) and 'zong' in fv('zhong', ALL),
          str(fv('zong', ALL)))
    check('fuzzy: word-level zhongguo -> zongguo',
          'zongguo' in fv('zhongguo', ALL), str(fv('zhongguo', ALL)))
    check('fuzzy: si <-> shi',
          'shi' in fv('si', ALL) and 'si' in fv('shi', ALL),
          str(fv('si', ALL)))
    check('fuzzy: nasal nan -> lan', 'lan' in fv('nan', ALL))
    check('fuzzy: fh fu -> hu', 'hu' in fv('fu', ALL))
    check('fuzzy: coda xiang -> xian', 'xian' in fv('xiang', ALL))
    check('fuzzy: coda chan -> chang', 'chang' in fv('chan', ALL))
    check('fuzzy: invalid swap filtered (fo never becomes ho)',
          'ho' not in fv('fo', ALL), str(fv('fo', ALL)))
    check('fuzzy: group selectivity (retroflex only)',
          'zhong' in fv('zong', ('retroflex',))
          and 'zhong' not in fv('zong', ('coda',)))
    check('fuzzy: unknown group ignored', fv('zong', ('nope',)) == [])
    fz = fv('zongguo', ALL)
    check('fuzzy: self excluded, deduped, capped',
          all(v != 'zongguo' and v.islower() and 0 < len(v) <= 12
              for v in fz)
          and len(set(fz)) == len(fz) and len(fz) <= 8, str(fz))
    check('fuzzy: guards (empty/invalid input)',
          fv('', ALL) == [] and fv('ABC', ALL) == []
          and fv('a' * 13, ALL) == [])
    check('fuzzy: ambiguous query stays within budget',
          isinstance(fv('nulanxiang', ALL), list))

    print()
    if FAILURES:
        print(f'{len(FAILURES)} FAILURES: {FAILURES}')
        return 1
    print('all tests passed')
    return 0


if __name__ == '__main__':
    sys.exit(main())