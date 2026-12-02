"""FFmpeg / ffprobe helpers."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

FFMPEG = ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y"]


def _run(cmd: list[str], **kw) -> None:
    subprocess.run(cmd, check=True, **kw)


def probe(path: Path) -> tuple[float, bool]:
    """Return (duration in seconds, has a real video stream)."""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    info = json.loads(out)
    duration = float(info.get("format", {}).get("duration") or 0)
    has_video = any(
        s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")
        for s in info.get("streams", [])
    )
    return duration, has_video


def extract_wav(src: Path, dst: Path, start: float | None = None, duration: float | None = None,
                rate: int = 16000) -> None:
    """Decode audio to mono PCM WAV (16 kHz by default)."""
    cmd = list(FFMPEG)
    if start is not None:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", str(src)]
    if duration is not None:
        cmd += ["-t", f"{duration:.3f}"]
    cmd += ["-vn", "-ac", "1", "-ar", str(rate), "-c:a", "pcm_s16le", str(dst)]
    _run(cmd)


def cut(src: Path, dst: Path, start: float, duration: float, *, copy: bool = False,
        has_video: bool = True, crf: int = 18, preset: str = "veryfast") -> None:
    """Cut [start, start+duration). Re-encodes for frame-accurate edges unless copy=True."""
    cmd = FFMPEG + ["-ss", f"{start:.3f}", "-i", str(src), "-t", f"{duration:.3f}", "-map", "0:a:0?"]
    if has_video:
        cmd += ["-map", "0:v:0?"]
    if copy:
        cmd += ["-c", "copy", "-avoid_negative_ts", "make_zero"]
    else:
        if has_video:
            cmd += ["-c:v", "libx264", "-crf", str(crf), "-preset", preset, "-pix_fmt", "yuv420p"]
        cmd += ["-c:a", "aac", "-b:a", "192k"]
    cmd += ["-movflags", "+faststart", str(dst)]
    _run(cmd)


def burn(src: Path, ass: Path, dst: Path, *, fonts_dir: str | Path | None = None, crf: int = 18,
         preset: str = "veryfast") -> None:
    """Render an ASS subtitle file into the video. Files are copied to a temp dir so that names with
    quotes, colons or brackets never have to be escaped inside the filter graph."""
    with tempfile.TemporaryDirectory(prefix="songcut-") as tmp:
        shutil.copyfile(ass, Path(tmp) / "sub.ass")
        flt = "ass=sub.ass"
        if fonts_dir:
            shutil.copytree(fonts_dir, Path(tmp) / "fonts")
            flt += ":fontsdir=fonts"
        cmd = FFMPEG + [
            "-i", str(src.resolve()), "-vf", flt,
            "-c:v", "libx264", "-crf", str(crf), "-preset", preset, "-pix_fmt", "yuv420p",
            "-c:a", "copy", "-movflags", "+faststart", str(dst.resolve()),
        ]
        _run(cmd, cwd=tmp)


def video_size(path: Path) -> tuple[int, int]:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height", "-of", "csv=p=0", str(path)],
                         check=True, capture_output=True, text=True).stdout.strip()
    w, h = out.split(",")[:2]
    return int(w), int(h)


_BAD = re.compile(r'[\x00-\x1f/\\:*?"<>|]+')


def safe_name(text: str, limit: int = 80) -> str:
    name = _BAD.sub("_", text).strip(" ._")
    return name[:limit].rstrip(" ._") or "unknown"


def fmt_time(seconds: float) -> str:
    """12345.6 -> '3:25:45.6' / '25:45.6'."""
    seconds = max(0.0, seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:04.1f}" if h >= 1 else f"{int(m):02d}:{s:04.1f}"
