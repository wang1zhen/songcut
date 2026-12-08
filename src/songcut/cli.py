"""songcut command line."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

from . import __version__, lyrics, media, segment, style, subtitles, tracks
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
           "chunk": params.chunk, "context": params.context,
           "min_loudness_ratio": params.min_loudness_ratio}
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
    labels = segment.filter_quiet_music(wav, labels, params, log=log)
    cache.write_text(json.dumps({"key": key, "labels": labels}))
    if not keep_wav:
        wav.unlink(missing_ok=True)
    return labels


def _write_lyrics(clip: Path, lrc: str, duration: float, offset: float, *, align: bool,
                  whisper_model: str) -> tuple[Path, str, str]:
    """Write <clip>.lrc and <clip>.srt (auto-timed when align is on, plus <clip>.review.txt).
    Returns (srt path, status, align summary)."""
    clip.with_suffix(".lrc").write_text(lrc if lrc.endswith("\n") else lrc + "\n", encoding="utf-8")
    srt = clip.with_suffix(".srt")
    review = clip.with_suffix(".review.txt")
    if not align:
        srt.write_text(subtitles.lrc_to_srt(lrc, duration, offset), encoding="utf-8")
        review.unlink(missing_ok=True)
        return srt, "draft", ""
    from . import align as aligner

    result = aligner.align_clip(clip, subtitles.parse_lrc(lrc), duration,
                                aligner.AlignParams(whisper_model=whisper_model), log=log)
    cues = [(max(0.0, s + offset), e + offset, text) for s, e, text in aligner.to_cues(result) if e + offset > 0]
    srt.write_text(subtitles.to_srt(cues), encoding="utf-8")
    review.write_text(aligner.review_text(result, media.fmt_time), encoding="utf-8")
    summary = f"{'OK' if result.ok else 'CHECK'} {result.aligned_share:.0%}"
    if result.flagged:
        summary += f" {len(result.flagged)} flagged"
    if result.unassigned:
        summary += f" {len(result.unassigned)} unassigned"
    log(f"    timing: {summary} -> {review.name}")
    return srt, ("aligned" if result.ok else "draft"), summary


def _save_shazam(out: Path, clip_name: str, match) -> None:
    """Every locale's Shazam answer per clip, in <output>/.songcut/shazam.json."""
    path = out / ".songcut" / "shazam.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    data[clip_name] = match.to_json()
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def _load_names(clip: Path) -> list[tuple[str, str]]:
    path = clip.parent / ".songcut" / "shazam.json"
    if not path.exists():
        return []
    from .identify import Match

    entry = json.loads(path.read_text(encoding="utf-8")).get(clip.name)
    return Match.from_json(entry).unique_names() if entry else []


def _burned_path(clip: Path) -> Path:
    return clip.with_name(f"{clip.stem}_burned.mp4")


def _burn(clip: Path, srt: Path, sub_style: style.SubStyle, dst: Path | None = None, crf: int = 18) -> Path:
    """SRT -> styled <clip>.ass (sizes in video pixels) -> burned video."""
    from .align import guess_language

    cues = style.read_srt(srt.read_text(encoding="utf-8-sig"))
    width, height = media.video_size(clip)
    ass = clip.with_suffix(".ass")
    ass.write_text(style.to_ass(cues, sub_style, width, height, guess_language([c[2] for c in cues])),
                   encoding="utf-8")
    dst = dst or _burned_path(clip)
    log(f"    burning lyrics -> {dst.name}")
    media.burn(clip, ass, dst, fonts_dir=sub_style.fonts_dir, crf=crf)
    return dst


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

