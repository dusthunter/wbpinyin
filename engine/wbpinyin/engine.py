"""Wubi-Pinyin mixed input engine (IBus.Engine implementation).

Input model
-----------
- Chinese mode is the default. Lowercase letters build a code buffer.
- Candidates = Wubi 86 prefix matches first, then pinyin matches (deduped),
  so Wubi dominates while pinyin seamlessly covers unknown characters.
- An apostrophe (') switches the buffer to pinyin-only lookup
  (e.g. xi'an -> 西安).

Key bindings (Chinese mode)
---------------------------
- Shift (tap)          toggle Chinese/English mode
- Ctrl+period          toggle Chinese/English punctuation
- Ctrl+Shift+M         toggle fullwidth/halfwidth output
- Voice combo          hold-to-talk voice input (default Ctrl+Alt+V;
                       voice.json keyboard_combos, pure-modifier combos
                       like 'ctrl+win' supported)
- Space                commit current candidate, or raw buffer if none
- Enter                commit raw buffer (typed code), bypass candidates
- 1-6                  pick candidate on the current page (6 per page)
- Backspace / Escape   delete / clear buffer
- PageUp/PageDown, -, =, [, ]   page candidates
- Up/Down, Left/Right  move candidate cursor
"""

import atexit
import os
import time

from gi.repository import GLib, IBus

from .dicts import FUZZY_GROUPS, PinyinDict, WubiDict
from .ipc import DAEMON_SOCK, unix_call
from .userdata import UserData

# Diagnostic state tracking (voice-insertion debugging). Counters and a log
# file let us see, after the fact, whether focus reached the engine and what
# happened at each voice insert.
_STATS = {
    'focus_in': 0, 'focus_out': 0, 'reset': 0, 'disable': 0,
    'insert': 0, 'insert_ok': 0, 'insert_no_current': 0,
}
_LOG_FILE = os.path.expanduser('~/.cache/wbpinyin/engine.log')

# keyvals (verified against IBus 1.5 introspection)
_K_A = 97
_K_Z = 122
_K_V = 118
_K_M_SHIFTED = 77  # 'M' arrives as uppercase keyval when Shift is held
_K_SPACE = 32
_K_RETURN, _K_KP_ENTER = 65293, 65421
_K_ESCAPE, _K_BACKSPACE, _K_TAB = 65307, 65288, 65289
_K_PAGE_UP, _K_PAGE_DOWN = 65365, 65366
_K_KP_PAGE_UP, _K_KP_PAGE_DOWN = 65434, 65435
_K_UP, _K_DOWN, _K_LEFT, _K_RIGHT = 65362, 65364, 65361, 65363
_K_PERIOD, _K_MINUS, _K_EQUAL = 46, 45, 61
_K_BRACKET_LEFT, _K_BRACKET_RIGHT = 91, 93
_K_APOSTROPHE = 39
_K_SHIFT_L, _K_SHIFT_R = 65505, 65506
_K_CTRL_L, _K_CTRL_R = 65507, 65508
_K_ALT_L, _K_ALT_R = 65513, 65514
_K_SUPER_L, _K_SUPER_R = 65515, 65516

_M_SHIFT = IBus.ModifierType.SHIFT_MASK
_M_CTRL = IBus.ModifierType.CONTROL_MASK
_M_ALT = IBus.ModifierType.MOD1_MASK
_M_SUPER = IBus.ModifierType.SUPER_MASK
_M_RELEASE = IBus.ModifierType.RELEASE_MASK

_PAGE_SIZE = 6
_CAND_CAP = 30
_SHIFT_TAP_SECONDS = 0.3

# ASCII punctuation -> Chinese; quotes are pairs handled with state
PUNCT_MAP = {
    ',': '，',
    '.': '。',
    '\\': '、',  # dunhao: the conventional \ key; / stays a slash
    ';': '；',
    '?': '？',
    '!': '！',
    ':': '：',
    '<': '《',
    '>': '》',
    '(': '（',
    ')': '）',
    '[': '【',
    ']': '】',
    '~': '～',
    '"': '\u201c',
    "'": '\u2018',
}
QUOTE_OPEN = {'"': '\u201c', "'": '\u2018'}
QUOTE_CLOSE = {'"': '\u201d', "'": '\u2019'}

