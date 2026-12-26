# wbpinyin — 五笔拼音混输输入法（ibus）+ 本地语音输入

AI 时代，「拿到答案」不再难，难的是把脑子里的东西表达给机器——打字成了人机协作的瓶颈，而在 Ubuntu 上做应用、做研究的人几乎每天都撞在这一步上。wbpinyin 想把这一步做快、做舒服：五笔用户保住原码表的手感，拼音用户有全词库兜底，不想打字、不便打字时按住键说话——三条路同一个终点：以思考的速度出字。全程本地推理、全程离线、开源。

English: [README_en.md](README_en.md)

国内镜像（Gitee）: https://gitee.com/dusthunter/wbpinyin

面向 Linux（GNOME/Wayland，ibus）的主力输入法：

- **五笔 86 + 拼音混输**：默认五笔取码，不会打的字直接拼拼音，无需切换模式；
  支持 `xi'an` 式隔音符。词库为极点五笔86词库（13.6万条，极爽词库词频）
  + Rime 拼音词库（6万词/1.7万单字）。候选顺序与极点五笔一致
  （编码恰好输全的条目优先，其后用户词频、词库词频）；每个候选后附其五笔编码
  （如 `多 qqu`），便于核对与记码。
- **用户词频与自定义短语**：选中候选上屏即自动累计个人词频；
  `~/.config/wbpinyin/user_phrases.txt` 定义的短语恒置顶候选。
  详见下文「自定义短语与用户词频」。
- **模糊音**：zh/z、n/l、f/h、an/ang 等四组等价可按组开启
  （`~/.config/wbpinyin/engine.json` 配置），模糊候选排在精确拼音候选之后，
  详见下文「模糊音」。
- **中英文 / 标点 / 全角半角** 快捷键切换（Shift、Ctrl+.、Ctrl+Shift+M）；
  顶栏图标实时显示中/英，标点与全角状态在输入法菜单中可视可点。
- **语音输入**：**按住说话、松开即出字**（鼠标中键或 Ctrl+Alt+V），
  PipeWire 按需录音（麦克风仅按住期间打开），本地 GPU 推理、全程离线、
  默认中文识别；识别引擎三选一可切换——paraformer（日常：中文准、标点原生、快）/
  whisper（中英混说最强）/ sensevoice（多语折中）。

## 按键说明（中文模式下）

| 按键 | 功能 |
|---|---|
| a-z | 输入编码（五笔码或拼音，自动混合出候选） |
| `'` | 隔音符，强制拼音模式（如 `xi'an` → 西安） |
| Space | 上屏当前候选；无候选时上屏原始编码 |
| Enter | 上屏原始编码（打的英文直接上屏，不选候选） |
| 1-6 | 选择当前页第 N 个候选（每页 6 个） |
| Shift（单击） | 中/英模式切换（英文模式直接透传按键） |
| Ctrl+. | 中/英标点切换 |
| Ctrl+Shift+M | 全角/半角切换 |
| Ctrl+Alt+V | 按住录音、松开停止（语音输入，任何模式下可用） |
| Backspace / Esc | 删字 / 清空编码 |
| PageUp/PageDown、-、=、[、] | 候选翻页 |
| ↑↓ ←→ | 移动候选光标 |

引擎级开关 Ctrl+Space（ibus 框架默认）由 ibus 处理。