def _pieces(src: Path, group: list[segment.Interval], a: argparse.Namespace, params: segment.SegmentParams):
    """Identify a group of music runs and split it where Shazam hears a different song.
    Yields (start, end, match or None)."""
    from .identify import identify, parse_locales

    def ident(s: float, e: float):
        return identify(src, s, e - s, locales=parse_locales(a.shazam_locales), log=log)

    if a.no_identify:
        return [(group[0][0], group[-1][1], None)]
    if len(group) == 1:
        return [(group[0][0], group[0][1], ident(*group[0]))]
    log(f"    {len(group)} music runs, identifying each")
    matches = [ident(s, e) if e - s >= params.min_run else None for s, e in group]
    # runs are the same song when any of their Shazam tracks agree (locales may disagree on one run)
    keys = [frozenset(k or f"{m.title}|{m.artist}" for k in m.keys()) if m else None for m in matches]
    pieces = segment.split_by_identity(group, keys)
    if len(pieces) > 1:
        log(f"    split into {len(pieces)} songs")
    return [(s, e, matches[i] if i is not None else None) for s, e, i in pieces]


def cmd_run(a: argparse.Namespace) -> int:
    from .lyrics import find_lyrics, is_backing_track, search_title, strip_backing

    src = _existing(a.input)
    out = Path(a.output) if a.output else src.with_name(src.stem + "_songs")
    out.mkdir(parents=True, exist_ok=True)
    total, has_video = media.probe(src)
    params = segment.SegmentParams(a.chunk, a.context, a.merge_gap, a.min_duration, a.pad_before,
                                   a.pad_after, a.batch_size, min_loudness_ratio=a.min_loudness_ratio)
    sub_style = style.from_args(a)

    labels = _labels_cached(src, out, params, total, a.keep_temp)
    groups = segment.song_groups(labels, params)
    log(f"\n{len(groups)} music section(s) (runs closer than {params.merge_gap:g}s joined; "
        f"split later where Shazam hears different songs):")
    for i, g in enumerate(groups, 1):
        log(f"  {i:02d}  {media.fmt_time(g[0][0])} - {media.fmt_time(g[-1][1])}  "
            f"({g[-1][1] - g[0][0]:.0f}s, {len(g)} run{'s' if len(g) > 1 else ''})")
    if a.dry_run or not groups:
        return 0

    want_lyrics = a.lyrics or a.burn_lyrics
    if a.burn_lyrics and not has_video:
        log("Input has no video stream: --burn-lyrics is ignored")
    ext = ".mp4" if has_video else ".m4a"
    rows: list[Track] = []
    for gi, group in enumerate(groups, 1):
        log(f"\n[section {gi:02d}/{len(groups):02d}] {media.fmt_time(group[0][0])} - {media.fmt_time(group[-1][1])}")
        for s0, e0, match in _pieces(src, group, a, params):
            if e0 - s0 < params.min_duration:
                log(f"    skipping {media.fmt_time(s0)} - {media.fmt_time(e0)} (shorter than {params.min_duration:g}s)")
                continue
            (s, e), = segment.pad_intervals([(s0, e0)], params.pad_before, params.pad_after, total)
            dur = e - s
            title, artist = (match.title, match.artist) if match else ("", "")
            found = None
            if match and (want_lyrics or not a.keep_bgm):
                log(f"    {media.fmt_time(s)} - {media.fmt_time(e)}  Shazam: {match.summary()}")
                # every locale's name on every source; the song's language decides which lyrics to keep
                found = find_lyrics(match.unique_names(), dur, _sources(a.sources), log=log)
                if not found and not a.keep_bgm and not any(is_backing_track(n.title) for n in match.names):
                    # Shazam recognised the recording itself but it has no lyrics anywhere: in a stream
                    # that is background music playing while the streamer talks, not a song being sung
                    log(f"    skipping {media.fmt_time(s)} - {media.fmt_time(e)} (background music: "
                        f"recognised recording without lyrics; --keep-bgm keeps it)")
                    continue
                if found:
                    # the track whose name led to the lyrics, named in the song's language
                    key = match.key_for(*found.query, transform=search_title)
                    name = match.name_for(found.language, key) or match.name_for(found.language)
                    title, artist = (name.title, name.artist) if name else found.query
            title = strip_backing(title)  # it is sung, so don't call it "(Instrumental)"
            i = len(rows) + 1
            label = f"{title}-{artist}" if match else "unknown"
            clip = out / f"{i:02d}_{media.safe_name(label)}{ext}"
            log(f"  [{i:02d}] {media.fmt_time(s)} - {media.fmt_time(e)}  {label}")
            log(f"    cutting -> {clip.name}")
            media.cut(src, clip, s, dur, copy=a.copy, has_video=has_video, crf=a.crf)
            row = Track(i, clip.name, round(s, 3), round(e, 3), round(dur, 3), title, artist,
                        shazam=match.summary() if match else "", language=found.language if found else "")
            if match:
                _save_shazam(out, clip.name, match)
            if want_lyrics and found:
                srt, row.status, row.align = _write_lyrics(clip, found.lrc, dur, a.lyrics_offset,
                                                          align=not a.no_align, whisper_model=a.whisper_model)
                row.lyrics_source, row.track_id, row.offset = found.source, found.track_id, a.lyrics_offset
                if a.burn_lyrics and has_video:
                    _burn(clip, srt, sub_style, crf=a.crf)
            elif want_lyrics and match:
                log("    no timed lyrics found")
            rows.append(row)
            tracks.write(out / tracks.FILENAME, rows)
    log(f"\nDone: {len(rows)} clip(s) in {out}/, see {out / tracks.FILENAME}")
    return 0


