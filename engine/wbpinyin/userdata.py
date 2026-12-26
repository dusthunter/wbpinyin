"""User-maintained data: custom phrases + learned word frequency.

Two optional files under ~/.config/wbpinyin/ (paths injectable for tests):

  user_phrases.txt  one phrase per line (UTF-8):
                      短语         wubi code / pinyin derived from dicts
                      短语 abcdef  explicit wubi code (a-z), overriding
                    derivation
                    '#' comments and blank lines are ignored. The engine
                    only reads this file; it is reloaded on mtime change,
                    so edits take effect without restarting ibus.

  user_freq.json    {text: commit-count} written by the engine when a
                    candidate is picked. Writes are debounced and atomic.
                    Ranking follows ibus-table's best_candidates tiering:
                    exact-code match > user frequency > dictionary
                    frequency, so learning never displaces an exact match.
"""

import json
import os
import sys
import tempfile
import time

from gi.repository import GLib

_FLUSH_DELAY_SECONDS = 3
_MAX_PHRASE_PY_KEYS = 32    # pinyin combinations kept per phrase
_MAX_CHAR_READINGS = 3      # syllables considered per polyphonic char
_MAX_FREQ_ENTRIES = 5000    # learned entries kept (trimmed by count)

_CONFIG_DIR = os.path.expanduser('~/.config/wbpinyin')
_LOG_FILE = os.path.expanduser('~/.cache/wbpinyin/engine.log')


def _log(msg):
    line = f'[wbpinyin/userdata] {msg}'
    print(line, file=sys.stderr, flush=True)
    try:
        os.makedirs(os.path.dirname(_LOG_FILE), exist_ok=True)
        with open(_LOG_FILE, 'a', encoding='utf-8') as f:
            f.write(f'{time.strftime("%H:%M:%S")} {msg}\n')
    except OSError:
        pass


