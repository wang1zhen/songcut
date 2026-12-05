"""Find song boundaries in a full recording with inaSpeechSegmenter (INA)."""

from __future__ import annotations

import math
import sys
import warnings
from dataclasses import dataclass
from pathlib import Path

Interval = tuple[float, float]
Label = tuple[str, float, float]

SAMPLE_RATE = 16000


@dataclass
class SegmentParams:
    chunk: float = 300.0        # analyse this many seconds at a time
    context: float = 10.0       # extra audio read before / after each chunk
    merge_gap: float = 15.0     # music runs closer than this belong to the same song, unless Shazam
                                # recognises different songs on either side of the gap
    min_duration: float = 60.0  # shorter clips are dropped
    pad_before: float = 1.5
    pad_after: float = 2.0
    batch_size: int = 256
    split_gap: float = 4.0      # music runs closer than this are always one piece
    min_run: float = 15.0       # pieces shorter than this are not sent to Shazam on their own
    min_loudness_ratio: float = 0.60  # drop music runs quieter than this share of overall RMS (0 disables)


# --- pure functions (unit tested) -------------------------------------------------------------

def chunk_windows(total: float, chunk: float, context: float) -> list[tuple[float, float, float, float]]:
    """Split [0, total) into chunks. Returns (keep_start, keep_end, read_start, read_end)."""
    out = []
    s = 0.0
    while s < total:
        e = min(s + chunk, total)
        out.append((s, e, max(0.0, s - context), min(total, e + context)))
        s = e
    return out


def clip_labels(labels: list[Label], start: float, end: float) -> list[Label]:
    """Keep the part of each label that falls inside [start, end)."""
    out = []
    for lab, s, e in labels:
        s2, e2 = max(s, start), min(e, end)
        if e2 > s2:
            out.append((lab, s2, e2))
    return out


def music_intervals(labels: list[Label]) -> list[Interval]:
    return sorted((s, e) for lab, s, e in labels if lab == "music")


def merge_intervals(intervals: list[Interval], gap: float) -> list[Interval]:
    merged: list[list[float]] = []
    for s, e in sorted(intervals):
        if merged and s - merged[-1][1] <= gap + 1e-9:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return [(s, e) for s, e in merged]


def filter_min(intervals: list[Interval], min_duration: float) -> list[Interval]:
    return [(s, e) for s, e in intervals if e - s >= min_duration - 1e-9]


def pad_intervals(intervals: list[Interval], before: float, after: float, total: float) -> list[Interval]:
    return [(max(0.0, s - before), min(total, e + after)) for s, e in intervals]


def candidates(labels: list[Label], params: SegmentParams, total: float) -> list[Interval]:
    merged = merge_intervals(music_intervals(labels), params.merge_gap)
    kept = filter_min(merged, params.min_duration)
    return pad_intervals(kept, params.pad_before, params.pad_after, total)


def song_groups(labels: list[Label], params: SegmentParams) -> list[list[Interval]]:
    """Music runs (joined across gaps <= split_gap), grouped across gaps <= merge_gap. A group may hold
    several songs; split_by_identity() separates them once each run has been identified."""
    runs = merge_intervals(music_intervals(labels), params.split_gap)
    groups: list[list[Interval]] = []
    for r in runs:
        if groups and r[0] - groups[-1][-1][1] <= params.merge_gap + 1e-9:
            groups[-1].append(r)
        else:
            groups.append([r])
    return [g for g in groups if g[-1][1] - g[0][0] >= params.min_duration - 1e-9]


def split_by_identity(runs: list[Interval], keys: list) -> list[tuple[float, float, int | None]]:
    """Cut a group between two runs recognised as different songs. Unrecognised runs stay with the
    song before them (or the one after, at the start). A key is a string or a set of candidate keys
    (two sets are the same song when they share a key). Returns (start, end, index of the run that
    named the piece, or None)."""
    def differ(a, b) -> bool:
        a, b = ({a} if isinstance(a, str) else set(a)), ({b} if isinstance(b, str) else set(b))
        return not a & b

    pieces: list[tuple[float, float, int | None]] = []
    start, end, key, named = runs[0][0], runs[0][1], keys[0], (0 if keys[0] is not None else None)
    for i in range(1, len(runs)):
        k = keys[i]
        if k is not None and key is not None and differ(k, key):
            pieces.append((start, end, named))
            start, key, named = runs[i][0], k, i
        elif key is None and k is not None:
            key, named = k, i
        end = runs[i][1]
    pieces.append((start, end, named))
    return pieces


def drop_quiet_music(
    labels: list[Label],
    run_rms: list[tuple[Interval, float]],
    global_rms: float,
    min_ratio: float,
) -> list[Label]:
    """Drop 'music' labels overlapping any run whose RMS is below global_rms * min_ratio."""
    if min_ratio <= 0 or global_rms <= 0:
        return labels
    thresh = global_rms * min_ratio
    quiet = [r for r, rms in run_rms if rms < thresh]
    if not quiet:
        return labels
    return [
        (lab, s, e)
        for lab, s, e in labels
        if lab != "music" or not any(s < re and e > rs for rs, re in quiet)
    ]