# --- lyrics / burn -----------------------------------------------------------------------------

def _row_for(clip: Path) -> tuple[list[Track], Track | None]:
    rows = tracks.read(clip.parent / tracks.FILENAME)
    return rows, next((r for r in rows if r.file == clip.name), None)


def _rename_clip(clip: Path, title: str, artist: str, row: Track | None) -> Path:
    m = re.match(r"^(\d+)_", clip.stem)
    prefix = m.group(0) if m else (f"{row.index:02d}_" if row else "")
    label = f"{title}-{artist}" if artist else title
    new_clip = clip.with_name(f"{prefix}{media.safe_name(label)}{clip.suffix}")
    if new_clip == clip or new_clip.exists():
        return clip
    clip.rename(new_clip)
    sidecars = [(clip.with_suffix(ext), new_clip.with_suffix(ext)) for ext in (".lrc", ".srt", ".ass", ".review.txt")]
    sidecars.append((_burned_path(clip), _burned_path(new_clip)))
    for src_sidecar, dst_sidecar in sidecars:
        if src_sidecar.exists() and not dst_sidecar.exists():
            src_sidecar.rename(dst_sidecar)
    shazam_path = clip.parent / ".songcut" / "shazam.json"
    if shazam_path.exists():
        data = json.loads(shazam_path.read_text(encoding="utf-8"))
        if clip.name in data:
            data[new_clip.name] = data.pop(clip.name)
            shazam_path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    if row:
        row.file = new_clip.name
    log(f"Renamed {clip.name} -> {new_clip.name}")
    return new_clip


def cmd_lyrics(a: argparse.Namespace) -> int:
    from .lyrics import find_lyrics, lyric_language, lyricbridge_lrc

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
    elif a.track:
        source, sep, track_id = a.track.partition(":")
        source, track_id = source.strip().lower(), track_id.strip()
        if not sep or not source or not track_id:
            sys.exit(f"invalid --track {a.track!r}: expected SOURCE:ID (e.g. kugou:<hash>)")
        lrc = lyricbridge_lrc(source, track_id)
    elif a.url:
        source, track_id = "url", a.url.strip()
        lrc = lyricbridge_lrc(None, track_id)
    elif existing.exists() and not (a.title or a.artist or a.search):
        lrc = existing.read_text(encoding="utf-8-sig")
        source, track_id = (row.lyrics_source, row.track_id) if row else ("manual", "")
        log(f"Reusing {existing.name}")
    else:
        names = [(title, artist)] if (a.title or a.artist) else (_load_names(clip) or [(title, artist)])
        if not names[0][0]:
            sys.exit("no title known for this clip: pass --title/--artist, --track SOURCE:ID, --url, "
                     "--netease-id or --lrc")
        found = find_lyrics(names, duration, _sources(a.sources), log=log)
        if not found:
            sys.exit("no timed lyrics found")
        lrc, source, track_id = found.lrc, found.source, found.track_id

    if subtitles.timed_line_count(lrc) == 0:
        sys.exit("these lyrics have no timestamps")
    if (a.title or a.artist) and title:
        clip = _rename_clip(clip, title, artist, row)
    sub_style = style.from_args(a)
    srt, status, summary = _write_lyrics(clip, lrc, duration, offset, align=not a.no_align,
                                         whisper_model=a.whisper_model)
    log(f"Wrote {clip.with_suffix('.lrc').name} and {srt.name} (offset {offset:+g}s)")
    if row:
        row.title, row.artist = title, artist
        row.language = lyric_language(lrc)
        row.lyrics_source, row.track_id, row.offset = source, track_id, offset
        row.status, row.align = status, summary
        tracks.write(clip.parent / tracks.FILENAME, rows)
    if a.burn:
        if not has_video:
            sys.exit("clip has no video stream to burn into")
        log(f"Wrote {_burn(clip, srt, sub_style).name}")
    return 0