_dicts = None


def get_dicts():
    """Process-wide singleton dictionary holder."""
    global _dicts
    if _dicts is None:
        _dicts = (WubiDict(), PinyinDict())
    return _dicts


# --- voice hotkey combos (configurable; default Ctrl+Alt+V) ---------------

_VOICE_DEFAULT_COMBOS = ['ctrl+alt+v']

_MODIFIER_KEYS = {
    'ctrl': _M_CTRL, 'control': _M_CTRL,
    'alt': _M_ALT,
    'shift': _M_SHIFT,
    'super': _M_SUPER, 'win': _M_SUPER, 'meta': _M_SUPER,
}

# modifier keyvals per mask bit — for pure-modifier combo matching
_MODIFIER_KEYVALS = {
    _M_CTRL: (_K_CTRL_L, _K_CTRL_R),
    _M_ALT: (_K_ALT_L, _K_ALT_R),
    _M_SHIFT: (_K_SHIFT_L, _K_SHIFT_R),
    _M_SUPER: (_K_SUPER_L, _K_SUPER_R),
}

_KEY_NAMES = {
    'space': _K_SPACE, 'tab': _K_TAB,
    'enter': _K_RETURN, 'return': _K_RETURN,
    'esc': _K_ESCAPE, 'escape': _K_ESCAPE,
    'backspace': _K_BACKSPACE,
    'up': _K_UP, 'down': _K_DOWN, 'left': _K_LEFT, 'right': _K_RIGHT,
    'pageup': _K_PAGE_UP, 'pagedown': _K_PAGE_DOWN,
    'minus': _K_MINUS, 'equal': _K_EQUAL, 'period': _K_PERIOD,
    'comma': 44, 'quote': _K_APOSTROPHE, 'slash': 47, 'backslash': 92,
    'grave': 96, 'bracketleft': _K_BRACKET_LEFT,
    'bracketright': _K_BRACKET_RIGHT,
}


def _key_value(name):
    name = name.lower()
    if name in _KEY_NAMES:
        return _KEY_NAMES[name]
    if len(name) == 1:
        if 'a' <= name <= 'z' or '0' <= name <= '9':
            return ord(name)
        if 'A' <= name <= 'Z':
            return ord(name.lower())
    return None


def parse_voice_combo(spec):
    """'ctrl+alt+v' -> (modifier_mask, keyval); 'ctrl+win' -> (mask, None).

    At least two parts are required so a bare key or bare modifier is never
    hijacked. A spec made purely of modifiers (e.g. 'ctrl+win') yields
    keyval None and fires on the press of any of its modifiers while the
    others are held down — hold-to-talk without a third key.
    """
    parts = [p.strip().lower() for p in str(spec).split('+') if p.strip()]
    if len(parts) < 2:
        return None
    if all(p in _MODIFIER_KEYS for p in parts):
        mask = 0
        for mod in parts:
            mask |= _MODIFIER_KEYS[mod]
        return (mask, None) if mask else None
    key = _key_value(parts[-1])
    if key is None:
        return None
    mask = 0
    for mod in parts[:-1]:
        if mod not in _MODIFIER_KEYS:
            return None
        mask |= _MODIFIER_KEYS[mod]
    if mask == 0:
        return None
    return (mask, key)


_voice_combos = None


def get_voice_combos():
    """Configured voice combos as [(mask, keyval)]; cached per process."""
    global _voice_combos
    if _voice_combos is None:
        import json
        import os
        specs = _VOICE_DEFAULT_COMBOS
        path = os.path.expanduser('~/.config/wbpinyin/voice.json')
        try:
            with open(path, encoding='utf-8') as f:
                cfg = json.load(f)
            kc = cfg.get('keyboard_combos')
            if isinstance(kc, list) and kc:
                specs = kc
        except Exception:  # noqa: BLE001
            pass
        combos = [c for c in (parse_voice_combo(s) for s in specs) if c]
        _voice_combos = combos or [parse_voice_combo(_VOICE_DEFAULT_COMBOS[0])]
    return _voice_combos


