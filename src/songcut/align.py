"""Automatic lyric timing: line up an LRC with what was actually sung in a clip.

1. Demucs separates the vocals of the clip.
2. A vocal-activity curve (20 ms frames) is cross-correlated with the LRC's "sung" pattern to find
   the global offset (live intros differ; a clip may also start in the middle of a song).
3. The lines inside the clip are force-aligned to the vocals with Whisper (stable-ts).
4. Every line gets two candidate times, LRC + offset and the forced alignment, and is decided by
   agreement and by whether the singer is audible there. Lines nobody can vouch for are flagged.

The pure decision logic (offset search, per-line choice) is separate from the models so it can be
unit tested.
"""

from __future__ import annotations

import contextlib
import io
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

FRAME = 0.02  # seconds per activity frame
MIN_ALIGNED_SHARE = 0.6  # below this share of confirmed lines a clip stays a draft
DISTRUST_SHARE = 0.3     # below this, LRC-only placements are flagged too (nothing backs them up)
SR = 16000


@dataclass
class AlignParams:
    whisper_model: str = "turbo"
    agree: float = 1.0          # forced alignment within this many seconds of LRC+offset: agree
    min_activity: float = 0.5   # share of voiced frames needed to call a window "sung"
    max_offset: float = 60.0    # search the global offset in [-lrc_length, +max_offset]
    lead_in: float = 0.15       # show a line slightly before it is sung
    max_hold: float = 8.0       # never keep a line on screen longer than this without singing


@dataclass
class LineTiming:
    text: str
    lrc: float                  # original LRC time
    start: float
    end: float
    source: str                 # aligned | lrc | flagged
    reason: str = ""


@dataclass
class AlignResult:
    offset: float
    lines: list[LineTiming] = field(default_factory=list)
    unassigned: list[tuple[float, float]] = field(default_factory=list)  # sung but no lyric
    lyrics_match: bool = True   # the transcription recognised enough of these lyrics
    note: str = ""

    @property
    def flagged(self) -> list[LineTiming]:
        return [ln for ln in self.lines if ln.source == "flagged"]

    @property
    def aligned_share(self) -> float:
        return sum(ln.source == "aligned" for ln in self.lines) / len(self.lines) if self.lines else 0.0

    @property
    def ok(self) -> bool:
        """Safe to publish without listening: every line backed by evidence, nothing left over."""
        return (bool(self.lines) and self.lyrics_match and not self.flagged and not self.unassigned
                and self.aligned_share >= MIN_ALIGNED_SHARE)

    def distrust(self, reason: str) -> None:
        """Without independent confirmation, LRC-only placements are guesses too."""
        self.note = reason
        for ln in self.lines:
            if ln.source == "lrc":
                ln.source, ln.reason = "flagged", reason


# --- pure logic ----------------------------------------------------------------------------------

def activity(vocals: np.ndarray, rel_db: float = 30.0) -> np.ndarray:
    """Boolean voiced/unvoiced per 20 ms frame, relative to the loud end of the vocal track."""
    hop = int(SR * FRAME)
    n = len(vocals) // hop
    if n == 0:
        return np.zeros(0, dtype=bool)
    frames = vocals[: n * hop].reshape(n, hop)
    db = 20 * np.log10(np.sqrt((frames.astype(np.float64) ** 2).mean(1)) + 1e-9)
    ref = np.percentile(db, 95)
    act = db > ref - rel_db
    # morphological closing over 0.3 s so breaths and consonants don't split a sung line
    k = int(0.3 / FRAME)
    kernel = np.ones(k)
    dilated = np.convolve(act.astype(float), kernel, mode="same") > 0
    return np.convolve(dilated.astype(float), kernel, mode="same") >= k - 1e-9


def share(act: np.ndarray, start: float, end: float) -> float:
    a, b = max(0, int(start / FRAME)), min(len(act), int(end / FRAME))
    return float(act[a:b].mean()) if b > a else 0.0


