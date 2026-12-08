# songcut

把整场直播录播里唱的歌切出来，识别歌名，配上**自动打轴**的歌词字幕，还可以按指定样式把字幕烧进视频。整个工具就是一个容器镜像，分 CPU 版和 AMD ROCm 版。

Cut every song out of a full livestream recording, identify it, time its lyrics against the actual singing, and optionally burn styled subtitles into the clip. Shipped as a container image (CPU or AMD ROCm).

## 快速开始 Quick start

```sh
podman pull ghcr.io/wang1zhen/songcut:cpu     # 或 :rocm（AMD 显卡）

cd ~/录播
podman run --rm -it --init -v "$PWD":/work --security-opt label=disable \
  ghcr.io/wang1zhen/songcut:cpu run 2026-12-01.flv --lyrics
```

ROCm 版需要把显卡设备传进容器：

```sh
podman run --rm -it --init -v "$PWD":/work --security-opt label=disable \
  --device /dev/kfd --device /dev/dri --group-add keep-groups \
  ghcr.io/wang1zhen/songcut:rocm run 2026-12-01.flv --lyrics
```

用 Docker 时把 `podman` 换成 `docker`，`--group-add keep-groups` 换成 `--group-add video --group-add render`。

注意几点：

- 容器只看得到当前目录（挂载在 `/work`）。录播、`.lrc`、`.srt` 和字体目录都要放在当前目录下，路径里不能有 `../`。
- 网易云和 QQ 音乐免 Cookie 即可搜索，可选用 `-e LYRICBRIDGE_COOKIE_NETEASE` / `-e LYRICBRIDGE_COOKIE_QQ` 传入 Cookie，见下文「Cookie（可选）」一节。
- 镜像里已经内置 INA、Demucs、Whisper 三个模型，运行时不会下载，也不会往宿主机写缓存。

想省掉长长的 `podman run`，可以在 shell 里加一个 alias：

```sh
alias songcut='podman run --rm -it --init -v "$PWD":/work --security-opt label=disable ghcr.io/wang1zhen/songcut:cpu'
```

### 自己构建 Building

```sh
make cpu     # -> localhost/songcut:cpu
make rocm    # -> localhost/songcut:rocm（约 20 GB）
```

## 工作原理 How it works

整个流程拆成四个问题：**哪里在唱、唱的是什么、歌词是什么、每句歌词什么时候唱**。

### 1. 找歌曲边界：INA