# --- loudness filtering ------------------------------------------------------------------------

def wav_overall_rms(wav: Path, block_frames: int = SAMPLE_RATE * 60) -> float:
    """Compute exact overall RMS of a WAV file in constant memory."""
    import numpy as np
    import soundfile as sf

    sum_sq = 0.0
    count = 0
    with sf.SoundFile(str(wav)) as f:
        for block in f.blocks(blocksize=block_frames, dtype="float64"):
            if block.size == 0:
                continue
            sum_sq += float(np.sum(block * block))
            count += block.size
    return math.sqrt(sum_sq / count) if count > 0 else 0.0


def interval_rms(wav: Path, start: float, end: float) -> float:
    """Compute RMS of the [start, end) seconds interval in a WAV file."""
    import numpy as np
    import soundfile as sf

    if end <= start:
        return 0.0
    with sf.SoundFile(str(wav)) as f:
        sr = f.samplerate
        s = max(0, int(start * sr))
        e = max(s, int(end * sr))
        if e <= s or s >= len(f):
            return 0.0
        f.seek(s)
        sig = f.read(e - s, dtype="float64")
    if sig.size == 0:
        return 0.0
    return math.sqrt(float(np.mean(sig * sig)))


def filter_quiet_music(wav: Path, labels: list[Label], params: SegmentParams, log=print) -> list[Label]:
    """Drop music runs quieter than params.min_loudness_ratio of the recording's overall RMS."""
    if params.min_loudness_ratio <= 0:
        return labels
    global_rms = wav_overall_rms(wav)
    if global_rms <= 0:
        return labels
    runs = merge_intervals(music_intervals(labels), params.split_gap)
    run_rms = [(r, interval_rms(wav, r[0], r[1])) for r in runs]
    thresh = global_rms * params.min_loudness_ratio
    dropped = sum(1 for _, rms in run_rms if rms < thresh)
    if dropped:
        log(f"Filtered {dropped} quiet music run(s) below {params.min_loudness_ratio:g}x "
            f"overall loudness (RMS {thresh:.4f} vs overall {global_rms:.4f})")
    return drop_quiet_music(labels, run_rms, global_rms, params.min_loudness_ratio)


# --- INA ---------------------------------------------------------------------------------------

def _quiet_tensorflow() -> None:
    import os

    os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "2")
    warnings.filterwarnings("ignore", category=UserWarning)


def _silence_predict(model) -> None:
    """INA calls model.predict(..., verbose=2), which prints a line per chunk."""
    predict = model.predict

    def quiet(*args, **kwargs):
        kwargs["verbose"] = 0
        return predict(*args, **kwargs)

    model.predict = quiet


def run_ina(wav: Path, total: float, params: SegmentParams, log=print) -> list[Label]:
    """Label the whole 16 kHz mono WAV chunk by chunk and stitch the results together."""
    _quiet_tensorflow()
    import numpy as np
    import soundfile as sf
    from inaSpeechSegmenter import Segmenter
    from inaSpeechSegmenter.sidekit_mfcc import mfcc

    try:
        import tensorflow as tf

        gpus = tf.config.list_physical_devices("GPU")
        for gpu in gpus:  # leave GPU memory for PyTorch (vocal separation, Whisper) in the same process
            tf.config.experimental.set_memory_growth(gpu, True)
        log(f"TensorFlow {tf.__version__}, GPU: {', '.join(g.name for g in gpus) or 'none (CPU)'}")
    except Exception:  # pragma: no cover - informational only
        pass

    seg = Segmenter(vad_engine="smn", detect_gender=False, batch_size=params.batch_size)
    _silence_predict(seg.vad.nn)
    windows = chunk_windows(total, params.chunk, params.context)
    labels: list[Label] = []
    for i, (keep_s, keep_e, read_s, read_e) in enumerate(windows, 1):
        sig, sr = sf.read(str(wav), start=int(read_s * SAMPLE_RATE), stop=int(read_e * SAMPLE_RATE),
                          dtype="float32")
        assert sr == SAMPLE_RATE, sr
        if len(sig) < SAMPLE_RATE:  # under a second left, nothing to classify
            continue
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", category=RuntimeWarning)
            _, loge, _, mspec = mfcc(sig.astype(np.float32), get_mspec=True)
        difflen = 0
        if len(loge) < 68:
            difflen = 68 - len(loge)
            mspec = np.concatenate((mspec, np.ones((difflen, 24)) * np.min(mspec)))
        chunk_labels = seg.segment_feats(mspec, loge, difflen, read_s)
        labels.extend(clip_labels(chunk_labels, keep_s, keep_e))
        print(f"\r  INA {i}/{len(windows)}", end="", file=sys.stderr, flush=True)
    print(file=sys.stderr)
    return labels