def find_offset(times: list[float], act: np.ndarray, max_offset: float = 60.0) -> tuple[float, float]:
    """Global offset (seconds to add to LRC times) at which the singer starts singing where lines start:
    voiced just after each line start, quieter just before it. Fallback when lyric matching fails.
    Returns (offset, score); only offsets that put at least 5 lines inside the clip are considered."""
    if not times or not len(act):
        return 0.0, 0.0
    c = np.concatenate([[0.0], np.cumsum(act.astype(float))])
    n = len(act)
    t = np.asarray(times, dtype=float)
    gaps = np.append(np.diff(t), 4.0)
    during_len = np.clip(gaps - 0.2, 0.5, 2.0)

    def mean(a: np.ndarray, b: np.ndarray) -> np.ndarray:
        ia, ib = np.clip((a / FRAME).astype(int), 0, n), np.clip((b / FRAME).astype(int), 0, n)
        return np.where(ib > ia, (c[ib] - c[ia]) / np.maximum(ib - ia, 1), 0.0)

    def score(o: float) -> float:
        s = t + o
        inside = (s >= 0.6) & (s + 1.0 <= n * FRAME)
        if inside.sum() < 5:
            return -2.0
        val = mean(s, s + during_len) - 0.5 * mean(s - 0.6, s - 0.1)
        return float(val[inside].mean())

    lo, hi = -(t[-1] + 2.0), max_offset
    coarse = np.arange(lo, hi + 1e-9, 0.1)
    scores = [score(o) for o in coarse]
    best = float(coarse[int(np.argmax(scores))])
    fine = np.arange(best - 0.12, best + 0.121, FRAME)
    fscores = [score(o) for o in fine]
    k = int(np.argmax(fscores))
    return float(fine[k]), fscores[k]


def decide(lines: list[tuple[float, str]], forced: list[tuple[float, float, float]], offset: float,
           act: np.ndarray, clip_duration: float, p: AlignParams,
           anchors: list[list[float]] | None = None) -> AlignResult:
    """lines: (lrc time, text) inside the clip; forced: (start, end, probability) per line;
    anchors: per line, clip times where the free transcription heard this line."""
    anchors = anchors or [[] for _ in lines]
    out: list[LineTiming] = []
    for i, ((t, text), (fs, fe, prob)) in enumerate(zip(lines, forced, strict=True)):
        prior_s = t + offset
        nxt = lines[i + 1][0] + offset if i + 1 < len(lines) else min(prior_s + 5.0, clip_duration)
        prior_e = min(nxt, prior_s + p.max_hold)
        length = max(0.8, prior_e - prior_s)
        win = max(1.0, min(length, 3.0))  # judge audibility on the first seconds
        act_prior = share(act, prior_s, prior_s + win)
        act_forced = share(act, fs, fs + max(1.0, min(fe - fs, 3.0)))
        near = [a for a in anchors[i] if abs(a - prior_s) <= 20.0]
        ta = min(near, key=lambda a: abs(a - prior_s)) if near else None
        if abs(fs - prior_s) <= p.agree:
            out.append(LineTiming(text, t, fs, fe, "aligned"))
        elif ta is not None and abs(fs - ta) <= 1.5:
            out.append(LineTiming(text, t, fs, fe, "aligned", f"heard {fs - prior_s:+.1f}s from LRC"))
        elif ta is not None and abs(ta - prior_s) > p.agree and share(act, ta, ta + win) >= p.min_activity:
            out.append(LineTiming(text, t, ta, ta + length, "lrc", f"placed by transcription {ta - prior_s:+.1f}s"))
        elif act_forced >= p.min_activity and act_prior < 0.25 and prob >= 0.5:
            out.append(LineTiming(text, t, fs, fe, "aligned", f"moved {fs - prior_s:+.1f}s from LRC"))
        elif act_prior >= p.min_activity:
            out.append(LineTiming(text, t, prior_s, prior_e, "lrc", f"forced alignment at {fs:.1f}s disagreed"))
        else:
            out.append(LineTiming(text, t, prior_s, prior_e, "flagged",
                                  "no audible singing at the LRC time or the aligned time"))
    _fix_order(out)
    _finish_ends(out, act, clip_duration, p)
    return AlignResult(offset, out, _unassigned(out, act))


def fine_offset(lines: list[tuple[float, str]], forced: list[tuple[float, float, float]], coarse: float,
                window: float = 2.5) -> float:
    """Median shift of the forced alignment against the LRC, over lines that roughly agree."""
    diffs = [fs - t for (t, _), (fs, _, prob) in zip(lines, forced, strict=True)
             if abs(fs - (t + coarse)) <= window and prob >= 0.3]
    return float(np.median(diffs)) if len(diffs) >= 3 else coarse


# --- text anchors ----------------------------------------------------------------------------------

