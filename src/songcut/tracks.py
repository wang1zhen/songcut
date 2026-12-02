"""tracks.csv: one row per clip."""

from __future__ import annotations

import csv
from dataclasses import asdict, dataclass, fields
from pathlib import Path

FILENAME = "tracks.csv"


@dataclass
class Track:
    index: int
    file: str
    start: float
    end: float
    duration: float
    title: str = ""
    artist: str = ""
    lyrics_source: str = "none"  # netease | lrclib | qq | manual | none
    track_id: str = ""
    offset: float = 0.0
    status: str = "none"  # aligned (auto-timed and verified) | draft (needs checking) | none (no lyrics)
    align: str = ""       # e.g. "OK 89%" or "CHECK 56% 7 flagged": see <clip>.review.txt
    language: str = ""    # language of the lyrics (= of the song): ja / zh / ko / en
    shazam: str = ""      # what Shazam answered in every locale, e.g. "zh-CN: … | ja-JP: … | en-US: …"


COLUMNS = [f.name for f in fields(Track)]


def write(path: Path, rows: list[Track]) -> None:
    tmp = path.with_suffix(".csv.tmp")
    with tmp.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        for r in rows:
            d = asdict(r)
            for k in ("start", "end", "duration", "offset"):
                d[k] = f"{d[k]:.3f}".rstrip("0").rstrip(".") if d[k] else "0"
            w.writerow(d)
    tmp.replace(path)


def read(path: Path) -> list[Track]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8-sig") as f:
        rows = []
        for d in csv.DictReader(f):
            rows.append(Track(
                index=int(d["index"]), file=d["file"], start=float(d["start"]), end=float(d["end"]),
                duration=float(d["duration"]), title=d.get("title", ""), artist=d.get("artist", ""),
                lyrics_source=d.get("lyrics_source", "none"), track_id=d.get("track_id", ""),
                offset=float(d.get("offset") or 0), status=d.get("status", "none"),
                align=d.get("align", ""), language=d.get("language", ""), shazam=d.get("shazam", ""),
            ))
        return rows