顶栏图标随中英切换实时显示「中/英」；点击顶栏输入法图标，菜单内有
「中文输入 / 中文标点 / 全角输出」三个开关，鼠标点击即切换（与 Shift、
Ctrl+.、Ctrl+Shift+M 快捷键等效）。顿号用 `\` 键上屏（`/` 保留为斜杠，
与主流输入法一致）。

## 语音输入流程

**按住说话**有两种触发方式，可同时使用：

- **鼠标键（推荐，任意输入源下可用）**：按住鼠标侧键说话、松开即出字。
  守护进程直接读 evdev 鼠标事件，不依赖输入法是否激活。需先把用户加入
  `input` 组（一次性，重新登录生效），再用探测工具选定按键：
  ```bash
  wbpinyin-voice probe          # 按各按键，查看其代码
  wbpinyin-voice probe --set    # 按下想设为语音键的鼠标键，自动写入配置
  systemctl --user restart wbpinyin-voice
  ```
  注意：被动读键不拦截按键本身，若选前进/后退键，浏览器导航会同时触发，
  建议选不常用的键（如拇指轮后方的 BTN_TASK）。
- **键盘组合键（默认 Ctrl+Alt+V）**：按住开始、松开停止。由输入法引擎处理
  （它能收到按键释放事件），需本输入法处于激活状态。组合键可在
  `voice.json` 的 `keyboard_combos` 中配置、支持多组（如
  `["ctrl+alt+v", "alt+space"]`），改后 `ibus restart` 生效。也支持
  **纯修饰键组合**（如 `"ctrl+win"`，不带第三键）：按住其中一键再按下
  另一键即开始录音，两种按下顺序都能触发，松开任一键停止。

若当前激活的不是本输入法且用的是键盘组合键，GNOME 全局快捷键退化为
"按一下开始、再按一下停止"的切换模式，并有静默兜底自动停止（鼠标键不受此限）。

1. 转写引擎（常驻、模型预加载）GPU 推理，默认中文识别——引擎由
   `voice.json` 的 `asr_engine` 选择（whisper / paraformer / sensevoice，
   详见「语音模型」一节）；
2. VAD 过滤非语音片段（whisper 走 silero、FunASR 系走 fsmn-vad；避免
   噪声幻觉上屏，纯静音返回空）；
3. 文本经 ibus 引擎直接提交到焦点应用。切换模式下若引擎未激活，
   守护进程会临时切换引擎完成上屏再切回。

按住模式下静音兜底 15 秒（忘松手时自动停，思考停顿不会截断），最长录音 60 秒。
录音**按需启动**：麦克风仅在按住语音键期间打开、松开即关——不录音时绝不采集
（无常驻监听、无顶栏麦克风占用指示），音频仅存本地内存、不保存、不上传。
按键到出声有数十毫秒建流延迟，听提示音后开口即可录全（低电平开头的吞字
已由 VAD 阈值与自动增益补偿）。按住说话期间**边说边上屏**：每 1.5 秒把已录
音频即时转写、以预编辑文本显示在光标处，松开后提交最终结果。识别准确率针对低电平麦克风做了两项优化：
安静录音自动增益、领域提示词（把同音字纠正到常用术语，如 候选/错字/语音输入）。
参数见 `~/.config/wbpinyin/voice.json`（`silence_threshold` 静默判定 RMS 阈值、
`silence_timeout` 切换模式自动停止静默时长、`hold_silence_timeout` 按住模式
兜底时长、`vad`/`vad_model`/`vad_threshold` 语音活动检测、
`voice_preview`/`preview_interval` 边说边上屏、
`gain_target_rms`/`gain_max` 安静录音增益、`asr_prompt` 领域提示词（whisper）、
`language` whisper 识别语言、`asr_engine` 引擎选择、`funasr_python` FunASR
venv 解释器、`funasr_punc`/`funasr_vad` 标点与 VAD 模型、
`sensevoice_model`/`sensevoice_language`/`sensevoice_itn` SenseVoice 参数、
`mouse_enabled`/`mouse_device_match`/`mouse_button` 鼠标触发、
`keyboard_combos` 键盘组合键列表）。

## 安装

```bash
./setup/install.sh        # 输入法本体；需要 sudo（仅安装 ibus 组件 XML 一步）
./setup/setup-voice.sh    # 语音输入（可选，一条命令）：FunASR venv + 模型 + 配置 + 服务
```

Ubuntu/Debian 用户也可以直接装 deb 包（依赖自动解析；从 Releases 下载）：

```bash
sudo apt install ./ibus-wbpinyin_0.1_all.deb
wbpinyin-setup                          # 一次性桌面配置（输入源 + 热键）
```

脚本是幂等的，可重复执行。完成后：

- Super+Space 切换到「五笔拼音」；
- 按住 Ctrl+Alt+V 说话（或 `wbpinyin-voice probe --set` 选鼠标键）。

卸载：`./setup/uninstall.sh`（保留 `~/.config/wbpinyin` 配置）。

## 目录结构

```
engine/
├── ibus-engine-wbpinyin      # ibus 引擎启动器
├── component/wbpinyin.xml.in # ibus 组件定义模板
├── icon.svg
├── wbpinyin/                 # 引擎包
│   ├── main.py               # 组件注册 + 语音注入 D-Bus 接口
│   ├── engine.py             # 按键处理/候选合并/中英全角标点
│   ├── dicts.py              # 五笔/拼音查询（前缀缓存）
│   ├── userdata.py           # 自定义短语 + 用户词频存储
│   └── dictdata/             # 构建生成的词库（pickle）
├── build/build_dicts.py      # 词库构建脚本
└── tests/                    # 单元测试（dicts / engine / userdata）
voice/
├── wbpinyin-voice            # CLI（toggle/status/transcribe/--service）
└── wbpinyin_voice/
    ├── daemon.py             # 状态机 + D-Bus + 文本注入
    ├── recorder.py           # pw-record 录音 + 静默检测
    ├── asr.py                # 多引擎 ASR 客户端（引擎分发 + 增益 + 去幻觉）
    ├── funasr_server.py      # FunASR 转写 sidecar（paraformer/sensevoice 共用）
    └── config.py
