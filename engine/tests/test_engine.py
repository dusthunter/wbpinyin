#!/usr/bin/env python3
"""Engine key-sequence regression tests (no ibus session required).

Simulates complete key flows through WbpinyinEngine.do_process_key_event,
the exact entry point ibus-daemon calls. Covers commit/passthrough
semantics, candidate selection, navigation, toggles and modifier handling.

Run: python3 engine/tests/test_engine.py
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

import gi  # noqa: E402
gi.require_version('IBus', '1.0')
from gi.repository import IBus  # noqa: E402

from wbpinyin import engine as eng  # noqa: E402

FAILURES = []
CTRL = IBus.ModifierType.CONTROL_MASK
ALT = IBus.ModifierType.MOD1_MASK
SHIFT = IBus.ModifierType.SHIFT_MASK
SUPER = IBus.ModifierType.SUPER_MASK
RELEASE = IBus.ModifierType.RELEASE_MASK


def check(name, cond, detail=''):
    status = 'PASS' if cond else 'FAIL'
    print(f'[{status}] {name}' + (f'  ({detail})' if detail and not cond else ''))
    if not cond:
        FAILURES.append(name)


class TestEngine(eng.WbpinyinEngine):
    """Engine with UI/bus side effects captured instead of performed."""

    def __init__(self):
        super().__init__()
        self.committed = []
        self.voice_cmds = []

    def commit_text(self, text):
        self.committed.append(text.get_text())

    def update_preedit_text(self, *args):
        pass

    def update_lookup_table(self, *args):
        pass

    def update_auxiliary_text(self, *args):
        pass

    def _voice_cmd(self, cmd):
        self.voice_cmds.append(cmd)

    # -- key simulation helpers
    def press(self, keyval, state=0):
        return self.do_process_key_event(keyval, 0, state)

    def release(self, keyval, state=0):
        return self.do_process_key_event(keyval, 0, state | RELEASE)

    def type_str(self, s):
        for ch in s:
            self.press(ord(ch))


def fresh():
    return TestEngine()


def main():
    # ---- wubi commit paths
    e = fresh()
    e.type_str('q')
    check('wubi: q candidates', e._candidates[0] == '我', str(e._candidates[:3]))
    e.press(eng._K_SPACE)
    check('wubi: q+space commits 我', e.committed == ['我'], str(e.committed))

    # Enter commits the raw buffer, bypassing candidates (classic IME /
    # ibus-table behaviour), so typed English goes on screen as typed
    e = fresh()
    e.type_str('r')
    e.press(eng._K_RETURN)
    check('wubi: r+Enter commits raw r', e.committed == ['r'], str(e.committed))

    e = fresh()
    e.type_str('k')
    e.press(eng._K_KP_ENTER)
    check('wubi: k+KP_Enter commits raw k', e.committed == ['k'], str(e.committed))

    e = fresh()
    e.type_str('hello')  # would compose 和/喝/... candidates in CN mode
    check('english: hello still has Chinese candidates',
          bool(e._candidates), str(e._candidates[:3]))
    e.press(eng._K_RETURN)
    check('english: hello+Enter commits raw hello',
          e.committed == ['hello'], str(e.committed))

    # ---- candidate display carries the wubi code (pinyin aux removed)
    e = fresh()
    check('display: 我 -> "我 q"', e._display_for('我') == '我 q',
          e._display_for('我'))
    check('display: 办理 -> "办理 lwgj"',
          e._display_for('办理') == '办理 lwgj', e._display_for('办理'))
    check('display: text without wubi code stays bare',
          e._display_for('龘龘') == '龘龘', e._display_for('龘龘'))

    # ---- number selection (while composing)
    e = fresh()
    e.type_str('q')
    first = e._candidates[0]
    e.press(49)  # '1'
    check('number: q+1 picks first', e.committed == [first], str(e.committed))

    e = fresh()
    e.type_str('q')
    second = e._candidates[1]
    e.press(50)  # '2'
    check('number: q+2 picks second', e.committed == [second], str(e.committed))

    e = fresh()
    e.type_str('q')
    handled = e.press(55)  # '7': beyond the 6-per-page size, must not commit
    check('number: digit beyond page size is a no-op',
          handled is True and not e.committed, str(e.committed))

    # ---- pinyin paths
    e = fresh()
    e.type_str('zhongguo')
    e.press(eng._K_SPACE)
    check('pinyin: zhongguo+space commits 中国', e.committed == ['中国'],
          str(e.committed))

    e = fresh()
    e.type_str('zhonggu')  # mid-typing prefix
    check('pinyin: incremental prefix has 中国', '中国' in e._candidates,
          str(e._candidates[:5]))
    e.press(eng._K_SPACE)
    check('pinyin: prefix+space commits 中国', e.committed == ['中国'],
          str(e.committed))

    e = fresh()
    e.type_str("xi'an")
    check("apostrophe: xi'an yields 西安", '西安' in e._candidates,
          str(e._candidates[:6]))

    # full-syllable depth: 尾 (weight rank 19 for "wei") must be reachable,
    # the old pinyin cap of 10 hid it from the candidate list entirely
    e = fresh()
    e.type_str('wei')
    check('pinyin: wei candidates include 尾', '尾' in e._candidates,
          str(e._candidates))

    # ---- idle-state passthrough (regression: Enter/digit swallowing)
    e = fresh()
    handled = e.press(eng._K_RETURN)
    check('idle: Enter passes through', handled is False and not e.committed,
          f'handled={handled} committed={e.committed}')

    e = fresh()
    handled = e.press(eng._K_SPACE)
    check('idle: Space passes through', handled is False and not e.committed,
          f'handled={handled} committed={e.committed}')

    e = fresh()
    handled = e.press(51)  # '3'
    check('idle: digit passes through', handled is False and not e.committed,
          f'handled={handled} committed={e.committed}')

    e = fresh()
    e.type_str('jjjjjjjjjj')  # 10 letters: no candidates at all
    check('no-candidates buffer is empty', e._candidates == [],
          str(e._candidates))
    handled = e.press(51)  # '3'
    check('no-candidates: digit passes through',
          handled is False and not e.committed)
    handled = e.press(eng._K_SPACE)
    check('no-candidates: space commits raw buffer',
          handled is True and e.committed == ['jjjjjjjjjj'], str(e.committed))

    e = fresh()
    e.type_str('jjjjjjjjjj')
    handled = e.press(eng._K_RETURN)
    check('no-candidates: Enter commits raw buffer',
          handled is True and e.committed == ['jjjjjjjjjj'], str(e.committed))

    # ---- CN/EN mode toggle (Shift tap)
    e = fresh()
    e.press(eng._K_SHIFT_L)
    e.release(eng._K_SHIFT_L)
    check('shift tap: enters EN mode', e._cn_mode is False)
    handled = e.press(ord('q'))
    check('EN mode: letters pass through', handled is False and not e._buffer)
    e.press(eng._K_SHIFT_L)
    e.release(eng._K_SHIFT_L)
    check('shift tap: back to CN mode', e._cn_mode is True)
    e.type_str('q')
    check('CN mode restored: q composes', e._buffer == 'q')

    # Shift+letter alone must NOT toggle mode (press, hold past tap window)
    e = fresh()
    e._shift_time = 0.0  # force "held too long"
    e._shift_tap = True
    e.release(eng._K_SHIFT_L)
    check('shift held: no mode toggle', e._cn_mode is True)

    # ---- punctuation
    e = fresh()
    e.press(ord(','))
    check('punct: , -> ，', e.committed == ['，'], str(e.committed))

    e = fresh()
    e.press(ord('"'))
    e.press(ord('"'))
    check('punct: quote pairing', e.committed == ['\u201c', '\u201d'],
          str(e.committed))

    e = fresh()
    e.type_str('q')
    e.press(ord('.'))
    check('punct with buffer: commits candidate then 。',
          e.committed == ['我', '。'], str(e.committed))

    e = fresh()
    e.press(eng._K_PERIOD, CTRL)  # Ctrl+. toggles punct off
    e.press(ord(','))
    check('punct toggle: ASCII , passes through',
          e._cn_punct is False and not e.committed)

    # ---- fullwidth
    check('to_fullwidth unit', eng.to_fullwidth('abc 123') == 'ａｂｃ　１２３',
          eng.to_fullwidth('abc 123'))
    e = fresh()
    e.press(ord('M'), CTRL | SHIFT)  # Ctrl+Shift+M
    check('fullwidth toggle on', e._fullwidth is True)
    e.type_str('jjjjjjjjjj')
    e.press(eng._K_SPACE)  # raw commit goes through fullwidth conversion
    check('fullwidth applies to raw commit',
          e.committed == [eng.to_fullwidth('jjjjjjjjjj')], str(e.committed))

    # ---- editing keys
    e = fresh()
    e.type_str('qz')
    e.press(eng._K_BACKSPACE)
    check('backspace trims buffer', e._buffer == 'q')
    e.press(eng._K_SPACE)
    check('after backspace commits 我', e.committed == ['我'], str(e.committed))

    e = fresh()
    e.type_str('q')
    e.press(eng._K_ESCAPE)
    check('escape clears buffer', e._buffer == '' and e._candidates == [])
    handled = e.press(eng._K_SPACE)
    check('escape then space: passthrough', handled is False and not e.committed)

    handled = fresh().press(eng._K_BACKSPACE)
    check('idle backspace passes through', handled is False)

    # ---- candidate navigation
    e = fresh()
    e.type_str('q')
    n = len(e._candidates)
    check('q has more than one page of candidates', n > eng._PAGE_SIZE, str(n))
    e.press(eng._K_PAGE_DOWN)
    check('Page_Down moves cursor to page 2',
          e._lookup.get_cursor_pos() == eng._PAGE_SIZE,
          str(e._lookup.get_cursor_pos()))
    expect = e._candidates[eng._PAGE_SIZE]
    e.press(eng._K_SPACE)
    check('space commits page-2 candidate', e.committed == [expect],
          f'{e.committed} vs {expect}')

    e = fresh()
    e.type_str('q')
    e.press(eng._K_DOWN)
    check('Down moves cursor', e._lookup.get_cursor_pos() == 1)
    expect = e._candidates[1]
    e.press(eng._K_SPACE)
    check('space commits cursor candidate', e.committed == [expect],
          f'{e.committed} vs {expect}')

    # ibus LookupTable navigation wraps circularly (Up at the first
    # candidate jumps to the last) — same behavior as ibus-table engines
    e = fresh()
    e.type_str('q')
    n = len(e._candidates)
    e.press(eng._K_UP)
    check('Up at first candidate wraps to last',
          e._lookup.get_cursor_pos() == n - 1,
          str(e._lookup.get_cursor_pos()))

    # regression: idle (no candidates) arrow/page keys must pass through —
    # ibus 1.5 LookupTable navigation returns True even on an empty table,
    # which used to swallow the application's cursor keys
    e = fresh()
    leaked = None
    for name, kv in (('Up', eng._K_UP), ('Down', eng._K_DOWN),
                     ('Left', eng._K_LEFT), ('Right', eng._K_RIGHT),
                     ('PageUp', eng._K_PAGE_UP), ('PageDown', eng._K_PAGE_DOWN),
                     ('minus', eng._K_MINUS), ('equal', eng._K_EQUAL)):
        if e.press(kv) or e.committed:
            leaked = name
            break
    check('idle arrow/page keys pass through', leaked is None,
          f'{leaked} was swallowed while idle')

    # after committing, the engine is idle again: arrows pass through
    e = fresh()
    e.type_str('q')
    e.press(eng._K_SPACE)
    handled = e.press(eng._K_RIGHT)
    check('post-commit arrow passes through',
          handled is False and e.committed == ['我'],
          f'handled={handled} committed={e.committed}')

    # ---- modifier handling (regression: Ctrl+C swallowing)
    e = fresh()
    e.type_str('q')
    handled = e.press(ord('c'), CTRL)  # Ctrl+C while composing
    check('Ctrl+C passes through, buffer intact',
          handled is False and e._buffer == 'q' and not e.committed)
    handled = e.press(ord('v'), CTRL)  # Ctrl+V
    check('Ctrl+V passes through', handled is False and not e.committed)
    handled = e.press(eng._K_TAB, ALT)  # Alt+Tab
    check('Alt+Tab passes through', handled is False and not e.committed)
    handled = e.press(eng._K_RETURN, SUPER)  # Super+Enter
    check('Super combo passes through', handled is False and not e.committed)

    # uppercase / CapsLock letter passes through, buffer intact
    e = fresh()
    e.type_str('q')
    handled = e.press(ord('A'), SHIFT)
    check('Shift+letter passes through', handled is False and e._buffer == 'q'
          and not e.committed)

    # ---- voice hold-to-talk (mocked; never touches the real daemon)
    # Pin combos so the suite is independent of the user's voice.json
    eng._voice_combos = [eng.parse_voice_combo('ctrl+alt+v')]
    e = fresh()
    handled = e.press(ord('v'), CTRL | ALT)  # V press
    check('V press starts voice session',
          handled is True and e._voice_active and e.voice_cmds == ['start'],
          f'cmds={e.voice_cmds} active={e._voice_active}')
    e.press(ord('v'), CTRL | ALT | RELEASE)  # V release
    check('V release stops voice session',
          not e._voice_active and e.voice_cmds == ['start', 'stop'],
          f'cmds={e.voice_cmds}')

    # duplicate press (GNOME shortcut + engine firing together) is idempotent
    e = fresh()
    e.press(ord('v'), CTRL | ALT)
    e.press(ord('v'), CTRL | ALT)
    check('duplicate V press is idempotent',
          e.voice_cmds == ['start'], f'cmds={e.voice_cmds}')

    # releasing a different held key (Ctrl) also ends the session
    e = fresh()
    e.press(ord('v'), CTRL | ALT)
    e.release(65513)  # Control_L
    check('Ctrl release ends voice session',
          not e._voice_active and e.voice_cmds == ['start', 'stop'],
          f'cmds={e.voice_cmds}')

    # ---- pure-modifier combo (e.g. ctrl+win): no third key needed
    eng._voice_combos = [eng.parse_voice_combo('ctrl+win')]
    e = fresh()
    e.press(eng._K_CTRL_L)  # Ctrl alone: not yet a combo
    check('modifier combo: first press does not trigger',
          not e._voice_active and not e.voice_cmds,
          f'cmds={e.voice_cmds}')
    handled = e.press(eng._K_SUPER_L, CTRL)  # Win while Ctrl held
    check('modifier combo: Ctrl+Win starts voice and passes through',
          e._voice_active and e.voice_cmds == ['start'] and handled is False,
          f'cmds={e.voice_cmds} handled={handled}')
    e.release(eng._K_SUPER_L, CTRL)
    check('modifier combo: release stops voice session',
          not e._voice_active and e.voice_cmds == ['start', 'stop'],
          f'cmds={e.voice_cmds}')
    # reversed order: Super first, then Ctrl — also triggers
    e = fresh()
    e.press(eng._K_SUPER_L)  # Super alone: not yet a combo
    check('modifier combo: Super alone does not trigger',
          not e._voice_active and not e.voice_cmds,
          f'cmds={e.voice_cmds}')
    handled = e.press(eng._K_CTRL_L, SUPER)  # Ctrl while Super held
    check('modifier combo: reversed order triggers on Ctrl press',
          e._voice_active and e.voice_cmds == ['start'] and handled is False,
          f'cmds={e.voice_cmds} handled={handled}')
    e.release(eng._K_CTRL_L, SUPER)
    check('modifier combo: Ctrl release stops voice',
          not e._voice_active and e.voice_cmds == ['start', 'stop'],
          f'cmds={e.voice_cmds}')

    # ---- voice combo parser (configurable hotkeys)
    check('parse ctrl+alt+v',
          eng.parse_voice_combo('ctrl+alt+v') == (CTRL | ALT, ord('v')),
          str(eng.parse_voice_combo('ctrl+alt+v')))
    check('parse alt+space',
          eng.parse_voice_combo('alt+space') == (ALT, 32),
          str(eng.parse_voice_combo('alt+space')))
    check('parse win alias',
          eng.parse_voice_combo('win+q') == (SUPER, ord('q')),
          str(eng.parse_voice_combo('win+q')))
    check('parse pure-modifier ctrl+win',
          eng.parse_voice_combo('ctrl+win') == (CTRL | SUPER, None),
          str(eng.parse_voice_combo('ctrl+win')))
    check('single modifier rejected',
          eng.parse_voice_combo('ctrl') is None)
    check('bare key rejected (never hijack a plain key)',
          eng.parse_voice_combo('v') is None)
    check('unknown modifier rejected',
          eng.parse_voice_combo('ctrl+bogus+v') is None)
    check('unknown key rejected',
          eng.parse_voice_combo('ctrl+alt+fn9') is None)

    # ---- voice live preview (interim text via preedit while holding)
    e = fresh()
    e.show_voice_preview('测试文本')
    check('voice preview stored', e._voice_preview == '测试文本')
    e.type_str('q')
    e.show_voice_preview('ignored')
    check('voice preview ignored while composing',
          e._voice_preview == '测试文本')
    e.press(eng._K_ESCAPE)
    e.clear_voice_preview()
    check('clear voice preview', e._voice_preview == '')

    # ---- EN mode ignores composition keys
    e = fresh()
    e._cn_mode = False
    handled = e.press(eng._K_SPACE)
    check('EN mode: space passthrough', handled is False)
    handled = e.press(51)
    check('EN mode: digit passthrough', handled is False)

    print()
    if FAILURES:
        print(f'{len(FAILURES)} FAILURES: {FAILURES}')
        return 1
    print('all engine tests passed')
    return 0


if __name__ == '__main__':
    sys.exit(main())