FFmpeg 先把音频转成 16 kHz 单声道，交给 [inaSpeechSegmenter](https://github.com/ina-foss/inaSpeechSegmenter)（INA）。默认每 5 分钟分析一块（`--chunk 300`），前后各多读 10 秒当上下文（`--context 10`），只保留中间部分的结果，再拼回整场的时间轴。

INA 标出的 `music` 区间按下面的规则处理：

1. **间隔不超过 4 秒的音乐段先拼成一段。**
2. **低音量 BGM 预过滤**：计算整场录播 16 kHz 音频的整体 RMS 响度，响度低于整体 0.60 倍的音乐段直接丢掉（`--min-loudness-ratio 0.60`，设为 `0` 关闭）。这样可以提前滤掉主播聊天时放的低音量背景音乐（即便带人声），同时保留较轻柔的正常演唱。
3. **间隔不超过 15 秒的段落归为同一首歌**（`--merge-gap 15`），所以歌中间的间奏和短暂停顿不会把歌切断。同一组里如果有好几段，会分别交给 Shazam 识别；相邻两段识别成不同的歌，就从中间的空隙切开；没识别出来的段并入前一首。

   这个值不宜设得太大。主播用自己的声音唱时，Shazam 经常认不出来。如果歌与歌之间只聊了几十秒、间隔又小于 `--merge-gap`，这些认不出的歌就会和前一首粘在一起。实测一场 2 小时的直播设成 60 秒时，出现了 25 分钟的「一首歌」。
4. 不足 60 秒的片段丢掉（`--min-duration 60`）。
5. **背景音乐丢掉**：Shazam 认出了原录音，但所有歌词平台（默认网易云、LRCLIB、QQ 音乐、酷狗、咪咕、酷我）都找不到带时间轴的歌词，这种片段通常是主播聊天时放的纯音乐 BGM，不输出。没识别出来的片段一律保留。如果唱的是一首查不到歌词的冷门歌，也会被这条规则去掉，这时加 `--keep-bgm` 保留它们。
6. 每个片段前后各留 1.5 秒和 2 秒（`--pad-before 1.5 --pad-after 2`）。

INA 的结果缓存在 `<输出目录>/.songcut/labels.json`，改了合并参数重跑时不用再推理。加 `--dry-run` 只列出音乐区段，不识别也不切片。

### 2. 识别歌曲：Shazam

每段最多取两个 12 秒的样本，分别在 30% 和 65% 的位置，由 [ShazamIO](https://github.com/shazamio/ShazamIO) 在本地生成指纹。

每个样本会依次用 **zh-CN、ja-JP、en-US** 三个语言地区发给 Shazam 识别，三份回答全部保留（`--shazam-locales` 可以修改这个列表）。同一首歌在不同语言下的名字常常不一样，比如 `Darken / ZUTOMAYO` 在 ja-JP 下是「暗く黒く / ずっと真夜中でいいのに。」。某个语言没识别出来时，就用其他语言识别到的曲目 key 补查这个语言的名字。

- 不同语言偶尔会认成不同的曲目（比如 zh-CN 认成正确的歌，ja-JP 和 en-US 却认成一首不相干的歌）。这时每个曲目都保留，并分别补齐各语言的名字，再拿所有名字去查歌词。**最终以查到歌词的那个曲目为准**，切片也按它命名。判断同组相邻段是不是同一首歌时，只要两段的候选曲目有交集，就视为同一首。
- 地区不提供的曲目，Shazam 会返回「Unavailable」且没有歌手，这种回答直接丢弃。
- 识别出的名字写在 `tracks.csv` 的 `shazam` 列；每个语言的完整回答（曲目 key、ISRC、流派、链接）写在 `<输出目录>/.songcut/shazam.json`。
- 每个样本要发 3 次请求。为了避免被 Shazam 限流，请求之间至少间隔 6 秒，所以识别阶段比只用一种语言慢三倍左右。
- 主播跟着伴奏唱时，识别结果可能是原曲，也可能是伴奏版（Instrumental）。

### 3. 找歌词：网易云、LRCLIB、QQ 音乐、酷狗、咪咕、酷我

Shazam 给出的**每一个名字**都会拿到**每一个平台**上查。比对候选结果时：

- 先统一全半角、大小写和繁简，去掉标点和 `(Live)`、`(Instrumental)` 这类括注；
- 歌名和歌手都要对上。

找到的所有带时间轴的歌词都作为候选，再按语言挑选：

1. **判断歌曲的语言**：逐行看每份候选歌词，含假名的行算日语，含韩文的算韩语，含汉字的算中文，其余算英语（开头的「作词 :」之类署名行不计入）。多数候选是哪种语言，就认定这首歌是哪种语言。日文歌的罗马音版本、外语歌的中文翻译版只是少数，会被排除。
2. **只保留这种语言的歌词**：中文歌用中文歌词，日文歌用日文歌词，英文歌用英文歌词。
3. **在同语言的候选里挑一份**：歌名完全一致的优先（排除钢琴版、Live 版之类改编），其次按 `--sources` 的平台顺序（默认 `netease,lrclib,qq,kugou,migu,kuwo`，即网易云 → LRCLIB → QQ 音乐 → 酷狗 → 咪咕 → 酷我），最后挑时长和切片最接近的。

切片的文件名和 `tracks.csv` 里的歌名，也用这首歌所属语言下 Shazam 给的名字。

歌词通过 [LyricBridge](https://github.com/wang1zhen/lyricbridge)（v0.2.1）从网易云、QQ 音乐、酷狗、咪咕、酷我下载；[LRCLIB](https://lrclib.net) 直接通过接口获取。

> LyricBridge v0.2+ 起，网易云和 QQ 音乐的搜索均已支持免 Cookie 使用；酷狗、咪咕、酷我和 LRCLIB 本身也不需要 Cookie。有些歌（比如周杰伦的）因版权原因在网易云搜不到时，通常可以从 LRCLIB、QQ 音乐、酷狗、咪咕或酷我找到；也可以用 `songcut lyrics --track SOURCE:ID` 或 `--url URL` 直接指定曲目。

#### Cookie（可选）

不配 Cookie 也能正常搜索和下载歌词。如果需要更完整的访问或获取受限结果，可以按需传入 `LYRICBRIDGE_COOKIE_NETEASE` 或 `LYRICBRIDGE_COOKIE_QQ`：

1. 在浏览器里登录 https://music.163.com 。
2. 按 F12 打开开发者工具，进入 Application（Firefox 是「存储」），依次展开 Cookies → `https://music.163.com`，复制 `MUSIC_U` 的值。
3. 存进一个只有自己能读的文件里，**不要**放在会被提交或打包的目录。然后用 `-e` 传给容器：

```sh
LYRICBRIDGE_COOKIE_NETEASE="$(cat ~/.config/songcut/netease.cookie)" \
  podman run --rm -it --init -e LYRICBRIDGE_COOKIE_NETEASE -v "$PWD":/work --security-opt label=disable \
  ghcr.io/wang1zhen/songcut:cpu run live.flv --lyrics
```

写 `MUSIC_U=...` 或者只写值都可以。QQ 音乐同理，通过 `-e LYRICBRIDGE_COOKIE_QQ` 传入即可；酷狗、咪咕、酷我和 LRCLIB 均无需 Cookie。`MUSIC_U` 等于账号的登录凭证，在网页上退出登录就会失效。

### 4. 自动打轴

LRC 的时间是按录音室版本标的，现场演唱的前奏长度、起唱位置、换气和速度都可能不一样，主播还可能唱一半从头再来。所以 songcut 会把歌词对到**这段切片里实际唱出来的声音**上：

1. **分离人声**：用 [Demucs](https://github.com/facebookresearch/demucs)（htdemucs）把人声从伴奏里分出来，再算出每 20 毫秒有没有人在唱。
2. **定位**：用 [Whisper](https://github.com/openai/whisper)（turbo，借助 [stable-ts](https://github.com/jianfch/stable-ts)）先把分离出的人声自由转写一遍。把转写结果和歌词都转成读音（日语转平假名、中文转拼音）后做模糊匹配，每找到一句匹配就得到一个候选偏移，最后投票决定 LRC 整体平移多少。切片从歌曲中间开始也能定位。
3. **逐句强制对齐**：把落在切片范围内的歌词交给 Whisper 做强制对齐，得到每句实际的起止时间。
4. **逐句判定**：每句都有两个候选时间，一个是 LRC 时间加上偏移，一个是强制对齐的结果。判定规则：
   - 两者相差 1 秒以内，或者转写也在对齐的位置听到了这句，就采用对齐结果，记为「确认」。
   - 对齐把句子放进了间奏（那里没有人声），而 LRC 时间那里有人在唱，就保留 LRC 时间，记为 `~`。
   - 两边都没听到演唱的句子，标为 `!`，需要复核。
   - 有人在唱、却没有对应歌词的片段（比如多唱的一遍副歌、即兴发挥），标为 `?`。
5. **整体判断**：确认的句子不到 30% 时，沿用 LRC 时间的句子也一律标成 `!`，因为没有任何证据支持它们。同时满足下面三条，`tracks.csv` 里这首记为 `aligned`，否则记为 `draft`：
   - 转写能认出这份歌词。认不出时，多半是歌认错了，或者歌词找错了。
   - 至少 60% 的句子得到确认。
   - 没有 `!` 和 `?`。

没有哪种自动方法能保证每一句都对。songcut 的做法是把拿不准的地方明确标出来：每个切片旁边都有一份 `.review.txt`，列出每一句的时间和判定依据。只要检查 `draft` 的切片，并且只看标了 `!`、`?` 的行就够了。

打轴的耗时：在 CPU 上，一首 3 分钟的歌大约 2 分钟；用 ROCm 显卡，一首 3–4 分钟的歌只要二三十秒。不需要打轴时，加 `--no-align` 直接用 LRC 原有的时间，这时状态一律是 `draft`。

`--lyrics-offset S` 会在打轴结果之上再整体平移 S 秒。

## 用法 Usage

```sh
songcut run live.flv --dry-run                  # 只看音乐区段
songcut run live.flv --lyrics                   # 切片 + 歌词 + 自动打轴
songcut run live.flv --burn-lyrics              # 再把字幕烧进 *_burned.mp4
songcut run live.flv --lyrics --copy            # 流复制，不重新编码（切点落在关键帧上）
songcut run live.flv --lyrics --merge-gap 30    # 歌里停顿较长时合得更宽
```

（`songcut` 指上面的 alias，或完整的 `podman run ... ghcr.io/wang1zhen/songcut:cpu`。）

输出目录默认是 `<录播名>_songs/`：

```
live_songs/
├── 01_正義-ずっと真夜中でいいのに。.mp4
├── 01_正義-ずっと真夜中でいいのに。.lrc          # 原始歌词
├── 01_正義-ずっと真夜中でいいのに。.srt          # 打好轴的字幕，可以手改
├── 01_正義-ずっと真夜中でいいのに。.review.txt   # 每句的判定依据
├── 01_正義-ずっと真夜中でいいのに。.ass          # 带样式的字幕（烧录时生成）
├── 01_正義-ずっと真夜中でいいのに。_burned.mp4
├── tracks.csv
└── .songcut/
    ├── labels.json                               # INA 缓存
    └── shazam.json                               # 每个片段在各语言下的 Shazam 回答
```

`tracks.csv` 的列：`index, file, start, end, duration, title, artist, lyrics_source, track_id, offset, status, align, language, shazam`

- `status`：`aligned`（自动打轴，检查通过）、`draft`（需要看一下）、`none`（没有歌词）。
- `align`：打轴摘要，比如 `OK 89%` 或 `CHECK 56% 7 flagged 2 unassigned`。
- `language`：歌词（也就是这首歌）的语言，取值为 `ja` / `zh` / `ko` / `en`。
- `shazam`：Shazam 在每个语言下的回答，比如 `zh-CN: Darken / ZUTOMAYO | ja-JP: 暗く黒く / ずっと真夜中でいいのに。 | en-US: Darken / ZUTOMAYO`。各语言认成不同曲目时，各曲目之间用 ` || ` 分隔。

### 字幕样式 Subtitle style

`run --burn-lyrics`、`lyrics --burn` 和 `burn` 都接受下面这组样式参数。尺寸的单位是视频像素。

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--font` | 按歌词语言选 Noto Sans CJK JP / SC / KR | 字体名，`songcut fonts` 可以列出镜像里有哪些 |
| `--fonts-dir DIR` | | 额外的 .ttf / .otf / .ttc 字体目录，必须在当前目录下 |
| `--font-size PX` | `80` | |
| `--bold` `--italic` | 关 | |
| `--letter-spacing PX` | 0 | |
| `--color` | `#FFFFFF` | 颜色写法：`#RRGGBB`、`#RRGGBBAA`（AA 是不透明度，`FF` 为不透明）或颜色名 |
| `--outline PX` | 字号的 7% | 描边宽度 |
| `--outline-color` | `#9FCBE3` | |
| `--shadow PX` | 2 | 阴影偏移，0 表示不要阴影 |
| `--shadow-color` | `#00000080` | |
| `--box` | 关 | 在文字后面画实心底框，代替描边 |
| `--box-color` `--box-padding PX` | `#00000099`，字号的 25% | |
| `--position` | `bottom` | 可选 `top`、`middle`、`bottom-left`、`top-right` 等，或者用数字 1–9（按小键盘方位） |
| `--margin-v PX` `--margin-h PX` | 高度的 6%，宽度的 4% | 和画面边缘的距离 |

```sh
songcut run live.flv --burn-lyrics --font "LXGW WenKai" --fonts-dir fonts \
  --font-size 64 --color "#FFF6D5" --outline 3 --outline-color "#4A2A6A" --shadow 0
songcut burn live_songs/03_xxx.mp4 --box --box-color "#000000B0" --position top
```

烧录时会在切片旁边写一份 `.ass` 样式字幕。也可以不烧录，直接把它交给支持 ASS 的播放器。

### 修正单个切片 Fixing one clip

```sh
songcut lyrics live_songs/03_unknown.mp4 --title 晴天 --artist 周杰伦              # 识别错了或没识别出来
songcut lyrics live_songs/03_xxx.mp4 --netease-id 186016                           # 指定网易云 ID（或 --qq-id）
songcut lyrics live_songs/03_xxx.mp4 --track kugou:HASH                            # 指定任意平台曲目（SOURCE:ID，如 kugou:... / migu:... / kuwo:...）
songcut lyrics live_songs/03_xxx.mp4 --url "https://music.163.com/song?id=186016"  # 直接传歌曲链接（自动识别平台）
songcut lyrics live_songs/03_xxx.mp4 --lrc 晴天.lrc                                # 用自己准备的 .lrc
songcut lyrics live_songs/03_xxx.mp4 --lyrics-offset 0.3 --burn                    # 复用已有 .lrc，重新打轴，平移后烧录
songcut burn   live_songs/03_xxx.mp4                                               # 手改 .srt 之后重新烧录
```

`lyrics` 会重新打轴，并更新 `tracks.csv` 里对应的那一行。传入 `--title` / `--artist` 时，还会自动重命名切片、已有的伴随文件（`.lrc` / `.srt` / `.ass` / `.review.txt` / `_burned.mp4`）以及 `tracks.csv` 中的文件名。

## 镜像 Images

| 镜像 | 基础镜像 | 说明 |
|---|---|---|
| `ghcr.io/wang1zhen/songcut:cpu` | `python:3.12-slim` + TensorFlow CPU + PyTorch CPU | 哪里都能跑 |
| `ghcr.io/wang1zhen/songcut:rocm` | `rocm/tensorflow`（ROCm 7.14, TF 2.20）+ PyTorch 2.11 ROCm | AMD 显卡 |

两个镜像都包含：

- 从源码编译的 `lyricbridge`（只编命令行部分）
- ffmpeg 和 Noto CJK 字体
- 已下载好的 INA、Demucs（htdemucs）、Whisper（turbo）模型

ROCm 版里的 TensorFlow 和 PyTorch 共用同一套 ROCm SDK，内置这些显卡架构的内核：gfx1030（RX 6000）、gfx1100–1102（RX 7000）、gfx1150/1151、gfx1200/1201（RX 9000）。构建时可以用 `--build-arg TORCH_GFX="..."` 改。

对这些显卡**不要**设置 `HSA_OVERRIDE_GFX_VERSION`。机器上有核显时，强制覆盖会连核显一起改，导致 ROCm 初始化失败（`HSA_STATUS_ERROR_OUT_OF_RESOURCES`）。只有其他型号的显卡才需要设置，比如 `-e HSA_OVERRIDE_GFX_VERSION=10.3.0`。

`songcut run` 启动时会打印 TensorFlow 用到的 GPU。如果显示 `none (CPU)`，说明退回了 CPU。

## 开发 Development

```sh
uv venv && uv pip install -e '.[test]'
make test lint
```

单元测试只覆盖纯逻辑：片段合并与拆分、LRC/SRT/ASS 转换、文本归一化、偏移投票和逐句判定，不需要 TensorFlow 和 PyTorch。

## 许可 License

Apache-2.0。依赖各有许可证：inaSpeechSegmenter (MIT)、ShazamIO (MIT)、LyricBridge (Apache-2.0)、Demucs (MIT)、Whisper (MIT)、stable-ts (MIT)、FFmpeg (LGPL/GPL)。