def cmd_burn(a: argparse.Namespace) -> int:
    clip = _existing(a.clip)
    srt = _existing(a.srt if a.srt else clip.with_suffix(".srt"))
    dst = Path(a.output) if a.output else _burned_path(clip)
    _burn(clip, srt, style.from_args(a), dst, crf=a.crf)
    log(f"Wrote {dst} (style saved in {clip.with_suffix('.ass').name})")
    return 0


def cmd_fonts(a: argparse.Namespace) -> int:
    import subprocess

    query = f":lang={a.lang}" if a.lang else ":"
    out = subprocess.run(["fc-list", query, "family"], check=True, capture_output=True, text=True).stdout
    families = sorted({f.strip() for line in out.splitlines() for f in line.split(",") if f.strip()})
    for f in families:
        print(f)
    if a.fonts_dir:
        for f in sorted(Path(a.fonts_dir).rglob("*")):
            if f.suffix.lower() in {".ttf", ".otf", ".ttc"}:
                print(f"{f}  (use the family name inside the file with --font, and --fonts-dir {a.fonts_dir})")
    return 0


# --- argument parsing --------------------------------------------------------------------------

class _Help(argparse.ArgumentDefaultsHelpFormatter):
    def _get_help_string(self, action):
        if action.default in (None, False) or "%(default)" in (action.help or ""):
            return action.help
        return super()._get_help_string(action)


