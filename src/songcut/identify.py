"""Identify a clip with Shazam (ShazamIO), asking in several languages / regions."""

from __future__ import annotations

import asyncio
import tempfile
import time
from dataclasses import asdict, dataclass, field
from functools import partial
from pathlib import Path

from . import media

# Shazam answers 429 when called too often. Space the calls out, retry a few times, and after a
# rate limit cool down once before giving up on the sample (shazamio's own default is 20 attempts
# up to 60 s apart, which can stall a run for many minutes).
MIN_INTERVAL = 6.0
RETRY_ATTEMPTS = 4
RATE_LIMIT_COOLDOWN = 30.0
_last_call = 0.0

DEFAULT_LOCALES = "zh-CN:CN,ja-JP:JP,en-US:US"


@dataclass
class Name:
    locale: str           # e.g. ja-JP
    title: str
    artist: str
    key: str = ""         # Shazam track id
    via: str = "recognize"  # recognize | track_about (filled in from another locale's match)
    isrc: str = ""
    genre: str = ""
    url: str = ""


@dataclass
class Match:
    # Every answer, grouped by Shazam track (the track most locales agreed on first), each group in
    # --shazam-locales order. Locales normally agree; when they don't, all tracks are kept and the
    # lyrics decide (see key_for).
    names: list[Name] = field(default_factory=list)

    @property
    def title(self) -> str:
        return self.names[0].title

    @property
    def artist(self) -> str:
        return self.names[0].artist

    @property
    def shazam_key(self) -> str:
        return self.names[0].key

    def keys(self) -> list[str]:
        out: list[str] = []
        for n in self.names:
            if n.key not in out:
                out.append(n.key)
        return out

    def key_for(self, title: str, artist: str, transform=lambda t: t) -> str | None:
        """The track a (title, artist) name belongs to; `transform` is applied to the titles first."""
        return next((n.key for n in self.names if (transform(n.title), n.artist) == (title, artist)), None)

    def unique_names(self) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        for n in self.names:
            if (n.title, n.artist) not in out:
                out.append((n.title, n.artist))
        return out

    def name_for(self, language: str, key: str | None = None) -> Name | None:
        """The name in a lyric language: zh -> zh-CN/zh-TW, ja -> ja-JP, en -> en-US ..."""
        return next((n for n in self.names if n.locale.split("-")[0].lower() == language
                     and (key is None or n.key == key)), None)

    def summary(self) -> str:
        groups = []
        for key in self.keys():
            groups.append(" | ".join(f"{n.locale}: {n.title} / {n.artist}" for n in self.names if n.key == key))
        return " || ".join(groups)

    def to_json(self) -> list[dict]:
        return [asdict(n) for n in self.names]

    @classmethod
    def from_json(cls, data: list[dict]) -> Match:
        return cls([Name(**d) for d in data])


def parse_locales(text: str) -> list[tuple[str, str]]:
    """'zh-CN:CN,ja-JP:JP,en-US' -> [('zh-CN', 'CN'), ('ja-JP', 'JP'), ('en-US', 'US')]."""
    out = []
    for item in text.split(","):
        item = item.strip()
        if not item:
            continue
        language, _, country = item.partition(":")
        country = country or (language.split("-")[1] if "-" in language else "US")
        out.append((language, country.upper()))
    return out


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


def _name(track: dict, locale: str, via: str) -> Name | None:
    title = (track.get("title") or "").strip()
    url = str(track.get("url") or "")
    if not title or url.endswith("/notfound"):  # not available in this region: "Unavailable", no artist
        return None
    genres = track.get("genres") or {}
    return Name(locale=locale, title=title, artist=(track.get("subtitle") or "").strip(),
                key=str(track.get("key", "")), via=via, isrc=str(track.get("isrc") or ""),
                genre=str(genres.get("primary") or ""), url=url)


async def _recognize(data: bytes, language: str, country: str) -> Name | None:
    await _throttle()
    shazam = _shazam(language, country)
    try:
        result = await shazam.recognize(data)
    finally:
        await shazam.http_client.close()
    return _name((result or {}).get("track") or {}, language, "recognize")


async def _about(key: str, language: str, country: str) -> Name | None:
    await _throttle()
    shazam = _shazam(language, country)
    try:
        track = await shazam.track_about(int(key))
    finally:
        await shazam.http_client.close()
    return _name(track or {}, language, "track_about")


def _call(make, label: str, log):
    """Run one Shazam request; after a rate limit, cool down once and retry."""
    for attempt in range(2):
        try:
            return asyncio.run(make())
        except Exception as exc:  # noqa: BLE001 - network errors, rate limits after retries
            limited = "RateLimited" in type(exc).__name__ or "429" in str(exc)
            log(f"    {label}: {type(exc).__name__}"
                + (f", cooling down {RATE_LIMIT_COOLDOWN:g}s" if limited and attempt == 0 else ""))
            if not limited or attempt:
                return None
            time.sleep(RATE_LIMIT_COOLDOWN)
    return None


def group_names(found: list[Name], locales: list[str]) -> list[Name]:
    """Group the answers by track, the track recognised in most locales first (ties: locale order)."""
    order = {lang: i for i, lang in enumerate(locales)}
    found = sorted(found, key=lambda n: order.get(n.locale, len(order)))
    votes: dict[str, int] = {}
    for n in found:
        votes[n.key] = votes.get(n.key, 0) + (n.via == "recognize")
    keys = sorted(votes, key=lambda k: -votes[k])  # stable: first recognised wins a tie
    return [n for k in keys for n in found if n.key == k]


def identify(src: Path, start: float, duration: float, *, locales: list[tuple[str, str]] | None = None,
             length: float = 12.0, log=print) -> Match | None:
    """Ask Shazam about up to two samples, each in every locale; stop after the first sample that
    matched anywhere. For every track recognised, the locales that did not name it are filled in
    from its key, so each track has a name in every locale."""
    locales = locales or parse_locales(DEFAULT_LOCALES)
    with tempfile.TemporaryDirectory(prefix="songcut-shazam-") as tmp:
        for n, s in enumerate(sample_starts(start, duration, length), 1):
            wav = Path(tmp) / f"sample{n}.wav"
            media.extract_wav(src, wav, start=s, duration=length, rate=16000)
            data = wav.read_bytes()
            found: list[Name] = []
            for language, country in locales:
                label = f"Shazam sample {n} @ {media.fmt_time(s)} [{language}]"
                name = _call(partial(_recognize, data, language, country), label, log)
                if name:
                    found.append(name)
                    log(f"    {label}: {name.title} - {name.artist}")
                else:
                    log(f"    {label}: no match")
            if not found:
                continue
            for key in dict.fromkeys(f.key for f in found):
                have = {f.locale for f in found if f.key == key}
                for language, country in locales:
                    if language not in have and key.isdigit():
                        label = f"Shazam track {key} [{language}]"
                        name = _call(partial(_about, key, language, country), label, log)
                        if name:
                            found.append(name)
                            log(f"    {label}: {name.title} - {name.artist}")
            return Match(group_names(found, [lang for lang, _ in locales]))
    return None
