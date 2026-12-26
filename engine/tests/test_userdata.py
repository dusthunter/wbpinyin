#!/usr/bin/env python3
"""Tests for user data: custom phrases + learned frequency (no ibus session).

Run: python3 engine/tests/test_userdata.py
"""
import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from wbpinyin.dicts import PinyinDict, WubiDict  # noqa: E402
from wbpinyin import userdata as ud_mod  # noqa: E402
from wbpinyin.userdata import UserData  # noqa: E402

FAILURES = []


def check(name, cond, detail=''):
    status = 'PASS' if cond else 'FAIL'
    print(f'[{status}] {name}' + (f'  ({detail})' if detail and not cond else ''))
    if not cond:
        FAILURES.append(name)


_dicts = None


def get_dicts():
    global _dicts
    if _dicts is None:
        _dicts = (WubiDict(), PinyinDict())
    return _dicts


def bump_mtime(path):
    st = os.stat(path)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 10 ** 9))


def expected_py_keys(text, pinyin):
    keys = ['']
    for ch in text:
        syls = pinyin.char2py.get(ch)
        if not syls:
            return []
        keys = [k + s for k in keys for s in syls]
    return keys


def main():
    w, p = get_dicts()
    tmp = tempfile.mkdtemp(prefix='wbpinyin-ud-test-')
    pp = os.path.join(tmp, 'user_phrases.txt')
    none_pp = os.path.join(tmp, 'no_phrases.txt')

    # pick two chars present in both dicts so derivation is guaranteed
    chars = [c for c in '中国市的人大' if c in w.code_of and c in p.char2py]
    if len(chars) < 2:
        print('dicts too sparse for phrase tests; aborting')
        return 1
    text = chars[0] + chars[1]
    exp_code = w.code_of[chars[0]] + w.code_of[chars[1]]

    # ---- auto-derived phrase: comments/blank lines, wubi + pinyin matching
    with open(pp, 'w', encoding='utf-8') as f:
        f.write('# 用户短语\n\n' + text + '\n')
    ud = UserData(w, p, phrases_path=pp, freq_path=os.path.join(tmp, 'f1.json'))
    check('derived wubi code', ud.phrase_code_of(text) == exp_code,
          str(ud.phrase_code_of(text)))
    check('wubi prefix match', ud.match_wubi(exp_code[:2]) == [text],
          str(ud.match_wubi(exp_code[:2])))
    check('wubi full derived code matches', ud.match_wubi(exp_code) == [text])
    check('no match on unrelated prefix', ud.match_wubi('jjjj') == [])
    py_keys = expected_py_keys(text, p)
    check('phrase has pinyin keys', bool(py_keys), str(py_keys))
    if py_keys:
        check('pinyin prefix match',
              ud.match_pinyin(py_keys[0][:3]) == [text],
              str(ud.match_pinyin(py_keys[0][:3])))
    check('is_phrase', ud.is_phrase(text) and not ud.is_phrase('办'))

    # ---- explicit code overrides derivation; invalid code falls back
    with open(pp, 'w', encoding='utf-8') as f:
        f.write(text + ' qqqq\n' + chars[0] + ' 123\n')
    bump_mtime(pp)
    ud.reload()
    check('explicit code wins', ud.phrase_code_of(text) == 'qqqq',
          str(ud.phrase_code_of(text)))
    check('explicit code matches', ud.match_wubi('qq') == [text],
          str(ud.match_wubi('qq')))
    check('invalid explicit code falls back to derived',
          ud.phrase_code_of(chars[0]) == w.code_of[chars[0]],
          str(ud.phrase_code_of(chars[0])))

    # ---- hot reload: removed file clears the list
    os.remove(pp)
    ud.reload()
    check('phrase file removal clears list',
          ud.match_wubi('q') == [] and not ud.is_phrase(text))

    # ---- undatable line is skipped, valid one kept
    with open(pp, 'w', encoding='utf-8') as f:
        f.write('zz\n' + text + '\n')
    ud.reload()
    check('undatable line skipped',
          not ud.is_phrase('zz') and ud.is_phrase(text))

    # ---- polyphonic char: every reading matches
    poly = next((c for c in '重长行和都曾' if len(p.char2py.get(c, [])) > 1),
                None)
    if poly:
        with open(pp, 'w', encoding='utf-8') as f:
            f.write(poly + '\n')
        ud_poly = UserData(w, p, phrases_path=pp,
                           freq_path=os.path.join(tmp, 'f2.json'))
        ok = all(ud_poly.match_pinyin(r) == [poly]
                 for r in p.char2py[poly])
        check('polyphonic readings all match', ok,
              f'{poly}: {p.char2py[poly]}')
    else:
        print('[SKIP] no polyphonic char found in dict readings')

    # ---- freq: learn -> debounced (no immediate write) -> flush -> reload
    fp = os.path.join(tmp, 'freq.json')
    ud3 = UserData(w, p, phrases_path=none_pp, freq_path=fp)
    ud3.learn(text)
    ud3.learn(text)
    ud3.learn('我')
    check('learn does not write immediately', not os.path.exists(fp))
    ud3.flush()
    with open(fp, encoding='utf-8') as f:
        data = json.load(f)
    check('flush persists counts', data == {text: 2, '我': 1}, str(data))
    ud4 = UserData(w, p, phrases_path=none_pp, freq_path=fp)
    check('counts reload in new instance',
          ud4.boosts == {text: 2, '我': 1}, str(ud4.boosts))
    ud4.flush()  # clean instance: no-op, file must stay identical
    with open(fp, encoding='utf-8') as f:
        check('clean flush is a no-op', json.load(f) == data)

    # ---- custom phrases never enter frequency learning
    ud5 = UserData(w, p, phrases_path=pp,
                   freq_path=os.path.join(tmp, 'f3.json'))
    ud5.learn(poly or text)
    check('phrase commit not learned', ud5.boosts == {}, str(ud5.boosts))

    # ---- corrupt freq file: quarantine + fresh start, no crash
    fp4 = os.path.join(tmp, 'freq4.json')
    with open(fp4, 'w', encoding='utf-8') as f:
        f.write('{not json!!')
    ud6 = UserData(w, p, phrases_path=none_pp, freq_path=fp4)
    check('corrupt freq starts fresh', ud6.boosts == {})
    check('corrupt freq quarantined to .bak',
          os.path.exists(fp4 + '.bak') and not os.path.exists(fp4))

    # ---- deletion while dirty resets and does not resurrect the file
    ud6.learn('我')
    ud6.flush()
    ud6.learn('你')  # dirty, unsaved
    os.remove(fp4)
    ud6.reload()
    check('deleted freq file resets counts', ud6.boosts == {})
    ud6.flush()
    check('flush after reset does not resurrect file',
          not os.path.exists(fp4))

    # ---- flush trims to the entry cap by count
    saved_cap = ud_mod._MAX_FREQ_ENTRIES
    ud_mod._MAX_FREQ_ENTRIES = 3
    try:
        fp5 = os.path.join(tmp, 'freq5.json')
        ud7 = UserData(w, p, phrases_path=none_pp, freq_path=fp5)
        for t, n in [('一', 1), ('二', 2), ('三', 3), ('四', 4)]:
            for _ in range(n):
                ud7.learn(t)
        ud7.flush()
        with open(fp5, encoding='utf-8') as f:
            data = json.load(f)
        check('flush trims to cap by count',
              set(data) == {'二', '三', '四'} and data['四'] == 4, str(data))
    finally:
        ud_mod._MAX_FREQ_ENTRIES = saved_cap

    shutil.rmtree(tmp, ignore_errors=True)
    print()
    if FAILURES:
        print(f'{len(FAILURES)} FAILURES: {FAILURES}')
        return 1
    print('all user-data tests passed')
    return 0


if __name__ == '__main__':
    sys.exit(main())