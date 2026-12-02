"""songcut command line."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__, media, segment, subtitles, tracks
from .tracks import Track


def log(msg: str = "") -> None:
    print(msg, flush=True)


# --- helpers -----------------------------------------------------------------------------------

def _labels_cached(src: Path, out: Path, params: segment.SegmentParams, total: float, keep_wav: bool):
    """Run INA once per recording; later runs (other merge / pad settings) reuse labels.json."""
    work = out / ".songcut"
    work.mkdir(parents=True, exist_ok=True)
    cache = work / "labels.json"
    st = src.stat()
    key = {"source": src.name, "size": st.st_size, "mtime": int(st.st_mtime),
           "chunk": params.chunk, "context": params.context}
    if cache.exists():
        data = json.loads(cache.read_text())
        if data.get("key") == key:
            log(f"Reusing INA labels from {cache}")
            return [tuple(x) for x in data["labels"]]
    wav = work / "analysis.wav"
    log("Extracting 16 kHz mono audio for analysis ...")
    media.extract_wav(src, wav)
    log(f"Running INA on {media.fmt_time(total)} in {params.chunk:g}s chunks (+{params.context:g}s context)")
    labels = segment.run_ina(wav, total, params, log=log)
    cache.write_text(json.dumps({"key": key, "labels": labels}))
    if not keep_wav:
        wav.unlink(missing_ok=True)
    return labels


def _write_lyrics(clip: Path, lrc: str, duration: float, offset: float) -> Path:
    clip.with_suffix(".lrc").write_text(lrc if lrc.endswith("\n") else lrc + "\n", encoding="utf-8")
    srt = clip.with_suffix(".srt")
    srt.write_text(subtitles.lrc_to_srt(lrc, duration, offset), encoding="utf-8")
    return srt


def _burned_path(clip: Path) -> Path:
    return clip.with_name(f"{clip.stem}_burned.mp4")


def _existing(path: str | Path) -> Path:
    p = Path(path)
    if not p.is_file():
        hint = ""
        if Path("/.dockerenv").exists() or Path("/run/.containerenv").exists():
            hint = " (inside the container only the current directory, mounted at /work, is visible)"
        sys.exit(f"not found: {p}{hint}")
    return p


def _sources(text: str) -> list[str]:
    return [s.strip().lower() for s in text.split(",") if s.strip()]


# --- run ---------------------------------------------------------------------------------------

def cmd_run(a: argparse.Namespace) -> int:
    from .identify import identify, localized_names
    from .lyrics import find_lyrics

    src = _existing(a.input)
    out = Path(a.output) if a.output else src.with_name(src.stem + "_songs")
    out.mkdir(parents=True, exist_ok=True)
    total, has_video = media.probe(src)
    params = segment.SegmentParams(a.chunk, a.context, a.merge_gap, a.min_duration, a.pad_before,
                                   a.pad_after, a.batch_size)

    labels = _labels_cached(src, out, params, total, a.keep_temp)
    cands = segment.candidates(labels, params, total)
    log(f"\n{len(cands)} candidate song(s):")
    for i, (s, e) in enumerate(cands, 1):
        log(f"  {i:02d}  {media.fmt_time(s)} - {media.fmt_time(e)}  ({e - s:.0f}s)")
    if a.dry_run or not cands:
        return 0

    want_lyrics = a.lyrics or a.burn_lyrics
    if a.burn_lyrics and not has_video:
        log("Input has no video stream: --burn-lyrics is ignored")
    ext = ".mp4" if has_video else ".m4a"
    rows: list[Track] = []
    for i, (s, e) in enumerate(cands, 1):
        dur = e - s
        log(f"\n[{i:02d}/{len(cands):02d}] {media.fmt_time(s)} - {media.fmt_time(e)}")
        match = None if a.no_identify else identify(src, s, dur, language=a.shazam_lang,
                                                    country=a.shazam_country, log=log)
        label = f"{match.title}-{match.artist}" if match else "unknown"
        clip = out / f"{i:02d}_{media.safe_name(label)}{ext}"
        log(f"    cutting -> {clip.name}")
        media.cut(src, clip, s, dur, copy=a.copy, has_video=has_video, crf=a.crf)
        row = Track(i, clip.name, round(s, 3), round(e, 3), round(dur, 3),
                    match.title if match else "", match.artist if match else "")
        if want_lyrics and match:
            found = find_lyrics(match.title, match.artist, dur, _sources(a.sources), log=log)
            if not found:
                for title, artist in localized_names(match):
                    log(f"    retrying as {title} - {artist}")
                    found = find_lyrics(title, artist, dur, _sources(a.sources), log=log)
                    if found:
                        row.title, row.artist = title, artist
                        break
            if found:
                srt = _write_lyrics(clip, found.lrc, dur, a.lyrics_offset)
                row.lyrics_source, row.track_id = found.source, found.track_id
                row.offset, row.status = a.lyrics_offset, "draft"
                if a.burn_lyrics and has_video:
                    log(f"    burning lyrics -> {_burned_path(clip).name}")
                    media.burn(clip, srt, _burned_path(clip), crf=a.crf)
            else:
                log("    no timed lyrics found")
        rows.append(row)
        tracks.write(out / tracks.FILENAME, rows)
    log(f"\nDone: {len(rows)} clip(s) in {out}/, see {out / tracks.FILENAME}")
    return 0


# --- lyrics / burn -----------------------------------------------------------------------------

def _row_for(clip: Path) -> tuple[list[Track], Track | None]:
    rows = tracks.read(clip.parent / tracks.FILENAME)
    return rows, next((r for r in rows if r.file == clip.name), None)


def cmd_lyrics(a: argparse.Namespace) -> int:
    from .lyrics import find_lyrics, lyricbridge_lrc

    clip = _existing(a.clip)
    duration, has_video = media.probe(clip)
    rows, row = _row_for(clip)
    title = a.title or (row.title if row else "")
    artist = a.artist or (row.artist if row else "")
    offset = a.lyrics_offset if a.lyrics_offset is not None else (row.offset if row else 0.0)
    existing = clip.with_suffix(".lrc")

    if a.lrc:
        lrc, source, track_id = _existing(a.lrc).read_text(encoding="utf-8-sig"), "manual", ""
    elif a.netease_id or a.qq_id:
        source, track_id = ("netease", a.netease_id) if a.netease_id else ("qq", a.qq_id)
        lrc = lyricbridge_lrc(source, track_id)
    elif existing.exists() and not (a.title or a.artist or a.search):
        lrc = existing.read_text(encoding="utf-8-sig")
        source, track_id = (row.lyrics_source, row.track_id) if row else ("manual", "")
        log(f"Reusing {existing.name}")
    else:
        if not title:
            sys.exit("no title known for this clip: pass --title/--artist, --netease-id or --lrc")
        found = find_lyrics(title, artist, duration, _sources(a.sources), log=log)
        if not found:
            sys.exit("no timed lyrics found")
        lrc, source, track_id = found.lrc, found.source, found.track_id

    if subtitles.timed_line_count(lrc) == 0:
        sys.exit("these lyrics have no timestamps")
    srt = _write_lyrics(clip, lrc, duration, offset)
    log(f"Wrote {clip.with_suffix('.lrc').name} and {srt.name} (offset {offset:+g}s)")
    if row:
        row.title, row.artist = title, artist
        row.lyrics_source, row.track_id, row.offset, row.status = source, track_id, offset, "manual"
        tracks.write(clip.parent / tracks.FILENAME, rows)
    if a.burn:
        if not has_video:
            sys.exit("clip has no video stream to burn into")
        media.burn(clip, srt, _burned_path(clip))
        log(f"Wrote {_burned_path(clip).name}")
    return 0


def cmd_burn(a: argparse.Namespace) -> int:
    clip = _existing(a.clip)
    srt = _existing(a.srt if a.srt else clip.with_suffix(".srt"))
    dst = Path(a.output) if a.output else _burned_path(clip)
    media.burn(clip, srt, dst, crf=a.crf)
    log(f"Wrote {dst}")
    return 0


# --- argument parsing --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="songcut",
        description="Cut songs out of a livestream recording, identify them (Shazam) and attach timed "
                    "lyrics (NetEase via lyricbridge, LRCLIB).",
    )
    p.add_argument("--version", action="version", version=f"songcut {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    r = sub.add_parser("run", help="find songs in a recording and cut them",
                       formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    r.add_argument("input", help="recording (any format ffmpeg reads)")
    r.add_argument("-o", "--output", help="output folder (default: <input>_songs)")
    r.add_argument("--lyrics", action="store_true", help="look up lyrics, write .lrc and .srt next to each clip")
    r.add_argument("--burn-lyrics", action="store_true", help="also render the .srt into <clip>_burned.mp4")
    r.add_argument("--lyrics-offset", type=float, default=0.0, metavar="S",
                   help="delay every lyric line by S seconds (negative = earlier)")
    r.add_argument("--sources", default="netease,lrclib,qq", help="lyric sources, in order")
    g = r.add_argument_group("segmentation")
    g.add_argument("--chunk", type=float, default=300.0, help="INA analysis chunk (s)")
    g.add_argument("--context", type=float, default=10.0, help="extra audio around each chunk (s)")
    g.add_argument("--merge-gap", type=float, default=4.0, help="join music runs closer than this (s)")
    g.add_argument("--min-duration", type=float, default=60.0, help="drop runs shorter than this (s)")
    g.add_argument("--pad-before", type=float, default=1.5, help="keep this much before a song (s)")
    g.add_argument("--pad-after", type=float, default=2.0, help="keep this much after a song (s)")
    g.add_argument("--batch-size", type=int, default=256, help="INA inference batch size")
    g.add_argument("--dry-run", action="store_true", help="only print the candidate segments")
    g.add_argument("--keep-temp", action="store_true", help="keep the 16 kHz analysis WAV")
    o = r.add_argument_group("output")
    o.add_argument("--copy", action="store_true", help="stream copy (fast, cuts on keyframes only)")
    o.add_argument("--crf", type=int, default=18, help="x264 quality when re-encoding")
    o.add_argument("--no-identify", action="store_true", help="skip Shazam")
    o.add_argument("--shazam-lang", default="zh-CN", help="language of Shazam titles")
    o.add_argument("--shazam-country", default="CN", help="Shazam endpoint country")
    r.set_defaults(func=cmd_run)

    ly = sub.add_parser("lyrics", help="(re)do the lyrics of one clip; marks it manual in tracks.csv")
    ly.add_argument("clip")
    src = ly.add_mutually_exclusive_group()
    src.add_argument("--netease-id", help="use this NetEase song id")
    src.add_argument("--qq-id", help="use this QQ Music song id")
    src.add_argument("--lrc", help="use this .lrc file (for example one saved from LyricBridge)")
    src.add_argument("--search", action="store_true", help="search again even if a .lrc exists")
    ly.add_argument("--title", help="song title (overrides the Shazam result)")
    ly.add_argument("--artist", help="artist (overrides the Shazam result)")
    ly.add_argument("--lyrics-offset", type=float, metavar="S",
                    help="delay every lyric line by S seconds (default: the value in tracks.csv)")
    ly.add_argument("--sources", default="netease,lrclib,qq", help="lyric sources, in order")
    ly.add_argument("--burn", action="store_true", help="also render <clip>_burned.mp4")
    ly.set_defaults(func=cmd_lyrics)

    b = sub.add_parser("burn", help="render a (hand-edited) .srt into the clip")
    b.add_argument("clip")
    b.add_argument("--srt", help="subtitle file (default: <clip>.srt)")
    b.add_argument("-o", "--output", help="default: <clip>_burned.mp4")
    b.add_argument("--crf", type=int, default=18)
    b.set_defaults(func=cmd_burn)
    return p


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    return a.func(a)


if __name__ == "__main__":
    raise SystemExit(main())