_kakasi = None
_KANA = re.compile(r"[\u3040-\u30ff]")
_HANGUL = re.compile(r"[\uac00-\ud7af]")
_HAN = re.compile(r"[\u4e00-\u9fff]")
_ASCII_LETTER = re.compile(r"[A-Za-z]")


def sung_text(text: str, language: str) -> str:
    """Pick the single sung line from a possibly multiline (bilingual) lyric cue."""
    if "\n" not in text:
        return text
    parts = [p.strip() for p in text.splitlines() if p.strip()]
    if not parts:
        return ""
    if language == "ja":
        match = next((p for p in parts if _KANA.search(p)), None)
    elif language == "ko":
        match = next((p for p in parts if _HANGUL.search(p)), None)
    elif language == "zh":
        match = next((p for p in parts if _HAN.search(p) and not _KANA.search(p) and not _HANGUL.search(p)), None)
    elif language == "en":
        match = next((p for p in parts
                      if _ASCII_LETTER.search(p) and not (_KANA.search(p) or _HANGUL.search(p) or _HAN.search(p))),
                     None)
    else:
        match = None
    return match if match is not None else parts[0]


def reading(text: str, language: str) -> str:
    """Pronunciation-ish string for fuzzy matching: hiragana for Japanese, pinyin for Chinese."""
    import unicodedata

    text = unicodedata.normalize("NFKC", text).casefold()
    if language == "ja":
        global _kakasi
        if _kakasi is None:
            import pykakasi

            _kakasi = pykakasi.kakasi()
        text = "".join(x["hira"] for x in _kakasi.convert(text))
    elif language == "zh":
        from pypinyin import lazy_pinyin

        text = "".join(lazy_pinyin(text))
    return "".join(c for c in text if c.isalnum())


Hyp = tuple[str, list[float]]  # reading of a transcript segment, time of each character


def find_anchors(lines: list[tuple[float, str]], hyps: list[Hyp], language: str,
                 min_score: float = 85.0, min_chars: int = 4) -> list[list[tuple[float, float]]]:
    """For each lyric line, the (clip time, weight) where the transcription heard it."""
    from rapidfuzz import fuzz

    readings = [reading(sung_text(b, language), language) for _, b in lines]
    counts: dict[str, int] = {}
    for r in readings:
        counts[r] = counts.get(r, 0) + 1
    out: list[list[tuple[float, float]]] = [[] for _ in lines]
    for i, r in enumerate(readings):
        if len(r) < min_chars:
            continue
        for h, times in hyps:
            if len(h) < min_chars:
                continue
            m = fuzz.partial_ratio_alignment(r, h, score_cutoff=min_score)
            if m is None:
                continue
            matched = min(len(r), len(h))
            if matched < min_chars:
                continue
            if len(r) <= len(h):   # the line sits inside the transcript segment
                when = times[m.dest_start]
            else:                  # the segment is a piece of the line: back up to the line start
                per_char = (times[-1] - times[0]) / max(1, len(h) - 1) if len(h) > 1 else 0.25
                when = times[0] - m.src_start * max(per_char, 0.1)
            weight = (m.score / 100) * min(1.0, matched / 8) / counts[r]
            out[i].append((when, weight))
    return out


def vote_offset(lines: list[tuple[float, str]], anchors: list[list[tuple[float, float]]],
                tolerance: float = 0.75) -> tuple[float, float]:
    """Offset most anchors agree on. Returns (offset, total weight behind it)."""
    props = [(when - t, w) for (t, _), hits in zip(lines, anchors, strict=True) for when, w in hits]
    if not props:
        return 0.0, 0.0
    best, best_w = 0.0, 0.0
    for o, _ in props:
        close = [(q, w) for q, w in props if abs(q - o) <= tolerance]
        total = sum(w for _, w in close)
        if total > best_w:
            best_w = total
            best = float(np.average([q for q, _ in close], weights=[w for _, w in close]))
    return best, best_w


def _fix_order(lines: list[LineTiming]) -> None:
    """A line must not start before the previous one; flag it if it would."""
    for prev, cur in zip(lines, lines[1:], strict=False):
        if cur.start < prev.start + 0.2:
            cur.start = prev.start + 0.2
            if cur.source != "flagged":
                cur.source, cur.reason = "flagged", "out of order after alignment"


