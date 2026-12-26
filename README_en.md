# wbpinyin — Wubi + Pinyin input method for ibus, with local voice input

In the AI era, getting "an answer" is no longer hard — expressing what's in
your head to the machine is. Typing has become the bottleneck of the
human–AI loop. wbpinyin tries to make that step fast and comfortable: Wubi
users keep their muscle-memory code table, Pinyin users get a full-dictionary
fallback, and when you'd rather not type, hold a button and speak. Three
routes, one destination: text on screen at the speed of thought.

Linux (GNOME/Wayland, ibus) input method, Chinese 文档: [README.md](README.md)

- **Wubi 86 + Pinyin mixed input** — type Wubi codes; characters you don't
  know fall back to Pinyin with no mode switch (`xi'an`-style separators
  supported). Dictionaries: Jidian Wubi 86 (136k entries, Jishuang word
  frequencies) + Rime Simplified-Pinyin (60k words). Candidate order matches
  Jidian Wubi (exact full-code match first, then user frequency, then
  dictionary frequency), and every candidate shows its Wubi code
  (e.g. `多 qqu`).
- **User frequency & custom phrases** — picking a candidate teaches the
  engine (counts persist in `~/.config/wbpinyin/user_freq.json`; raw-code
  commits and voice input never count). Phrases listed in
  `~/.config/wbpinyin/user_phrases.txt` — with auto-derived or explicit Wubi
  codes — always pin to the top of the candidate list. Both files hot-reload.
- **Fuzzy pinyin** — optional equivalence groups (retroflex zh/z ch/c sh/s,
  nasal n/l, f/h, front/back nasals an/ang en/eng in/ing) configured in
  `~/.config/wbpinyin/engine.json` (off by default); fuzzy candidates rank
  strictly after exact-pinyin ones and never disturb Wubi matching.
- **Voice input** — hold a mouse button or Ctrl+Alt+V, speak, release, and the
  text is committed. PipeWire on-demand recording (the microphone opens *only*
  while the key is held), local inference, fully offline, Chinese by default,
  with live preview while you speak. Three interchangeable engines via
  `voice.json`: `paraformer` (daily: accurate Chinese, native punctuation,
  fast) / `whisper` (best mixed CN-EN) / `sensevoice` (multilingual
  compromise).
- **Shortcuts** — Shift (CN/EN), Ctrl+. (CN/EN punctuation), Ctrl+Shift+M
  (full/half width); the panel indicator shows 中/英 live, and punctuation
  /fullwidth state appears as clickable switches in the input-source menu
  (the dunhao 、 commits from the `\` key; `/` stays a slash, as in
  mainstream IMEs).

## Install

Ubuntu/Debian (prebuilt package, dependencies resolved automatically):

```bash
sudo apt install ./ibus-wbpinyin_0.1_all.deb
wbpinyin-setup            # one-time desktop setup: input source + hotkey
```

Or from source:

```bash
./setup/install.sh        # input method; one sudo step (ibus component XML)
./setup/setup-voice.sh    # optional, one command: FunASR venv + model + config + service
```

Then Super+Space to switch to 五笔拼音; hold Ctrl+Alt+V (or a mapped mouse
button) to speak. The ASR models are not shipped in the packages — the voice
setup script downloads them automatically (ModelScope, fast in mainland
China).

## Voice engines

All engines run as local HTTP sidecars; the daemon itself has zero
dependencies. Switch in `~/.config/wbpinyin/voice.json` (`asr_engine`), then
restart the service.

| `asr_engine`   | Model chain                                    | Notes                                  |
| -------------- | ---------------------------------------------- | -------------------------------------- |
| `paraformer`   | SeACo-Paraformer + ct-punc + fsmn-vad          | daily pick; fast, native punctuation   |
| `whisper`      | whisper.cpp large-v3-turbo + silero VAD        | best mixed CN-EN                       |
| `sensevoice`   | SenseVoiceSmall + ct-punc + fsmn-vad           | multilingual compromise                |

## Privacy

The microphone is opened only while the voice key is held — no persistent
capture, no top-bar mic indicator when idle. Audio lives in local memory
only: never saved to disk, never uploaded. All inference is local.

## License

GPL-3.0.