class UserData:
    """Custom phrases (pinned to the top) + learned frequency boosts."""

    def __init__(self, wubi, pinyin, phrases_path=None, freq_path=None):
        self._wubi = wubi
        self._pinyin = pinyin
        self.phrases_path = phrases_path or os.path.join(
            _CONFIG_DIR, 'user_phrases.txt')
        self.freq_path = freq_path or os.path.join(
            _CONFIG_DIR, 'user_freq.json')
        self._phrases = []         # [(text, wubi_code|None, pinyin_keys)]
        self._phrase_set = set()
        self._phrase_codes = {}    # text -> displayable wubi code
        self._freq = {}            # text -> commit count
        self._phrases_mtime = None
        self._freq_mtime = None
        self._dirty = False
        self._flush_source = 0
        self.reload()

    # ------------------------------------------------------------- loading

    def reload(self):
        self._reload_phrases()
        self._reload_freq()

    @staticmethod
    def _mtime(path):
        try:
            return os.stat(path).st_mtime_ns
        except OSError:
            return None

    def _reload_phrases(self):
        mt = self._mtime(self.phrases_path)
        if mt == self._phrases_mtime:
            return
        self._phrases_mtime = mt
        self._load_phrases()

    def _reload_freq(self):
        mt = self._mtime(self.freq_path)
        if mt == self._freq_mtime:
            return
        if mt is None:
            # file removed (e.g. user reset): forget learned counts so a
            # pending debounced flush cannot resurrect the stale file
            self._freq = {}
            self._dirty = False
            self._cancel_flush_timer()
            self._freq_mtime = None
            return
        if self._dirty:
            # external edit while unsaved counts exist: in-memory state
            # wins, the next flush overwrites the file
            self._freq_mtime = mt
            return
        self._freq_mtime = mt
        self._load_freq()

    def _load_phrases(self):
        try:
            with open(self.phrases_path, encoding='utf-8') as f:
                lines = f.readlines()
        except FileNotFoundError:
            self._phrases = []
            self._phrase_set = set()
            self._phrase_codes = {}
            return
        except (OSError, UnicodeDecodeError) as e:
            _log(f'phrase file unreadable ({e}); keeping previous list')
            return
        phrases = []
        codes = {}
        for lineno, line in enumerate(lines, 1):
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            parts = line.split(None, 1)
            text = parts[0]
            code = parts[1].strip().lower() if len(parts) > 1 else None
            if code is not None and not all('a' <= c <= 'z' for c in code):
                _log(f'phrase line {lineno}: invalid code {code!r}, '
                      f'deriving instead')
                code = None
            if code is None:
                code = self._derive_wubi(text)
            py = self._derive_pinyin(text)
            if code is None and not py:
                _log(f'phrase line {lineno}: {text!r} not derivable, '
                      f'skipped')
                continue
            phrases.append((text, code, py))
            if code:
                codes.setdefault(text, code)
        self._phrases = phrases
        self._phrase_codes = codes
        self._phrase_set = {t for t, _, _ in phrases}

    def _derive_wubi(self, text):
        parts = []
        for ch in text:
            code = self._wubi.code_of.get(ch)
            if not code:
                return None
            parts.append(code)
        return ''.join(parts)

    def _derive_pinyin(self, text):
        sets = []
        for ch in text:
            syls = self._pinyin.char2py.get(ch)
            if not syls:
                return ()
            sets.append(syls[:_MAX_CHAR_READINGS])
        keys = {''}
        for syls in sets:
            nxt = set()
            for k in keys:
                for s in syls:
                    nxt.add(k + s)
                    if len(nxt) >= _MAX_PHRASE_PY_KEYS:
                        break
                if len(nxt) >= _MAX_PHRASE_PY_KEYS:
                    break
            keys = nxt
        return tuple(sorted(keys))

    # ------------------------------------------------------------- matching

    def match_wubi(self, prefix):
        """Phrases whose (explicit or derived) wubi code starts with prefix.

        The length guard is 16, not WubiDict's 4: a derived phrase code
        concatenates per-char codes and may exceed 4 letters, so phrases
        stay matchable on their full derived code.
        """
        if not prefix or len(prefix) > 16:
            return []
        return [t for t, code, _ in self._phrases
                if code and code.startswith(prefix)]

    def match_pinyin(self, py):
        if not py:
            return []
        return [t for t, _, keys in self._phrases
                if any(k.startswith(py) for k in keys)]

    def is_phrase(self, text):
        return text in self._phrase_set

    def phrase_code_of(self, text):
        return self._phrase_codes.get(text)

    # ---------------------------------------------------------- frequency

    @property
    def boosts(self):
        """text -> user commit count (empty until something is learned)."""
        return self._freq

    def learn(self, text):
        if not text or text in self._phrase_set:
            return  # phrases are pinned on top already; don't pollute freq
        self._freq[text] = self._freq.get(text, 0) + 1
        self._dirty = True
        self._schedule_flush()

    def _schedule_flush(self):
        if not self._flush_source:
            self._flush_source = GLib.timeout_add_seconds(
                _FLUSH_DELAY_SECONDS, self._on_flush_timeout)

    def _on_flush_timeout(self):
        self._flush_source = 0
        self.flush()
        return False

    def _cancel_flush_timer(self):
        if self._flush_source:
            GLib.source_remove(self._flush_source)
            self._flush_source = 0

    def flush(self):
        """Persist pending counts (atomic write); safe to call any time."""
        self._cancel_flush_timer()
        if not self._dirty:
            return
        data = dict(sorted(self._freq.items(),
                           key=lambda kv: (-kv[1], kv[0]))
                    [:_MAX_FREQ_ENTRIES])
        if len(data) < len(self._freq):
            self._freq = data
        tmp_path = None
        try:
            os.makedirs(os.path.dirname(self.freq_path), exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(
                dir=os.path.dirname(self.freq_path), prefix='.user_freq.')
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
                f.write('\n')
            os.replace(tmp_path, self.freq_path)
        except OSError as e:
            _log(f'freq flush failed: {e}')
            return  # keep dirty; retry at the next trigger
        finally:
            if tmp_path is not None:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
        self._dirty = False
        self._freq_mtime = self._mtime(self.freq_path)

    def _load_freq(self):
        try:
            with open(self.freq_path, encoding='utf-8') as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError('not a JSON object')
            freq = {}
            for k, v in data.items():
                if isinstance(k, str) and isinstance(v, int) and v > 0:
                    freq[k] = v
            self._freq = freq
        except FileNotFoundError:
            self._freq = {}
        except (ValueError, OSError, UnicodeDecodeError) as e:
            _log(f'freq file unusable ({e}); quarantining, starting fresh')
            self._freq = {}
            try:
                if os.path.exists(self.freq_path):
                    os.replace(self.freq_path, self.freq_path + '.bak')
            except OSError:
                pass