def _finish_ends(lines: list[LineTiming], act: np.ndarray, clip_duration: float, p: AlignParams) -> None:
    for i, ln in enumerate(lines):
        ln.start = max(0.0, ln.start - p.lead_in)
        if i:
            ln.start = max(ln.start, lines[i - 1].start + 0.2)
    for i, ln in enumerate(lines):
        nxt = lines[i + 1].start if i + 1 < len(lines) else clip_duration
        end = max(ln.end, ln.start + 0.8)
        if nxt - end < 1.5:  # keep the line up through short gaps
            end = nxt
        ln.end = min(end, nxt, ln.start + p.max_hold, clip_duration)


def _unassigned(lines: list[LineTiming], act: np.ndarray, min_len: float = 4.0) -> list[tuple[float, float]]:
    """Stretches of singing (>= min_len s) that no lyric line covers, e.g. an extra chorus."""
    covered = np.zeros(len(act), dtype=bool)
    for ln in lines:
        covered[int(max(0, ln.start - 1) / FRAME): int((ln.end + 1) / FRAME)] = True
    free = act & ~covered
    out, start = [], None
    for i, v in enumerate(np.append(free, False)):
        if v and start is None:
            start = i
        elif not v and start is not None:
            if (i - start) * FRAME >= min_len:
                out.append((start * FRAME, i * FRAME))
            start = None
    return out


# --- language ------------------------------------------------------------------------------------

def guess_language(texts: list[str]) -> str:
    s = "".join(texts)
    if re.search(r"[぀-ヿ]", s):
        return "ja"
    if re.search(r"[가-힯]", s):
        return "ko"
    if re.search(r"[一-鿿]", s):
        return "zh"
    return "en"


# --- models --------------------------------------------------------------------------------------

_models: dict = {}


def _device() -> str:
    import torch

    return "cuda" if torch.cuda.is_available() else "cpu"


def separate_vocals(clip: Path, log=print) -> np.ndarray:
    """Return the vocal stem of a media file as 16 kHz mono float32."""
    import torch
    import torchaudio.functional as AF
    from demucs.apply import apply_model
    from demucs.pretrained import get_model

    raw = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", str(clip), "-vn", "-ac", "2", "-ar", "44100",
                          "-f", "f32le", "-"], check=True, capture_output=True).stdout
    wav = torch.from_numpy(np.frombuffer(raw, dtype=np.float32).reshape(-1, 2).T.copy())
    if "demucs" not in _models:
        _models["demucs"] = get_model("htdemucs").eval().to(_device())
    model = _models["demucs"]
    ref = wav.mean(0)
    mean, std = ref.mean(), ref.std() + 1e-8
    with torch.no_grad():
        stems = apply_model(model, ((wav - mean) / std)[None], device=_device(), split=True, overlap=0.25,
                            progress=False)[0]
    vocals = (stems[model.sources.index("vocals")] * std + mean).mean(0).cpu()
    return AF.resample(vocals, 44100, SR).numpy().astype(np.float32)


def _whisper(model_name: str):
    import os

    import stable_whisper

    key = f"whisper:{model_name}"
    if key not in _models:
        _models[key] = stable_whisper.load_model(model_name, device=_device(),
                                                 download_root=os.environ.get("SONGCUT_WHISPER_DIR"))
    return _models[key]


def force_align(vocals: np.ndarray, texts: list[str], language: str,
                model_name: str) -> list[tuple[float, float, float]]:
    model = _whisper(model_name)
    with contextlib.redirect_stderr(io.StringIO()):  # stable-ts' "Adjustment" bar ignores verbose
        res = model.align(vocals, "\n".join(texts), language=language, original_split=True, verbose=None)
    out = []
    segs = list(res.segments)
    for i in range(len(texts)):
        if i < len(segs):
            s = segs[i]
            probs = [w.probability for w in s.words] or [0.0]
            out.append((float(s.start), float(s.end), float(np.mean(probs))))
        else:
            out.append((float("nan"), float("nan"), 0.0))
    return out


