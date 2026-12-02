# songcut

把整场直播录播里唱的歌切出来，识别歌名，再配上带时间轴的歌词字幕。整个工具打包成 Podman / Docker 镜像，CPU 和 AMD ROCm 各有一个版本。

Cut every song out of a full livestream recording, identify it, and attach timed lyrics. Packaged as a Podman / Docker image, with a CPU version and an AMD ROCm version.

```sh
make cpu            # 或 make rocm（AMD 显卡）/ or `make rocm` for AMD GPUs
make install        # 把 bin/songcut 装到 ~/.local/bin / installs the wrapper
cd ~/录播
songcut run 2026-12-01.flv -o out --lyrics
```

## 工作原理 How it works

这套方案把三个问题拆开处理：**哪里在唱、唱的是什么、歌词什么时候显示**。

### 1. 找歌曲边界：INA

FFmpeg 先把音频转成 16 kHz 单声道，再交给 [inaSpeechSegmenter](https://github.com/ina-foss/inaSpeechSegmenter)（INA）。它默认每 5 分钟分析一块（`--chunk 300`），每块前后多读 10 秒（`--context 10`）当上下文，但只保留中间这一块的结果，最后拼回整场录播的时间轴。

处理 INA 标出的 `music` 区间分三步：

1. 间隔不超过 4 秒的合并（`--merge-gap 4`）。
2. 不足 60 秒的丢掉（`--min-duration 60`）。
3. 每段前后各留 1.5 秒和 2 秒（`--pad-before 1.5 --pad-after 2`）。

例如 `10:00–11:20` 和 `11:23–12:40` 会合成一段，最终切出 `09:58.5–12:42`。所以两首歌紧接着唱时，可能会切成一个文件。

INA 的结果缓存在 `out/.songcut/labels.json`。换合并或留白参数重跑时不会再推理，加 `--dry-run` 可以只看候选片段。ROCm 镜像会用 AMD 显卡跑这一步的模型推理。

### 2. 识别歌曲：Shazam

每个片段最多取两段 12 秒的音频，分别在片段 30% 和 65% 的位置。[ShazamIO](https://github.com/shazamio/ShazamIO) 生成指纹并取回歌名和歌手。翻唱用原曲伴奏时，结果可能指向伴奏对应的原曲。

### 3. 匹配歌词：LyricBridge → LRCLIB

先拿歌名和歌手去网易云搜单曲，再比对候选结果：

- 比对前先归一化：统一全半角、大小写，去掉标点和空格，繁体转简体，去掉 `(Live)` 这类括注。
- 歌名和歌手必须同时匹配。
- 有多个版本时，优先试时长最接近切片的那个。

歌词用 [LyricBridge](https://github.com/wang1zhen/lyricbridge) 按曲目 ID 下载（`lyricbridge get ID --stdout`）。网易云没有可用的带时间轴歌词时，再查 [LRCLIB](https://lrclib.net)，最后试 QQ 音乐（也通过 LyricBridge）。顺序可以用 `--sources` 改。

> LyricBridge 的网易云搜索需要登录 Cookie。没设置 `LYRICBRIDGE_COOKIE_NETEASE` 时，songcut 改用网易云的公开搜索接口。它搜不到部分版权受限的曲库（比如周杰伦），这时歌词通常会由 LRCLIB 或 QQ 音乐补上。

### 4. LRC → SRT

LRC 只写了每句什么时候开始。songcut 让每句在下一句开始时消失，最后一句停留 5 秒。

```text
[00:12.50]第一句   →   00:00:12,500 --> 00:00:17,000  第一句
[00:17.00]第二句   →   00:00:17,000 --> 00:00:22,000  第二句
```

`--lyrics-offset 2` 会把所有起止时间推迟 2 秒，负数则提前。

**注意有两条时间轴。** 切片可以从整场录播的 `09:58.5` 开始，但歌词的 `00:12.50` 是从切片开头算的。能不能正好碰上现场唱到第一句，要看现场版和曲库录音有多接近：

- 前奏多了两秒，整首平移就能修好。
- 第二遍副歌多唱了一轮，后面的歌词就要手动调整。

所以 `tracks.csv` 把自动生成的字幕都标成 `draft`。

## 用法 Usage

```sh
# 只看会切出哪些片段（INA 结果会缓存）
songcut run live.flv -o out --dry-run

# 切片 + 歌词（.lrc / .srt）
songcut run live.flv -o out --lyrics

# 再把字幕烧进视频（另存为 *_burned.mp4）
songcut run live.flv -o out --burn-lyrics --lyrics-offset 1.5

# 快速流复制，不重新编码（切点会落在关键帧上）
songcut run live.flv -o out --copy
```

产物 Output:

```
out/
├── 01_晴天-周杰伦.mp4
├── 01_晴天-周杰伦.lrc        # 原始歌词
├── 01_晴天-周杰伦.srt        # 可以手动校对
├── 01_晴天-周杰伦_burned.mp4 # --burn-lyrics
├── tracks.csv
└── .songcut/labels.json      # INA 缓存
```

`tracks.csv` 的列：`index,file,start,end,duration,title,artist,lyrics_source,track_id,offset,status`。`status` 有三个值：

- `draft`：自动生成的歌词。
- `manual`：用 `songcut lyrics` 改过的。
- `none`：没有歌词。

### 修正单个切片 Fixing one clip

```sh
# 识别错了 / 没识别出来：指定歌名歌手重新搜
songcut lyrics out/03_unknown.mp4 --title 晴天 --artist 周杰伦

# 直接指定网易云 ID（或 --qq-id）
songcut lyrics out/03_xxx.mp4 --netease-id 186016

# 用 LyricBridge 图形界面导出的 .lrc
songcut lyrics out/03_xxx.mp4 --lrc 晴天.lrc

# 只调整偏移（复用已下载的 .lrc），然后烧录
songcut lyrics out/03_xxx.mp4 --lyrics-offset 2.3 --burn

# 手动改完 .srt 之后重新烧录
songcut burn out/03_xxx.mp4
```

这些命令会更新 `tracks.csv` 里对应的一行，并把它标成 `manual`。

## 镜像 Images

| tag | base | 用途 |
|---|---|---|
| `songcut:cpu` | `python:3.12-slim` + `tensorflow-cpu` | 哪里都能跑 |
| `songcut:rocm` | `rocm/tensorflow` (ROCm 7, TF 2.20) | AMD 显卡（ROCm） |

两个镜像里都有用 `--no-default-features`（只编译命令行）从源码构建的 `lyricbridge`、带 `fonts-noto-cjk` 的 ffmpeg（用来烧录中文字幕），以及已经下载好的 INA 模型。

`bin/songcut` 是对 `podman run` 的封装：

- 把当前目录挂载到 `/work`。容器只看得到当前目录，所以录播、`.lrc` 和 `.srt` 的路径都要在当前目录内，不能用 `../`。
- 有 `/dev/kfd` 且本地存在 `songcut:rocm` 时，自动用 ROCm 镜像并传入 `/dev/kfd`、`/dev/dri`。
- 透传 `LYRICBRIDGE_COOKIE_NETEASE`、`LYRICBRIDGE_COOKIE_QQ` 和 `HSA_OVERRIDE_GFX_VERSION`。
- 用一个命名卷保存 LyricBridge 的数据。

环境变量：

- `SONGCUT_IMAGE`：指定镜像。
- `SONGCUT_ENGINE=docker`：改用 Docker。

ROCm 镜像里的 TensorFlow 自带这些显卡的内核：gfx1030、gfx1100–1102（RX 7000 系列）、gfx1150/1151、gfx1200/1201（RX 9000 系列）和 Instinct 系列。这些显卡不需要设置 `HSA_OVERRIDE_GFX_VERSION`，核显等不支持的设备会被 TensorFlow 自动忽略。

其他显卡才需要手动设置，比如 `HSA_OVERRIDE_GFX_VERSION=10.3.0 songcut ...`。注意：机器上有核显时，强制覆盖会连核显一起套用，可能导致 ROCm 初始化失败（`HSA_STATUS_ERROR_OUT_OF_RESOURCES`）。

songcut 启动时会打印 TensorFlow 用到的 GPU，显示 `none (CPU)` 就说明退回了 CPU。

不用封装脚本，手动运行：

```sh
podman run --rm -it -v "$PWD":/work:Z localhost/songcut:cpu run live.flv -o out --lyrics
podman run --rm -it -v "$PWD":/work:Z --device /dev/kfd --device /dev/dri \
  --group-add keep-groups --security-opt seccomp=unconfined \
  localhost/songcut:rocm run live.flv -o out --lyrics
```

## 开发 Development

```sh
uv venv && uv pip install -e '.[test]'
make test lint
```

单元测试只覆盖纯逻辑：片段合并、LRC→SRT、文本归一化和匹配，不需要 TensorFlow。

## 许可 License

Apache-2.0。依赖项各有自己的许可证：inaSpeechSegmenter (MIT)、ShazamIO (MIT)、LyricBridge (Apache-2.0)、FFmpeg (LGPL/GPL)。