setup/
├── fetch-data.sh             # 词库源下载
├── install.sh / uninstall.sh
├── setup-voice.sh           # 语音引擎一键安装（FunASR venv+模型+配置+服务）
└── wbpinyin-voice.service    # systemd 用户服务
data/                         # 词库源文件（gitignore）
third_party/                  # whisper.cpp + 模型 + paraformer-venv（gitignore）
```

## 词库源

- 五笔 86：极点五笔86词库（`data/wubi-jidian86.db`，取自本机
  ibus-table-wubi 包的 phrases 表：tabkeys/phrase/freq，13.6万条含词组，
  极爽词库词频）
- 拼音：[rime-pinyin-simp](https://github.com/rime/rime-pinyin-simp) /
  KyleBing 整理版（`data/pinyin_simp.dict.yaml`，10 万条带词频）

重新构建词库：`python3 engine/build/build_dicts.py`

## 自定义短语与用户词频

两个文件都在 `~/.config/wbpinyin/`，均可选；引擎按文件改动热加载，
无需重启输入法。

### 自定义短语 `user_phrases.txt`

每行一条短语（UTF-8 纯文本），`#` 开头为注释：

```
# 不带编码：五笔码/拼音自动从词库派生
张三丰
# 带编码：空格后显式指定五笔码（a-z，覆盖自动派生）
项目组 ZUZ
```

- 自动派生：五笔码 = 逐字取词库最短码拼接；拼音 = 逐字取读音拼接
  （多音字自动展开）。某字缺五笔码时须显式给码，缺拼音读音时该短语
  只能五笔命中；两者都派不出的行被跳过。
- 命中的短语**恒置顶**候选（高于词库排序），五笔前缀与拼音前缀两路
  匹配；与词库同文自动去重；候选显示沿用「短语 + 编码」格式。
- 短语上屏不计数进词频（本就置顶）。

### 用户词频 `user_freq.json`

- 空格/数字键**选中候选**上屏时该词计数 +1；防抖 3 秒落盘、原子写。
  回车/Tab 原码上屏、标点直接上屏、语音注入均不计数。
- 排序层级（复刻 ibus-table）：**自定义短语 ＞ 编码输全 ＞ 其余五笔 ＞
  拼音**，同层级内用户词频高者靠前——学习不会把非输全编码的词顶到
  输全编码之前，五笔仍压拼音。
- 重置：删除该文件即可（引擎运行中删除也会立即生效，旧计数不会被回填）。
  条目超过 5000 时按计数截断，保留高频词。

## 模糊音

`~/.config/wbpinyin/engine.json` 配置（代码默认关闭；改后 `ibus restart` 生效）：

```json
{
  "fuzzy_pinyin": {
    "enabled": true,
    "groups": ["retroflex", "nasal", "fh", "coda"]
  }
}
```

