"""Voice daemon configuration (~/.config/wbpinyin/voice.json)."""

import json
import os

CONFIG_PATH = os.path.expanduser('~/.config/wbpinyin/voice.json')

DEFAULTS = {
    # filled in by the installer (or set manually for a dev checkout)
    'server_bin': '',
    'model': '',
    'public_dir': '',
    # ASR
    'language': 'zh',
    'host': '127.0.0.1',
    'port': 27183,
    'server_timeout': 60.0,
    'vad': True,
    'vad_model': '',
    # recording
    'sample_rate': 16000,
    'silence_threshold': 400,
    # toggle-mode auto-stop: silence this long ends the recording
    'silence_timeout': 2.5,
    # hold-to-talk backstop: even while held, this much silence ends it
    'hold_silence_timeout': 5.0,
    'min_duration': 0.4,
    'max_duration': 60.0,
    'beep': True,
    # engine fallback
    'engine_name': 'wbpinyin',
    # mouse hold-to-talk (evdev; needs the user in the `input` group)
    'mouse_enabled': True,
    'mouse_device_match': 'MX Master',
    # button code or name (e.g. 279 / 'BTN_TASK'); None = disabled until the
    # user picks one with `wbpinyin-voice probe`
    'mouse_button': None,
}


def load():
    cfg = dict(DEFAULTS)
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, encoding='utf-8') as f:
                user = json.load(f)
            if isinstance(user, dict):
                cfg.update({k: v for k, v in user.items() if k in DEFAULTS})
        except (json.JSONDecodeError, OSError):
            pass
    return cfg


def save(cfg):
    os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
    with open(CONFIG_PATH, 'w', encoding='utf-8') as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)