"""Identify a clip with Shazam (ShazamIO)."""

from __future__ import annotations

import asyncio
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from . import media

# Shazam answers 429 when called too often. Space the calls out, retry a few times, and after a
# rate limit cool down once before giving up on the sample (shazamio's own default is 20 attempts
# up to 60 s apart, which can stall a run for many minutes).
MIN_INTERVAL = 6.0
RETRY_ATTEMPTS = 4
RATE_LIMIT_COOLDOWN = 30.0
_last_call = 0.0


@dataclass
class Match:
    title: str
    artist: str
    shazam_key: str = ""


def sample_starts(start: float, duration: float, length: float, positions=(0.30, 0.65)) -> list[float]:
    """Where to take the (at most two) samples inside [start, start+duration)."""
    if duration <= length:
        return [start]
    out = []
    for p in positions:
        s = start + min(max(0.0, duration * p - length / 2), duration - length)
        if not any(abs(s - o) < length for o in out):
            out.append(s)
    return out


def _shazam(language: str, country: str):
    from aiohttp_retry import ExponentialRetry
    from shazamio import HTTPClient, Shazam

    client = HTTPClient(retry_options=ExponentialRetry(
        attempts=RETRY_ATTEMPTS, start_timeout=2, max_timeout=20, statuses={429, 500, 502, 503, 504}))
    return Shazam(language=language, endpoint_country=country, http_client=client)


async def _throttle() -> None:
    global _last_call
    wait = _last_call + MIN_INTERVAL - time.monotonic()
    if wait > 0:
        await asyncio.sleep(wait)
    _last_call = time.monotonic()


async def _recognize(data: bytes, language: str, country: str) -> Match | None:
    await _throttle()
    shazam = _shazam(language, country)
    try:
        result = await shazam.recognize(data)
    finally:
        await shazam.http_client.close()
    track = (result or {}).get("track") or {}
    title = (track.get("title") or "").strip()
    if not title:
        return None
    return Match(title=title, artist=(track.get("subtitle") or "").strip(), shazam_key=str(track.get("key", "")))


ALT_LOCALES = (("ja-JP", "JP"), ("zh-TW", "TW"), ("en-US", "US"), ("ko-KR", "KR"))


async def _localized(key: str, locales) -> list[tuple[str, str]]:
    out = []
    for language, country in locales:
        await _throttle()
        shazam = _shazam(language, country)
        try:
            t = await shazam.track_about(int(key))
        except Exception:  # noqa: BLE001 - best effort
            continue
        finally:
            await shazam.http_client.close()
        title, artist = (t.get("title") or "").strip(), (t.get("subtitle") or "").strip()
        if title and (title, artist) not in out:
            out.append((title, artist))
    return out


def localized_names(match: Match, locales=ALT_LOCALES) -> list[tuple[str, str]]:
    """The same Shazam track in other languages: romanized 'Seigi' may be '正義' in ja-JP."""
    if not match.shazam_key.isdigit():
        return []
    names = asyncio.run(_localized(match.shazam_key, locales))
    return [n for n in names if n != (match.title, match.artist)]


def identify(src: Path, start: float, duration: float, *, length: float = 12.0,
             language: str = "zh-CN", country: str = "CN", log=print) -> Match | None:
    """Try up to two samples; stop at the first match."""
    with tempfile.TemporaryDirectory(prefix="songcut-shazam-") as tmp:
        for n, s in enumerate(sample_starts(start, duration, length), 1):
            wav = Path(tmp) / f"sample{n}.wav"
            media.extract_wav(src, wav, start=s, duration=length, rate=16000)
            match = None
            for attempt in range(2):
                try:
                    match = asyncio.run(_recognize(wav.read_bytes(), language, country))
                    break
                except Exception as exc:  # noqa: BLE001 - network errors, rate limits after retries
                    limited = "RateLimited" in type(exc).__name__ or "429" in str(exc)
                    log(f"    Shazam sample {n} @ {media.fmt_time(s)}: {type(exc).__name__}"
                        + (f", cooling down {RATE_LIMIT_COOLDOWN:g}s" if limited and attempt == 0 else ""))
                    if not limited or attempt:
                        break
                    time.sleep(RATE_LIMIT_COOLDOWN)
            if match:
                log(f"    Shazam sample {n} @ {media.fmt_time(s)}: {match.title} - {match.artist}")
                return match
            log(f"    Shazam sample {n} @ {media.fmt_time(s)}: no match")
    return None