_fuzzy_cfg = None


def get_fuzzy_config():
    """(enabled, groups) from ~/.config/wbpinyin/engine.json, cached per
    process — restart ibus after edits (same as voice combos). Tests may
    pin ``engine._fuzzy_cfg`` so the suite never reads the real config.
    """
    global _fuzzy_cfg
    if _fuzzy_cfg is None:
        import json
        path = os.path.expanduser('~/.config/wbpinyin/engine.json')
        fp = {}
        try:
            with open(path, encoding='utf-8') as f:
                fp = (json.load(f) or {}).get('fuzzy_pinyin') or {}
        except Exception:  # noqa: BLE001
            pass
        enabled = bool(fp.get('enabled'))
        groups = fp.get('groups')
        if groups is None:
            groups = tuple(FUZZY_GROUPS)
        elif isinstance(groups, list):
            groups = tuple(g for g in groups
                           if isinstance(g, str) and g in FUZZY_GROUPS)
        else:
            groups = ()
        _fuzzy_cfg = (enabled, groups)
    return _fuzzy_cfg


_user_data = None


def get_user_data():
    """Process-wide UserData singleton (custom phrases + learned frequency).

    Tests may pin ``engine._user_data`` to a temp-path instance, mirroring
    the ``_voice_combos`` pinning pattern, so the suite never touches the
    real ~/.config/wbpinyin.
    """
    global _user_data
    if _user_data is None:
        wubi, pinyin = get_dicts()
        _user_data = UserData(wubi, pinyin)
        atexit.register(_user_data.flush)
    return _user_data


def to_fullwidth(text):
    out = []
    for ch in text:
        o = ord(ch)
        if 0x21 <= o <= 0x7E:
            out.append(chr(o - 0x20 + 0xFF00))
        elif ch == ' ':
            out.append('\u3000')
        else:
            out.append(ch)
    return ''.join(out)