def build_parser() -> argparse.ArgumentParser:
    default_sources = ",".join(lyrics.DEFAULT_SOURCES)
    p = argparse.ArgumentParser(
        prog="songcut",
        description="Cut songs out of a livestream recording, identify them (Shazam) and attach timed "
                    "lyrics (multi-source via lyricbridge, plus LRCLIB).",
    )
    p.add_argument("--version", action="version", version=f"songcut {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    r = sub.add_parser("run", help="find songs in a recording and cut them", formatter_class=_Help)
    r.add_argument("input", help="recording (any format ffmpeg reads)")
    r.add_argument("-o", "--output", help="output folder (default: <input>_songs)")
    r.add_argument("--lyrics", action="store_true", help="look up lyrics, write .lrc and .srt next to each clip")
    r.add_argument("--burn-lyrics", action="store_true", help="also render the .srt into <clip>_burned.mp4")
    r.add_argument("--lyrics-offset", type=float, default=0.0, metavar="S",
                   help="extra delay for every line after timing, S seconds (negative = earlier)")
    r.add_argument("--sources", default=default_sources, help="lyric sources, in order")
    r.add_argument("--no-align", action="store_true",
                   help="skip automatic timing (vocal separation + Whisper); use the LRC times as they are")
    r.add_argument("--whisper-model", default="turbo", help="Whisper model for automatic timing")
    g = r.add_argument_group("segmentation")
    g.add_argument("--chunk", type=float, default=300.0, help="INA analysis chunk (s)")
    g.add_argument("--context", type=float, default=10.0, help="extra audio around each chunk (s)")
    g.add_argument("--merge-gap", type=float, default=15.0,
                   help="music runs closer than this are one song unless Shazam hears different songs (s)")
    g.add_argument("--min-duration", type=float, default=60.0, help="drop clips shorter than this (s)")
    g.add_argument("--pad-before", type=float, default=1.5, help="keep this much before a song (s)")
    g.add_argument("--pad-after", type=float, default=2.0, help="keep this much after a song (s)")
    g.add_argument("--batch-size", type=int, default=256, help="INA inference batch size")
    g.add_argument("--min-loudness-ratio", type=float, default=0.60,
                   help="drop music runs quieter than this share of the recording's overall RMS loudness (0 disables)")
    g.add_argument("--dry-run", action="store_true", help="only print the music sections (no Shazam)")
    g.add_argument("--keep-temp", action="store_true", help="keep the 16 kHz analysis WAV")
    o = r.add_argument_group("output")
    o.add_argument("--copy", action="store_true", help="stream copy (fast, cuts on keyframes only)")
    o.add_argument("--crf", type=int, default=18, help="x264 quality when re-encoding")
    o.add_argument("--no-identify", action="store_true", help="skip Shazam")
    o.add_argument("--keep-bgm", action="store_true",
                   help="keep clips Shazam recognises but that have no lyrics anywhere (normally dropped "
                        "as background music)")
    o.add_argument("--shazam-locales", default="zh-CN:CN,ja-JP:JP,en-US:US",
                   help="ask Shazam in each language:country; all answers are kept and searched for lyrics")
    style.add_arguments(r)
    r.set_defaults(func=cmd_run)

    ly = sub.add_parser("lyrics", help="(re)do the lyrics of one clip and update tracks.csv",
                        formatter_class=_Help)
    ly.add_argument("clip")
    src = ly.add_mutually_exclusive_group()
    src.add_argument("--netease-id", help="use this NetEase song id")
    src.add_argument("--qq-id", help="use this QQ Music song id")
    src.add_argument("--track", metavar="SOURCE:ID",
                     help="use this lyricbridge track, e.g. kugou:<hash>, migu:<id>, kuwo:<id>")
    src.add_argument("--url", help="fetch lyrics from a track URL (provider auto-detected by lyricbridge)")
    src.add_argument("--lrc", help="use this .lrc file (for example one saved from LyricBridge)")
    src.add_argument("--search", action="store_true", help="search again even if a .lrc exists")
    ly.add_argument("--title", help="song title (overrides the Shazam result)")
    ly.add_argument("--artist", help="artist (overrides the Shazam result)")
    ly.add_argument("--lyrics-offset", type=float, metavar="S",
                    help="extra delay for every line after timing, S seconds (default: the value in tracks.csv)")
    ly.add_argument("--sources", default=default_sources, help="lyric sources, in order")
    ly.add_argument("--burn", action="store_true", help="also render <clip>_burned.mp4")
    ly.add_argument("--no-align", action="store_true", help="use the LRC times as they are")
    ly.add_argument("--whisper-model", default="turbo")
    style.add_arguments(ly)
    ly.set_defaults(func=cmd_lyrics)

    b = sub.add_parser("burn", help="render a (hand-edited) .srt into the clip", formatter_class=_Help)
    b.add_argument("clip")
    b.add_argument("--srt", help="subtitle file (default: <clip>.srt)")
    b.add_argument("-o", "--output", help="default: <clip>_burned.mp4")
    b.add_argument("--crf", type=int, default=18)
    style.add_arguments(b)
    b.set_defaults(func=cmd_burn)

    f = sub.add_parser("fonts", help="list the font families available for --font")
    f.add_argument("--lang", help="only fonts covering this language, e.g. ja, zh-cn, ko")
    f.add_argument("--fonts-dir", help="also list font files in this folder")
    f.set_defaults(func=cmd_fonts)
    return p


def main(argv: list[str] | None = None) -> int:
    import warnings

    warnings.filterwarnings("ignore", message="pkg_resources is deprecated")  # zhconv
    warnings.filterwarnings("ignore", message=".*Efficient attention on Current AMD GPU")  # torch on ROCm
    warnings.filterwarnings("ignore", message=r".*(segments failed to align|Failed to align the last)")  # in review
    os.environ.setdefault("TQDM_DISABLE", "1")  # stable-ts progress bars
    a = build_parser().parse_args(argv)
    return a.func(a)


if __name__ == "__main__":
    raise SystemExit(main())
