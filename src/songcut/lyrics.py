"""Find a timed LRC for (title, artist) via lyricbridge (NetEase, QQ, Kugou, Migu, Kuwo, ...) and LRCLIB."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import unicodedata
import urllib.parse
import urllib.request
from dataclasses import dataclass

from .subtitles import parse_lrc, timed_line_count

USER_AGENT = "songcut/0.1 (+https://github.com/wang1zhen/songcut)"
MIN_TIMED_LINES = 3
DEFAULT_SOURCES = ("netease", "lrclib", "qq", "kugou", "migu", "kuwo")


@dataclass
class Candidate:
    source: str
    track_id: str
    title: str
    artists: list[str]
    duration: float  # seconds, 0 if unknown
    lrc: str | None = None  # LRCLIB returns the lyrics with the search result


@dataclass
class Found:
    source: str
    track_id: str
    title: str
    artists: list[str]
    lrc: str
    language: str = ""      # ja / zh / ko / en, from the lyric text (see lyric_language)
    exact: bool = False     # the title equals the one searched for (no "(Live)" etc.)
    duration: float = 0.0
    query: tuple[str, str] = ("", "")


# --- text matching -----------------------------------------------------------------------------

def _to_simplified(s: str) -> str:
    try:
        from zhconv import convert
    except ImportError:  # pragma: no cover
        return s
    return convert(s, "zh-hans")


def norm(s: str) -> str:
    """Full/half width, case, punctuation, spaces and Traditional/Simplified differences removed."""
    s = _to_simplified(unicodedata.normalize("NFKC", s)).casefold()
    return "".join(c for c in s if unicodedata.category(c)[0] not in "PSZC")


_PAREN = re.compile(r"\s*[(\[（【「『][^()\[\]（）【】「」『』]*[)\]）】」』]\s*")
_DASH_SUFFIX = re.compile(r"\s+[-–—]\s+.*$")


def title_keys(title: str) -> set[str]:
    """'晴天 (Live)' -> {'晴天live', '晴天'}; 'Song - Remastered 2011' -> {..., 'song'}."""
    keys = {norm(title)}
    bare = _DASH_SUFFIX.sub("", _PAREN.sub(" ", title)).strip()
    if bare:
        keys.add(norm(bare))
    return {k for k in keys if k}


_ARTIST_SPLIT = re.compile(r"\s*(?:&|,|，|、|/|;|；|\bfeat\.?|\bft\.?|\bwith\b|\s[x×]\s|\+)\s*", re.IGNORECASE)


def artist_tokens(artists: str | list[str]) -> set[str]:
    if isinstance(artists, str):
        artists = [artists]
    out = set()
    for a in artists:
        for part in _ARTIST_SPLIT.split(a or ""):
            k = norm(part)
            if k:
                out.add(k)
    return out


_BACKING = re.compile(
    r"\s*[(\[（【]\s*[^()\[\]（）【】]*?(?:instrumental|inst\.?|off[ -]?vocal|karaoke|backing track|カラオケ|"
    r"オフボーカル|伴奏|纯音乐|純音楽)[^()\[\]（）【】]*[)\]）】]\s*|\s+-\s+(?:instrumental|off vocal|karaoke)\s*$",
    re.IGNORECASE)


def is_backing_track(title: str) -> bool:
    """Shazam recognised the instrumental / karaoke version: someone is probably singing over it."""
    return bool(_BACKING.search(title))


def strip_backing(title: str) -> str:
    """'ホンノタビビト(Instrumental) - Hon no tabibito(Instrumental)' -> 'ホンノタビビト - Hon no tabibito'."""
    return _BACKING.sub(" ", title).strip() or title


def drop_romanization(title: str) -> str:
    """Shazam writes some titles as 'ホンノタビビト - Hon no tabibito': keep the original-script part."""
    head, sep, tail = title.partition(" - ")
    if sep and not head.isascii() and tail.isascii():
        return head.strip()
    return title


def is_romanized(lrc: str) -> bool:
    """True when the lyric text is (almost) all ASCII letters, e.g. a romaji transcription."""
    text = re.sub(r"\[[^\]]*\]", "", lrc)
    letters = [c for c in text if c.isalpha()]
    return bool(letters) and sum(c.isascii() for c in letters) / len(letters) > 0.95


def title_matches(query: str, candidate: str) -> bool:
    return bool(title_keys(query) & title_keys(candidate))


def artist_matches(query: str | list[str], candidate: list[str]) -> bool:
    q, c = artist_tokens(query), artist_tokens(candidate)
    if not q or not c:
        return False
    return any(a == b or (min(len(a), len(b)) >= 2 and (a in b or b in a)) for a in q for b in c)


def rank(cands: list[Candidate], title: str, artist: str, clip_duration: float | None) -> list[Candidate]:
    """Keep candidates whose title AND artist match; closest duration first."""
    ok = [c for c in cands if title_matches(title, c.title) and artist_matches(artist, c.artists)]
    if clip_duration:
        ok.sort(key=lambda c: abs(c.duration - clip_duration) if c.duration else 1e9)
    seen, out = set(), []
    for c in ok:
        if (c.source, c.track_id) not in seen:
            seen.add((c.source, c.track_id))
            out.append(c)
    return out


# --- HTTP / lyricbridge --------------------------------------------------------------------------

def _http_json(url: str, params: dict, *, referer: str | None = None, method: str = "GET"):
    query = urllib.parse.urlencode(params)
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if referer:
        headers["Referer"] = referer
        headers["User-Agent"] = "Mozilla/5.0 (X11; Linux x86_64) " + USER_AGENT
    if method == "GET":
        req = urllib.request.Request(f"{url}?{query}", headers=headers)
    else:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        req = urllib.request.Request(url, data=query.encode(), headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.load(resp)


def _lyricbridge(*args: str) -> subprocess.CompletedProcess:
    exe = os.environ.get("LYRICBRIDGE", "lyricbridge")
    if not shutil.which(exe):
        raise FileNotFoundError(f"{exe} not found (set $LYRICBRIDGE)")
    env = dict(os.environ)
    cookie = env.get("LYRICBRIDGE_COOKIE_NETEASE", "").strip()
    if cookie and "=" not in cookie:  # just the MUSIC_U value, as copied from the browser
        env["LYRICBRIDGE_COOKIE_NETEASE"] = f"MUSIC_U={cookie}"
    return subprocess.run([exe, "-q", *args], check=False, capture_output=True, text=True, timeout=60, env=env)


def lyricbridge_search(provider: str, keyword: str, limit: int = 20) -> list[Candidate]:
    p = _lyricbridge("search", keyword, "-s", provider, "-t", "song", "-n", str(limit), "--json")
    if p.returncode not in (0, 1):
        raise RuntimeError(f"lyricbridge search exit {p.returncode}: {p.stderr.strip()}")
    stdout = (p.stdout or "").strip()
    if not stdout:
        return []
    out = []
    for group in json.loads(stdout):
        group_provider = group.get("provider") or provider
        for it in group.get("items", []):
            if it.get("kind") == "song":
                out.append(Candidate(group_provider, str(it["display_id"]), it.get("title", ""),
                                     list(it.get("artists") or []), (it.get("duration_ms") or 0) / 1000))
    return out


def lyricbridge_lrc(provider: str | None, track_id: str) -> str:
    args = ["get", track_id]
    if provider:
        args += ["-s", provider]
    args += ["--stdout", "--types", "origin", "--format", "lrc", "--verbatim", "off"]
    p = _lyricbridge(*args)
    if p.returncode != 0:
        raise RuntimeError(f"lyricbridge get exit {p.returncode}: {p.stderr.strip()}")
    return p.stdout


def netease_public_search(keyword: str, limit: int = 30) -> list[Candidate]:
    """Anonymous NetEase fallback search when lyricbridge NetEase search fails."""
    data = _http_json("https://music.163.com/api/cloudsearch/pc",
                      {"s": keyword, "type": 1, "limit": limit, "offset": 0},
                      referer="https://music.163.com/", method="POST")
    songs = ((data or {}).get("result") or {}).get("songs") or []
    return [Candidate("netease", str(s["id"]), s.get("name", ""), [a.get("name", "") for a in s.get("ar") or []],
                      (s.get("dt") or 0) / 1000) for s in songs]


def lrclib_candidates(title: str, artist: str, log=print) -> list[Candidate]:
    out: list[Candidate] = []
    for params in ({"track_name": title, "artist_name": artist}, {"q": f"{title} {artist}"}):
        try:
            rows = _http_json("https://lrclib.net/api/search", params)
        except Exception as exc:
            log(f"    LRCLIB search failed: {exc}")
            continue
        for r in rows or []:
            if r.get("syncedLyrics"):
                out.append(Candidate("lrclib", str(r["id"]), r.get("trackName", ""), [r.get("artistName", "")],
                                     float(r.get("duration") or 0), lrc=r["syncedLyrics"]))
        if out:
            break
    return out


_LRC_TAG = re.compile(r"\[[^\]]*\]|<[^>]*>")


def lyric_language(lrc: str) -> str:
    """Language of the lyric text, by the share of lines in each script (credit lines such as
    "作词 : Ed Sheeran" are skipped): kana -> ja, hangul -> ko, Han -> zh, otherwise Latin -> en.
    Romanized Japanese therefore counts as en, which is what lets choose_lyrics() skip it."""
    lines = [b for _, b in parse_lrc(lrc) if b] or [_LRC_TAG.sub("", x).strip() for x in lrc.splitlines()]
    lines = [x for x in lines if x]
    if not lines:
        return ""

    def share(pattern: str) -> float:
        return sum(bool(re.search(pattern, x)) for x in lines) / len(lines)

    if share(r"[\u3040-\u30ff]") >= 0.2:
        return "ja"
    if share(r"[\uac00-\ud7af]") >= 0.2:
        return "ko"
    if share(r"[\u4e00-\u9fff]") >= 0.3:
        return "zh"
    if share(r"[A-Za-z]") > 0:
        return "en"
    return ""


def search_title(title: str) -> str:
    """The title to search for: the sung version, not the karaoke track Shazam heard."""
    return drop_romanization(strip_backing(title))


_quiet_sources: set[str] = set()


def _lyricbridge_query(source: str, keyword: str, log=print) -> list[Candidate] | None:
    try:
        return lyricbridge_search(source, keyword)
    except Exception as exc:
        msg = str(exc).splitlines()[0][:120]
        if source == "netease":
            if "netease_fallback" not in _quiet_sources:
                _quiet_sources.add("netease_fallback")
                log(f"    lyricbridge NetEase search failed ({msg}); "
                    f"falling back to NetEase public search (further fallbacks not shown)")
            try:
                return netease_public_search(keyword)
            except Exception as exc2:
                log(f"    NetEase public search failed: {exc2}")
                return None
        if "exit 3:" in msg or "登录" in msg or "login" in msg.lower():
            if source not in _quiet_sources:
                _quiet_sources.add(source)
                log(f"    {source}: search needs a login cookie, results will be patchy "
                    f"(further failures not shown): {msg}")
        else:
            log(f"    {source}: search failed: {msg}")
        return None


def search_source(source: str, title: str, artist: str, clip_duration: float | None,
                  max_tries: int = 3, log=print) -> Found | None:
    """Best timed lyrics for one (title, artist) on one source."""
    title = search_title(title)
    if source == "lrclib":
        cands = lrclib_candidates(title, artist, log)
        ranked = rank(cands, title, artist, clip_duration)
    else:
        primary = f"{title} {artist}".strip()
        cands = _lyricbridge_query(source, primary, log)
        if cands is None:
            return None
        ranked = rank(cands, title, artist, clip_duration)
        if not ranked and artist.strip() and title != primary:
            extra = _lyricbridge_query(source, title, log)
            if extra:
                cands = cands + extra
                ranked = rank(cands, title, artist, clip_duration)
    # Prefer the plain title over arrangements such as "(Twin Piano Live Version)" (their timing
    # differs), then the original script over romanized uploads, which LRCLIB often has too.
    # Stable sort, so the duration order is kept within each group.
    ranked.sort(key=lambda c: (norm(c.title) != norm(title), c.lrc is not None and is_romanized(c.lrc)))
    log(f"    {source} \"{title} / {artist}\": {len(cands)} results, {len(ranked)} match title + artist")
    for c in ranked[:max_tries]:
        try:
            lrc = c.lrc if c.lrc is not None else lyricbridge_lrc(c.source, c.track_id)
        except Exception as exc:
            log(f"    {source} {c.track_id}: {exc}")
            continue
        if timed_line_count(lrc) >= MIN_TIMED_LINES:
            return Found(c.source, c.track_id, c.title, c.artists, lrc, lyric_language(lrc),
                         norm(c.title) == norm(title), c.duration, (title, artist))
    return None


def collect_lyrics(names: list[tuple[str, str]], clip_duration: float | None, sources=DEFAULT_SOURCES,
                   log=print) -> list[Found]:
    """Timed lyrics for every name (e.g. the zh-CN, ja-JP and en-US titles Shazam gave) on every source."""
    found: list[Found] = []
    seen: set[tuple[str, str]] = set()
    for source in sources:
        for title, artist in names:
            f = search_source(source, title, artist, clip_duration, log=log)
            if f and (f.source, f.track_id) not in seen:
                seen.add((f.source, f.track_id))
                found.append(f)
                log(f"      -> {f.source} {f.track_id} {f.title} - {' / '.join(f.artists)} "
                    f"[{f.language or '?'}{', exact' if f.exact else ''}]")
    return found


LANGUAGE_PRIORITY = ("ja", "zh", "ko", "en")  # breaks ties: a script specific to one language wins


def choose_lyrics(found: list[Found], clip_duration: float | None = None,
                  sources=DEFAULT_SOURCES) -> Found | None:
    """The song's language is the one most of the lyric candidates are written in; keep only lyrics in
    that language (a Chinese song gets Chinese lyrics, a Japanese song Japanese ones, not a romanized
    or translated upload), then prefer an exact title, the earlier source and the closest duration."""
    langs = [f.language for f in found if f.language]
    if not langs:
        return None
    counts = {lang: langs.count(lang) for lang in set(langs)}
    language = max(counts, key=lambda lang: (counts[lang], -LANGUAGE_PRIORITY.index(lang)
                                              if lang in LANGUAGE_PRIORITY else -99))
    pool = [f for f in found if f.language == language]
    order = {s: i for i, s in enumerate(sources)}
    pool.sort(key=lambda f: (not f.exact, order.get(f.source, 99),
                             abs(f.duration - clip_duration) if clip_duration and f.duration else 1e9))
    return pool[0]


def find_lyrics(names: list[tuple[str, str]] | tuple[str, str], clip_duration: float | None,
                sources=DEFAULT_SOURCES, log=print) -> Found | None:
    if isinstance(names, tuple):
        names = [names]
    found = choose_lyrics(collect_lyrics(names, clip_duration, sources, log), clip_duration, sources)
    if found:
        log(f"    lyrics: {found.source} {found.track_id} {found.title} - {' / '.join(found.artists)} "
            f"[{found.language}] ({found.duration:.0f}s)")
    return found