class WbpinyinEngine(IBus.Engine):
    __gtype_name__ = 'WbpinyinEngine'

    # latest engine instance with focus; used by voice text injection
    current = None

    def __init__(self):
        super().__init__()
        self._buffer = ''
        self._candidates = []
        self._cn_mode = True
        self._cn_punct = True
        self._fullwidth = False
        self._quote_open = {'"': True, "'": True}
        self._lookup = IBus.LookupTable.new(_PAGE_SIZE, 0, True, True)
        self._shift_time = 0.0
        self._shift_tap = False
        self._voice_active = False
        self._voice_preview = ''
        self._wubi, self._pinyin = get_dicts()
        self._init_props()

    # ------------------------------------------------------------------ keys

    def do_process_key_event(self, keyval, keycode, state):
        is_press = (state & _M_RELEASE) == 0
        ctrl = bool(state & _M_CTRL)
        alt = bool(state & _M_ALT)
        shift = bool(state & _M_SHIFT)

        # Voice hold-to-talk: pressing a configured combo (default
        # Ctrl+Alt+V; pure-modifier combos like Ctrl+Win also supported)
        # starts recording; releasing any key ends it. Works in CN/EN modes.
        # The GNOME global shortcut also fires on the press, but its CLI
        # stands aside while this engine is active, so no double trigger.
        if is_press:
            matched, modifier_only = self._voice_combo_matched(keyval, state)
            if matched:
                if not self._voice_active:
                    self._voice_active = True
                    self._voice_cmd('start')
                if not modifier_only:
                    return True
                # Pure-modifier trigger: do NOT consume the key event, so
                # the application keeps a consistent modifier press/release
                # pair; fall through to the pass-through below.
        # Releasing any key while a voice session is active ends it (the
        # user may let go of the combo key or a modifier first); fall through
        # so the release is then processed normally.
        if not is_press and self._voice_active:
            self._voice_active = False
            self._voice_cmd('stop')

        # Shift tap -> toggle CN/EN (press+release without other keys)
        if keyval in (_K_SHIFT_L, _K_SHIFT_R):
            if is_press:
                self._shift_time = time.monotonic()
                self._shift_tap = True
            else:
                if self._shift_tap and \
                        time.monotonic() - self._shift_time < _SHIFT_TAP_SECONDS:
                    self._toggle_cn_en()
                self._shift_tap = False
            return True
        if not is_press:
            return False
        self._shift_tap = False

        # fullwidth toggle
        if ctrl and shift and not alt and keyval == _K_M_SHIFTED:
            self._toggle_fullwidth()
            return True
        # CN/EN punctuation toggle
        if ctrl and not alt and not shift and keyval == _K_PERIOD:
            self._toggle_cn_punct()
            return True

        # unhandled modifier combos (Ctrl+C, Alt+Tab, Super+...) belong to
        # the application: pass them through (engine combos checked above)
        if ctrl or alt or (state & _M_SUPER):
            return False

        if not self._cn_mode:
            return False  # English mode: pass everything through

        buf = self._buffer
        # uppercase letters (Shift+letter, CapsLock): pass through
        if 65 <= keyval <= 90:
            return False
        # letters
        if _K_A <= keyval <= _K_Z:
            self._buffer += chr(keyval)
            self._update()
            return True
        if keyval == _K_APOSTROPHE and buf:
            self._buffer += "'"
            self._update()
            return True
        if keyval == _K_TAB:
            if buf:
                self._commit_raw(buf)
            return False

        # Space commits the current candidate; Enter commits the raw buffer
        # (classic IME / ibus-table behaviour, so typed English goes on
        # screen as typed). Idle buffer passes through to the application.
        if keyval == _K_SPACE:
            if buf:
                self._commit_current_or_raw()
                return True
            return False
        if keyval in (_K_RETURN, _K_KP_ENTER):
            if buf:
                self._commit_raw(buf)
                return True
            return False
        # number selection while composing (1-<page size> pick within the
        # current page; digits beyond the page are consumed as no-ops so they
        # never select an invisible candidate nor leak into the application);
        # an idle buffer must pass digits through to the application
        if 49 <= keyval <= 57:
            if buf and self._candidates:
                idx = keyval - 49
                page_size = self._lookup.get_page_size()
                base = (self._lookup.get_cursor_pos() // page_size) * page_size
                pos = base + idx
                if idx < page_size and pos < len(self._candidates):
                    get_user_data().learn(self._candidates[pos])
                    self._commit_text(self._candidates[pos])
                return True

        # editing
        if keyval == _K_BACKSPACE:
            if buf:
                self._buffer = buf[:-1]
                self._update()
                return True
            return False
        if keyval == _K_ESCAPE:
            if buf or self._candidates:
                self._buffer = ''
                self._update()
                return True
            return False

        # candidate navigation: only while candidates exist. NOTE: on ibus
        # 1.5's LookupTable, navigation calls on an EMPTY table still return
        # True, so gating is mandatory — otherwise idle arrow/page keys get
        # swallowed and the application's cursor can never move.
        if self._candidates:
            if keyval in (_K_PAGE_UP, _K_KP_PAGE_UP, _K_MINUS, _K_BRACKET_LEFT):
                return self._page(-1)
            if keyval in (_K_PAGE_DOWN, _K_KP_PAGE_DOWN, _K_EQUAL, _K_BRACKET_RIGHT):
                return self._page(1)
            if keyval in (_K_UP, _K_LEFT):
                return self._cursor(-1)
            if keyval in (_K_DOWN, _K_RIGHT):
                return self._cursor(1)

        # punctuation
        if keyval < 128:
            ch = chr(keyval)
            if ch in PUNCT_MAP:
                if not self._cn_punct:
                    return False  # English punctuation: pass through
                if buf:
                    self._commit_current_or_raw()
                if ch in QUOTE_OPEN:
                    mapped = QUOTE_OPEN[ch] if self._quote_open[ch] else QUOTE_CLOSE[ch]
                    self._quote_open[ch] = not self._quote_open[ch]
                else:
                    mapped = PUNCT_MAP[ch]
                self._commit_text(mapped)
                return True

        return False  # F-keys and unhandled combos: pass through

    # ------------------------------------------------------------- actions

    def _toggle_cn_en(self):
        self._set_cn_mode(not self._cn_mode)

    def _toggle_cn_punct(self):
        self._set_cn_punct(not self._cn_punct)

    def _toggle_fullwidth(self):
        self._set_fullwidth(not self._fullwidth)

    def _set_cn_mode(self, on):
        self._cn_mode = on
        self._buffer = ''
        self._update()
        self._sync_props()

    def _set_cn_punct(self, on):
        self._cn_punct = on
        self._sync_props()

    def _set_fullwidth(self, on):
        self._fullwidth = on
        self._sync_props()

    # --- input-method menu / panel indicator properties --------------
    # gnome-shell replaces the panel indicator text with the symbol of
    # the top-level 'InputMode' property (1-2 grapheme clusters); the
    # other toggles surface as switches in the input-source menu. The
    # 'InputMode' key spelling is case-sensitive (ibus convention).

    def _init_props(self):
        self._props = {}
        self._prop_list = IBus.PropList()
        for key, label, tooltip, symbol in (
                ('InputMode', '中文输入 (Shift)', '切换中/英文输入', '中'),
                ('CnPunct', '中文标点 (Ctrl+.)', '切换中/英文标点', None),
                ('Fullwidth', '全角输出 (Ctrl+Shift+M)',
                 '切换全角/半角输出', None)):
            kwargs = {
                'key': key,
                'prop_type': IBus.PropType.TOGGLE,
                'label': IBus.Text.new_from_string(label),
                'tooltip': IBus.Text.new_from_string(tooltip),
                'sensitive': True,
                'visible': True,
                'state': IBus.PropState.UNCHECKED,
            }
            if symbol is not None:
                kwargs['symbol'] = IBus.Text.new_from_string(symbol)
            prop = IBus.Property(**kwargs)
            self._props[key] = prop
            self._prop_list.append(prop)
        self._apply_prop_state()

    def _apply_prop_state(self):
        self._props['InputMode'].set_symbol(
            IBus.Text.new_from_string('中' if self._cn_mode else '英'))
        self._props['InputMode'].set_state(
            IBus.PropState.CHECKED if self._cn_mode
            else IBus.PropState.UNCHECKED)
        self._props['CnPunct'].set_state(
            IBus.PropState.CHECKED if self._cn_punct
            else IBus.PropState.UNCHECKED)
        self._props['Fullwidth'].set_state(
            IBus.PropState.CHECKED if self._fullwidth
            else IBus.PropState.UNCHECKED)

    def _sync_props(self):
        self._apply_prop_state()
        if self.get_connection() is None:
            return  # offline (unit tests): nothing to push
        for prop in self._props.values():
            self.update_property(prop)

    def _register_props(self):
        if self.get_connection() is None:
            return
        self.register_properties(self._prop_list)

    def do_property_activate(self, prop_key,
                            prop_state=IBus.PropState.UNCHECKED):
        checked = prop_state == IBus.PropState.CHECKED
        if prop_key == 'InputMode':
            self._set_cn_mode(checked)
        elif prop_key == 'CnPunct':
            self._set_cn_punct(checked)
        elif prop_key == 'Fullwidth':
            self._set_fullwidth(checked)

    def _voice_cmd(self, cmd):
        resp = unix_call(DAEMON_SOCK, {'cmd': cmd}, timeout=2.0)
        state = resp.get('state', '')
        if not state or state == 'error':
            _log(f'voice daemon issue ({cmd}): '
                 f'{resp.get("error", state or "no response")}')

    def _voice_combo_matched(self, keyval, state):
        """Returns (matched, modifier_only). A pure-modifier combo fires on
        the press of any of its modifiers while the others are held, so
        either press order triggers it."""
        for mask, kv in get_voice_combos():
            if kv is not None:
                if keyval == kv and (state & mask) == mask:
                    return True, False
            else:
                for bit, keyvals in _MODIFIER_KEYVALS.items():
                    if keyval in keyvals and (mask & bit):
                        rest = mask & ~bit
                        if (state & rest) == rest or (state & mask) == mask:
                            return True, True
        return False, False

    # ----------------------------------------------------- voice preview

    def show_voice_preview(self, text):
        """Interim voice transcription shown as preedit while holding to
        talk (边说边上屏). Ignored while a composition buffer is active so
        typing is never clobbered."""
        if self._buffer:
            return
        self._voice_preview = text
        if text:
            self.update_preedit_text(
                IBus.Text.new_from_string(text), len(text), True)
        else:
            self.update_preedit_text(IBus.Text.new_from_string(''), 0, False)

    def clear_voice_preview(self):
        self._voice_preview = ''
        if not self._buffer:
            self.update_preedit_text(IBus.Text.new_from_string(''), 0, False)

    # ----------------------------------------------------------- candidates

    def _compute_candidates(self):
        buf = self._buffer
        if not buf:
            return []
        ud = get_user_data()
        ud.reload()

        # custom phrases lead everything: explicit user intent outranks
        # dictionary ranking (wubi-prefix hits first, then pinyin hits)
        phrase_hits = []
        if "'" not in buf:
            phrase_hits = ud.match_wubi(buf)
        py = buf.replace("'", '')
        if py:
            phrase_hits += ud.match_pinyin(py)
        phrase_out = []
        seen = set()
        for t in phrase_hits:
            if t not in seen:
                seen.add(t)
                phrase_out.append(t)

        # ibus-table best_candidates tiering: exact full-code wubi match
        # first, then other wubi, then pinyin; learned user frequency
        # reorders WITHIN a tier (stable), never across tiers
        exact, wubi_rest, py_rest = [], [], []
        if "'" not in buf:
            for t in self._wubi.lookup(buf, 10):
                if t in seen:
                    continue
                seen.add(t)
                if self._wubi.code_of.get(t) == buf:
                    exact.append(t)
                else:
                    wubi_rest.append(t)
        if py:
            # a full syllable carries up to 40 weight-ranked single chars;
            # cap 10 hid common ones from the list entirely (尾 ranks 19
            # for "wei") — deepen to 20 for full syllables only
            py_cap = 20 if py in self._pinyin.syllable_set else 10
            for t in self._pinyin.lookup(py, py_cap,
                                         prefer_words=("'" in buf)):
                if t not in seen:
                    seen.add(t)
                    py_rest.append(t)
            enabled, fuzzy_groups = get_fuzzy_config()
            if enabled and fuzzy_groups:
                # fuzzy variants are looked up like the exact query and
                # appended strictly after its results (seen-dedup keeps
                # exact matches on top within the pinyin tier)
                for v in self._pinyin.fuzzy_variants(py, fuzzy_groups):
                    v_cap = 20 if v in self._pinyin.syllable_set else 10
                    for t in self._pinyin.lookup(v, v_cap):
                        if t not in seen:
                            seen.add(t)
                            py_rest.append(t)
        boosts = ud.boosts
        if boosts:
            exact.sort(key=lambda t: -boosts.get(t, 0))
            wubi_rest.sort(key=lambda t: -boosts.get(t, 0))
            py_rest.sort(key=lambda t: -boosts.get(t, 0))
        return (phrase_out + exact + wubi_rest + py_rest)[:_CAND_CAP]

    def _update(self):
        self._candidates = self._compute_candidates()

        text = IBus.Text.new_from_string(self._buffer)
        if self._buffer:
            attrs = IBus.AttrList()
            attrs.append(IBus.Attribute.new(
                IBus.AttrType.UNDERLINE, IBus.AttrUnderline.SINGLE,
                0, len(self._buffer)))
            text.set_attributes(attrs)
        self.update_preedit_text(text, len(self._buffer), bool(self._buffer))

        self._lookup.clear()
        for t in self._candidates:
            self._lookup.append_candidate(
                IBus.Text.new_from_string(self._display_for(t)))
        self._lookup.set_cursor_pos(0)
        self.update_lookup_table(self._lookup, bool(self._candidates))
        # Candidates now carry their wubi code (_display_for); the pinyin
        # reading display was removed as not useful for a wubi user. Clear
        # any stale auxiliary text.
        self.update_auxiliary_text(IBus.Text.new_from_string(''), False)

    def _display_for(self, text):
        """Candidate text with its wubi code appended, e.g. '多 qqu'.
        Custom phrases show their explicit-or-derived code the same way."""
        code = (get_user_data().phrase_code_of(text)
                or self._wubi.code_of.get(text))
        return f'{text} {code}' if code else text

    def _commit_current_or_raw(self):
        if self._candidates:
            pos = self._lookup.get_cursor_pos()
            if 0 <= pos < len(self._candidates):
                get_user_data().learn(self._candidates[pos])
                self._commit_text(self._candidates[pos])
                return
        self._commit_raw(self._buffer)

    def _commit_text(self, text):
        if self._fullwidth:
            text = to_fullwidth(text)
        self.commit_text(IBus.Text.new_from_string(text))
        self._buffer = ''
        self._update()

    def _commit_raw(self, text):
        self._commit_text(text)

    def _page(self, direction):
        if not self._candidates:
            return False
        moved = self._lookup.page_up() if direction < 0 else self._lookup.page_down()
        if moved:
            self.update_lookup_table(self._lookup, bool(self._candidates))
        # consume navigation keys while composing even at page boundaries,
        # so '=' etc. never leak into the application
        return True

    def _cursor(self, direction):
        if not self._candidates:
            return False
        moved = self._lookup.cursor_up() if direction < 0 else self._lookup.cursor_down()
        if moved:
            self.update_lookup_table(self._lookup, bool(self._candidates))
        return True

    # vfuncs, in case the daemon/panel drives navigation directly
    def do_page_up(self):
        return self._page(-1)

    def do_page_down(self):
        return self._page(1)

    def do_cursor_up(self):
        return self._cursor(-1)

    def do_cursor_down(self):
        return self._cursor(1)

    # -------------------------------------------------------------- hooks

    def do_focus_in(self):
        WbpinyinEngine.current = self
        _STATS['focus_in'] += 1
        _log(f'focus_in: current set (focus_in=#{_STATS["focus_in"]})')
        self._register_props()

    def do_focus_out(self):
        _STATS['focus_out'] += 1
        _log(f'focus_out (focus_out=#{_STATS["focus_out"]}, '
             f'current_is_self={WbpinyinEngine.current is self})')
        if self._buffer or self._candidates:
            self._buffer = ''
            self._update()
        # a half-open quote must not carry into the next app's context
        self._quote_open = {'"': True, "'": True}
        get_user_data().flush()

    def do_reset(self):
        # NOTE: reset only clears the composition state; the engine instance
        # stays valid and can still commit. GTK4 apps fire reset frequently on
        # interaction, so clearing `current` here made voice insertion fail
        # whenever it landed in a post-reset window. Keep `current` sticky and
        # only clear it on disable (engine truly turned off).
        _STATS['reset'] += 1
        self._buffer = ''
        self._candidates = []
        self._update()
        _log(f'reset (reset=#{_STATS["reset"]}, current kept='
             f'{WbpinyinEngine.current is not None})')

    def do_disable(self):
        _STATS['disable'] += 1
        cleared = WbpinyinEngine.current is self
        self._buffer = ''
        self._update()
        if cleared:
            WbpinyinEngine.current = None
        get_user_data().flush()
        _log(f'disable (disable=#{_STATS["disable"]}, current_cleared={cleared})')


def _log(msg):
    import sys
    line = f'[wbpinyin] {msg}'
    print(line, file=sys.stderr, flush=True)
    try:
        os.makedirs(os.path.dirname(_LOG_FILE), exist_ok=True)
        with open(_LOG_FILE, 'a', encoding='utf-8') as f:
            f.write(f'{time.strftime("%H:%M:%S")} {msg}\n')
    except OSError:
        pass