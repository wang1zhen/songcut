"""LRC parsing and LRC -> SRT conversion.

LRC timestamps are relative to the start of the *recording on the music service*. songcut treats
them as relative to the start of the *clip*, so they only line up when the live version starts
like the studio version; --lyrics-offset shifts the whole file.
"""

from __future__ import annotations

import re

_TIME = re.compile(r"\[(\d{1,3}):(\d{1,2}(?:[.:]\d{1,3})?)\]")
_TAG = re.compile(r"^\[([a-zA-Z#]+):(.*)\]\s*$")
_WORD_TIME = re.compile(r"<\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?>")
# "作词 : 周杰伦", "Composer：xxx" ... credit lines at the start of NetEase lyrics
_CREDIT = re.compile(r"^\s*[^\s:：]{1,12}(?:\s+[^\s:：]{1,12})?\s*[:：]\s*\S")
_INLINE_BRACKET = re.compile(r"^(.+?)\s+(?:『([^『』]+)』|「([^「」]+)」|【([^【】]+)】)\s*$")
_INLINE_SLASH = re.compile(r"^(.+?)\s+/\s+(.+?)\s*$")
_NON_ZH_SUNG = re.compile(r"[\u3040-\u30ff\uac00-\ud7afA-Za-z]")
_KANA_OR_HANGUL = re.compile(r"[\u3040-\u30ff\uac00-\ud7af]")
_HAN = re.compile(r"[\u4e00-\u9fff]")

Line = tuple[float, str]
Cue = tuple[float, float, str]


def _match_inline_bilingual(text: str) -> tuple[str, str] | None:
    if "\n" in text:
        return None
    m = _INLINE_BRACKET.match(text)
    if m:
        head = m.group(1).strip()
        tail = (m.group(2) or m.group(3) or m.group(4)).strip()
    else:
        m = _INLINE_SLASH.match(text)
        if not m:
            return None
        head = m.group(1).strip()
        tail = m.group(2).strip()
    if not head or not _NON_ZH_SUNG.search(head):
        return None
    if not _HAN.search(tail) or _KANA_OR_HANGUL.search(tail):
        return None
    return head, tail


def split_inline_bilingual(texts: list[str]) -> list[str]:
    """Split inline bilingual lines (e.g. '風に乗って聞こえる 『随风传来』') into two rows.

    Only triggers at song level when at least min(3, non_empty_count) and >=30% of
    non-empty single-line entries match, avoiding false positives on incidental quotes.
    """
    non_empty_single = sum(1 for t in texts if t.strip() and "\n" not in t)
    if non_empty_single == 0:
        return list(texts)
    parsed = [_match_inline_bilingual(t) for t in texts]
    match_count = sum(1 for p in parsed if p is not None)
    if match_count < min(3, non_empty_single) or match_count / non_empty_single < 0.3:
        return list(texts)
    return [f"{p[0]}\n{p[1]}" if p is not None else t for t, p in zip(texts, parsed, strict=True)]


def _seconds(m: str, s: str) -> float:
    return int(m) * 60 + float(s.replace(":", "."))


def parse_lrc(text: str, drop_credits: bool = True) -> list[Line]:
    """Return sorted (time, text) pairs. Empty texts are kept: they end the previous line."""
    offset_ms = 0
    lines: list[Line] = []
    for raw in text.splitlines():
        raw = raw.strip().lstrip("﻿")
        tag = _TAG.match(raw)
        if tag and not _TIME.match(raw):
            if tag.group(1).lower() == "offset":
                try:
                    offset_ms = int(tag.group(2).strip())
                except ValueError:
                    pass
            continue
        stamps = []
        pos = 0
        while (m := _TIME.match(raw, pos)) is not None:
            stamps.append(_seconds(m.group(1), m.group(2)))
            pos = m.end()
        if not stamps:
            continue
        body = _WORD_TIME.sub("", raw[pos:]).strip()
        lines.extend((t, body) for t in stamps)
    # [offset:+500] means "show lyrics 0.5 s earlier"
    lines = sorted(((max(0.0, t - offset_ms / 1000), body) for t, body in lines), key=lambda x: x[0])
    # merge consecutive entries at the same timestamp (e.g. bilingual original + translation)
    merged: list[Line] = []
    i = 0
    while i < len(lines):
        t0 = lines[i][0]
        parts: list[str] = []
        while i < len(lines) and lines[i][0] - t0 <= 1e-3 + 1e-9:
            b = lines[i][1]
            if b and b not in parts:
                parts.append(b)
            i += 1
        if (
            len(parts) == 2
            and _HAN.search(parts[0])
            and not _KANA_OR_HANGUL.search(parts[0])
            and _KANA_OR_HANGUL.search(parts[1])
        ):
            parts[0], parts[1] = parts[1], parts[0]
        merged.append((t0, "\n".join(parts)))
    lines = merged
    if drop_credits:
        while lines and (not lines[0][1] or all(_CREDIT.match(p) for p in lines[0][1].splitlines() if p)):
            lines.pop(0)
    if lines:
        bodies = split_inline_bilingual([body for _, body in lines])
        lines = [(t, body) for (t, _), body in zip(lines, bodies, strict=True)]
    return lines


def timed_line_count(text: str) -> int:
    return sum(1 for _, body in parse_lrc(text) if body)


def to_cues(lines: list[Line], clip_duration: float | None = None, offset: float = 0.0,
            last_hold: float = 5.0) -> list[Cue]:
    """Each line lasts until the next timestamp; the last one for `last_hold` seconds."""
    cues: list[Cue] = []
    for i, (t, body) in enumerate(lines):
        if not body:
            continue
        end = lines[i + 1][0] if i + 1 < len(lines) else t + last_hold
        start, end = t + offset, end + offset
        if clip_duration is not None:
            end = min(end, clip_duration)
            if start >= clip_duration:
                continue
        if end <= 0:
            continue
        start = max(0.0, start)
        if end > start:
            cues.append((start, end, body))
    return cues


def _srt_time(t: float) -> str:
    ms = round(t * 1000)
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def to_srt(cues: list[Cue]) -> str:
    blocks = [f"{n}\n{_srt_time(s)} --> {_srt_time(e)}\n{body}\n" for n, (s, e, body) in enumerate(cues, 1)]
    return "\n".join(blocks)


def lrc_to_srt(text: str, clip_duration: float | None = None, offset: float = 0.0) -> str:
    return to_srt(to_cues(parse_lrc(text), clip_duration, offset))