def transcribe(vocals: np.ndarray, language: str, model_name: str) -> list[Hyp]:
    """Free transcription with word timestamps, turned into (reading, per-character times)."""
    model = _whisper(model_name)
    res = model.transcribe(vocals, language=language, word_timestamps=True, condition_on_previous_text=False,
                           no_speech_threshold=None, compression_ratio_threshold=None, logprob_threshold=None,
                           temperature=0.0, verbose=None)
    hyps: list[Hyp] = []
    for seg in res.segments:
        chars, times = "", []
        for w in seg.words:
            r = reading(w.word, language)
            if not r:
                continue
            step = (w.end - w.start) / len(r)
            chars += r
            times += [w.start + k * step for k in range(len(r))]
        if chars:
            hyps.append((chars, times))
    return hyps


def align_clip(clip: Path, lrc_lines: list[tuple[float, str]], clip_duration: float,
               params: AlignParams | None = None, log=print) -> AlignResult:
    """Full pipeline for one clip. lrc_lines: parse_lrc() output (blank lines allowed)."""
    p = params or AlignParams()
    sung = [(t, b) for t, b in lrc_lines if b]
    if not sung:
        return AlignResult(0.0)
    language = guess_language([b for _, b in sung])
    log("    separating vocals ...")
    vocals = separate_vocals(clip, log)
    act = activity(vocals)
    log(f"    transcribing vocals ({language}) ...")
    anchors = find_anchors(sung, transcribe(vocals, language, p.whisper_model), language)
    coarse, support = vote_offset(sung, anchors)
    how = f"{sum(len(a) for a in anchors)} lyric matches"
    lyrics_match = support >= 1.0
    if not lyrics_match:
        coarse, score = find_offset([t for t, _ in sung], act, p.max_offset)
        how = f"vocal activity, too few lyric matches (score {score:.2f})"
    keep = [i for i, (t, _) in enumerate(sung) if 0 <= t + coarse < clip_duration - 0.5]
    if not keep:
        log(f"    no lyric line falls inside the clip (offset {coarse:+.1f}s)")
        return AlignResult(coarse, lyrics_match=False, note="no lyric line falls inside the clip")
    inside = [sung[i] for i in keep]
    log(f"    forced alignment of {len(inside)} lines ...")
    forced = force_align(vocals, [sung_text(b, language) for _, b in inside], language, p.whisper_model)
    # a missing segment counts as "far away" so the LRC/activity rules decide
    forced = [(fs, fe, pr) if np.isfinite(fs) else (-1e6, -1e6, 0.0) for fs, fe, pr in forced]
    offset = fine_offset(inside, forced, coarse)
    log(f"    LRC offset {offset:+.2f}s (from {how})")
    result = decide(inside, forced, offset, act, clip_duration, p, [[w for w, _ in anchors[i]] for i in keep])
    result.lyrics_match = lyrics_match
    if not lyrics_match:
        result.distrust("the singing barely matches these lyrics (wrong song or wrong lyrics?)")
    elif result.aligned_share < DISTRUST_SHARE:
        result.distrust(f"only {result.aligned_share:.0%} of the lines were confirmed by alignment")
    elif result.aligned_share < MIN_ALIGNED_SHARE:
        result.note = f"only {result.aligned_share:.0%} of the lines were confirmed by alignment"
    return result


# --- output --------------------------------------------------------------------------------------

def to_cues(result: AlignResult) -> list[tuple[float, float, str]]:
    return [(ln.start, ln.end, ln.text) for ln in result.lines if ln.end > ln.start]


def review_text(result: AlignResult, fmt) -> str:
    verdict = "OK" if result.ok else "CHECK"
    rows = [f"{verdict}: offset {result.offset:+.2f}s, {len(result.lines)} lines, "
            f"{result.aligned_share:.0%} confirmed, {len(result.flagged)} flagged, "
            f"{len(result.unassigned)} unassigned singing"]
    if result.note:
        rows.append(f"note: {result.note}")
    for ln in result.lines:
        mark = {"aligned": " ", "lrc": "~", "flagged": "!"}[ln.source]
        note = f"  ({ln.reason})" if ln.reason else ""
        text = ln.text.replace("\n", " / ")
        rows.append(f"{mark} {fmt(ln.start)} - {fmt(ln.end)}  {text}{note}")
    for s, e in result.unassigned:
        rows.append(f"? {fmt(s)} - {fmt(e)}  singing with no lyric line (extra repeat, ad-lib, or a different song?)")
    rows.append("")
    rows.append("  = forced alignment agrees with the LRC    ~ LRC timing kept (alignment disagreed)")
    rows.append("! needs checking                           ? sung but not covered by the lyrics")
    return "\n".join(rows) + "\n"
