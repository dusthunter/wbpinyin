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
    # silero speech probability; whisper's 0.5 default clips the onset of
    # quiet speech (room noise floor here is ~22 RMS, so 0.35 is safe)
    'vad_threshold': 0.35,
    # whisper initial prompt: domain vocabulary so homophones land on the
    # user's terms (候选/错字/语音输入) instead of lookalikes (侯选/措置/语言书)
    # natural punctuated sentence: biases vocabulary AND punctuation style
    # (whisper often drops punctuation on short quiet clips)
    'asr_prompt': ('语音输入：候选词、词库、五笔编码、简码、拼音、输入法、'
                   '上屏、提交、鼠标、中键、快捷键、顺序、词频、速度、体验、'
                   '停顿、测试。识别结果自动添加标点符号。'),
    # quiet-clip gain: clips whose loudest 0.1s RMS is below the target get
    # scaled up (this laptop mic records speech around 200-900 peak RMS;
    # ~865 decoded cleanly, 184-313 produced homophone errors)
    'gain_target_rms': 800,
    'gain_max': 6.0,
    # pluggable ASR engines (sidecar HTTP servers): 'whisper' (whisper.cpp)
    # or the FunASR family 'paraformer' / 'sensevoice' (one shared sidecar)
    'asr_engine': 'whisper',
    'funasr_python': '',       # venv python with torch+funasr (set by setup)
    'funasr_port': 27184,
    'funasr_punc': 'ct-punc',
    'funasr_vad': 'fsmn-vad',
    'funasr_timeout': 180.0,
    'paraformer_model': 'paraformer-zh',
    'sensevoice_model': 'iic/SenseVoiceSmall',
    # pinned to zh per the house rule (auto-detect once misheard Chinese
    # as English); SenseVoice handles zh-en code-switching under zh
    'sensevoice_language': 'zh',
    # ITN off: SenseVoice's own punctuation then collides with ct-punc
    # (observed "you. , ask" double-punctuation); ct-punc alone is the
    # clean, proven path. Re-enable only if number normalization is wanted
    'sensevoice_itn': False,
    # recording
    'sample_rate': 16000,
    # tuned for a quiet laptop mic: speech here measured below 400 RMS,
    # which made the silence detector miss it and cut hold sessions short
    'silence_threshold': 150,
    # toggle-mode auto-stop: silence this long ends the recording
    'silence_timeout': 2.5,
    # hold-to-talk backstop: even while held, this much silence ends it;
    # generous so thinking pauses mid-sentence don't cut the recording
    'hold_silence_timeout': 15.0,
    'min_duration': 0.4,
    'max_duration': 60.0,
    # seconds of audio kept from just before the button press (ring buffer)
    'pre_roll': 0.3,
    # live preview while holding (边说边上屏): interim transcription shown
    # as engine preedit every preview_interval seconds
    'voice_preview': True,
    'preview_interval': 1.5,
    'preview_min_seconds': 1.0,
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