- 四组等价：`retroflex` 平翘舌（zh/z、ch/c、sh/s）、`nasal` 鼻音（n/l）、
  `fh` 胡富（f/h）、`coda` 前后鼻音（an/ang、en/eng、in/ing）；`groups`
  可只列部分组，缺省为全四组。
- 模糊候选**排在精确拼音候选之后**（精确优先口径不变），五笔路径不受影响；
  变体一律经音节表校验，不会造出非法音节串（如 `fo` 不会被换成不存在的
  `ho`）。
- 例：开启平翘舌后输 `zong` 除「宗/综…」外还能选到「中/珍…」；输
  `zongguo` 可出「中国」。

## 语音模型（三引擎可切换）

`voice.json` 的 `asr_engine` 选择引擎，改后 `systemctl --user restart
wbpinyin-voice` 生效。引擎皆为本地 HTTP sidecar，守护进程零依赖：

| asr_engine | 模型链 | 特点 |
|---|---|---|
| `paraformer`（日常推荐） | SeACo-Paraformer + ct-punc 标点 + fsmn-vad | 中文准、标点原生、快（RTF≈0.03）；中英混说弱 |
| `whisper` | whisper.cpp large-v3-turbo + silero VAD | 中英混说最强；标点靠 `asr_prompt` 引导 |
| `sensevoice` | SenseVoiceSmall + ct-punc + fsmn-vad | 多语折中；ITN 必须关（与 ct-punc 标点冲突） |

FunASR 系（paraformer/sensevoice）共用 `funasr_server.py` sidecar（端口
27184，独立 venv `third_party/paraformer-venv`）。语音一键安装（先跑
install.sh）：

```bash
./setup/setup-voice.sh    # venv + torch（自动识别 CPU/GPU）+ paraformer 模型
                          # + 自动配置 voice.json + 启用服务
```

脚本自动写好 `voice.json`（`asr_engine=paraformer`、`funasr_python`）并启用守护
进程；切换 sensevoice 只需改 `voice.json` 的 `asr_engine`（sidecar 首次使用会
自动下载对应模型）。

### whisper 引擎

whisper.cpp `large-v3-turbo`（GGUF 量化版 ggml-large-v3-turbo.bin，1.6GB），
构建：

```bash
cd third_party/whisper.cpp
cmake -B build -DCMAKE_BUILD_TYPE=Release -DGGML_CUDA=ON \
      -DCMAKE_CUDA_ARCHITECTURES=86 \
      -DCMAKE_C_COMPILER=gcc-13 -DCMAKE_CXX_COMPILER=g++-13 \
      -DCMAKE_CUDA_HOST_COMPILER=/usr/bin/g++-13
cmake --build build -j$(nproc)
```

模型下载（hf-mirror 对部分仓库失效，用旧 org 仓库地址）：

```bash
curl -L -o third_party/models/ggml-large-v3-turbo.bin \
  https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo.bin
```

## 故障排查

- **引擎列表里没有**：`ibus restart`；检查 `/usr/share/ibus/component/wbpinyin.xml`。
- **语音守护进程**：`systemctl --user status wbpinyin-voice`、
  `journalctl --user -u wbpinyin-voice`；`wbpinyin-voice status`。
- **识别链路单测**：`wbpinyin-voice transcribe 某.wav`（16k 单声道 WAV 或裸 s16le）。
- **录音无声音**：确认默认麦克风（`pw-cli ls Node | grep -i source` 等）。
- **识别语言**：whisper 用 `language`（默认 `zh`，勿用 auto——曾把中文听成
  英文）；sensevoice 用 `sensevoice_language`（默认 `zh`）。
- **ASR 引擎**：`voice.json` 的 `asr_engine`；sidecar 端口 whisper 27183 /
  FunASR 27184，加载与错误日志见 `journalctl --user -u wbpinyin-voice`。

## 已知边界（v0.1）

- 全角模式只影响上屏文本，编码串始终半角。

## 许可证

GPL-3.0（见 LICENSE 文件；ibus 组件元数据按 GPL-3.0-or-later 声明）。