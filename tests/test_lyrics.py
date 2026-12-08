import json
import subprocess

import pytest

from songcut import cli, lyrics
from songcut.lyrics import Candidate, artist_matches, norm, rank, title_matches


def test_norm_width_case_punct():
    assert norm("ＡＢＣ！ Hello，World") == norm("abc! hello, world") == "abchelloworld"
    assert norm("晴天（Live）") == norm("晴天 (live)")


def test_norm_traditional_simplified():
    assert norm("周杰倫") == norm("周杰伦")


def test_title_variants():
    assert title_matches("晴天", "晴天 (Live)")
    assert title_matches("Yesterday - Remastered 2009", "Yesterday")
    assert not title_matches("晴天", "雨天")


def test_artist_variants():
    assert artist_matches("Jay Chou & 蔡依林", ["蔡依林"])
    assert artist_matches("周杰倫", ["周杰伦"])
    assert artist_matches("A feat. B", ["B"])
    assert not artist_matches("周杰伦", ["RyaVocal"])


def test_rank_filters_and_sorts_by_duration():
    cands = [
        Candidate("netease", "1", "晴天 (原唱 周杰伦)", ["RyaVocal"], 270),
        Candidate("netease", "2", "晴天", ["周杰伦"], 269),
        Candidate("netease", "3", "晴天 (Live)", ["周杰伦"], 300),
        Candidate("netease", "4", "晴天", ["周杰伦"], 200),
    ]
    assert [c.track_id for c in rank(cands, "晴天", "周杰倫", clip_duration=295)] == ["3", "2", "4"]


def test_backing_track_titles():
    from songcut.lyrics import drop_romanization, is_backing_track, strip_backing

    t = "ホンノタビビト(Instrumental) - Hon no tabibito(Instrumental)"
    assert is_backing_track(t) and drop_romanization(strip_backing(t)) == "ホンノタビビト"
    assert strip_backing("晴天 (伴奏)") == "晴天" and strip_backing("Song (Off Vocal)") == "Song"
    assert not is_backing_track("孤独月 (with senya)")
    assert drop_romanization("Seigi - Remastered") == "Seigi - Remastered"


def test_original_script_preferred_over_romaji():
    from songcut.lyrics import is_romanized

    assert is_romanized("[00:01.00]Toraianguru na en ni hitattemo")
    assert not is_romanized("[00:01.00]トライアングルな縁に浸っても")
    assert not is_romanized("[00:01.00]")


def test_lyric_language():
    from songcut.lyrics import lyric_language

    assert lyric_language("[00:01.00]トライアングルな縁に浸っても") == "ja"
    assert lyric_language("[00:01.00]刮风这天 我试过握着你手") == "zh"
    assert lyric_language("[00:01.00]Toraianguru na en ni hitattemo") == "en"
    assert lyric_language("[ti:x]\n[00:01.00]사랑해") == "ko"
    english = "[00:00.00]作词 : Ed Sheeran\n[00:01.00]作曲 : Ed Sheeran\n" + "".join(
        f"[00:{10 + i}.00]The club isn't the best place to find a lover\n" for i in range(8))
    assert lyric_language(english) == "en"


def test_choose_lyrics_keeps_the_songs_language():
    from songcut.lyrics import Found, choose_lyrics

    def f(src, tid, lang, exact=True, dur=268.0):
        return Found(src, tid, "t", ["a"], "", lang, exact, dur)

    # Japanese song: romaji (en) upload on LRCLIB, Japanese on NetEase and QQ -> Japanese wins
    pick = choose_lyrics([f("lrclib", "1", "en"), f("netease", "2", "ja"), f("qq", "3", "ja")], 268)
    assert pick.track_id == "2"
    # within the language: exact title beats an arrangement even from a later source
    pick = choose_lyrics([f("netease", "4", "ja", exact=False), f("lrclib", "5", "ja")], 268)
    assert pick.track_id == "5"
    # a tie between one Japanese and one romanized candidate goes to Japanese
    assert choose_lyrics([f("lrclib", "6", "en"), f("qq", "7", "ja")]).track_id == "7"
    # an English song stays English
    assert choose_lyrics([f("lrclib", "8", "en"), f("netease", "9", "en")]).track_id == "9"
    assert choose_lyrics([]) is None


def test_parse_locales():
    from songcut.identify import parse_locales

    assert parse_locales("zh-CN:CN,ja-JP:JP,en-US") == [("zh-CN", "CN"), ("ja-JP", "JP"), ("en-US", "US")]


def test_locales_that_disagree_keep_every_track():
    from songcut.identify import Match, Name, _name, group_names
    from songcut.lyrics import search_title

    found = [Name("zh-CN", "Bokura No Kioku Wo Sarawanaide", "rinri", "1"),
             Name("ja-JP", "Khairi", "Sadiq Saleh", "2"), Name("en-US", "Khairi", "Sadiq Saleh", "2"),
             Name("ja-JP", "僕らの記憶を掠わないで", "rinri", "1", via="track_about"),
             Name("zh-CN", "Khairi", "Sadiq Saleh", "2", via="track_about")]
    m = Match(group_names(found, ["zh-CN", "ja-JP", "en-US"]))
    assert m.keys() == ["2", "1"] and m.shazam_key == "2"  # two locales recognised track 2
    # the lyrics were found under track 1's name, so the clip is named after track 1
    key = m.key_for("Bokura No Kioku Wo Sarawanaide", "rinri", transform=search_title)
    assert key == "1" and m.name_for("ja", key).title == "僕らの記憶を掠わないで"
    assert " || " in m.summary()
    assert _name({"title": "Unavailable", "url": "https://www.shazam.com/notfound"}, "zh-CN", "x") is None


SAMPLE_LRC = "[00:01.00]刮风这天 我试过握着你手\n[00:05.00]但偏偏 雨渐渐\n[00:10.00]大到我看你不见\n"


def _cp(returncode: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(["lyricbridge"], returncode, stdout, stderr)


def test_lyricbridge_search_parses_json_and_group_provider(monkeypatch):
    payload = [
        {
            "provider": "kugou",
            "kind": "song",
            "items": [
                {"kind": "song", "display_id": "abc123", "title": "晴天", "artists": ["周杰伦"], "duration_ms": 269000},
                {"kind": "album", "display_id": "alb1", "title": "叶惠美", "artists": ["周杰伦"], "duration_ms": 0},
            ],
        },
        {
            "kind": "song",
            "items": [
                {"kind": "song", "display_id": "m1", "title": "晴天", "artists": ["周杰伦"], "duration_ms": 0},
            ],
        },
    ]
    monkeypatch.setattr(lyrics, "_lyricbridge", lambda *args: _cp(0, json.dumps(payload)))

    cands = lyrics.lyricbridge_search("all", "晴天")
    assert len(cands) == 2
    assert cands[0] == Candidate("kugou", "abc123", "晴天", ["周杰伦"], 269.0)
    assert cands[1] == Candidate("all", "m1", "晴天", ["周杰伦"], 0.0)


def test_lyricbridge_search_exit_codes(monkeypatch):
    # Exit 1 with empty/whitespace stdout -> empty list
    monkeypatch.setattr(lyrics, "_lyricbridge", lambda *args: _cp(1, "   \n", "no results"))
    assert lyrics.lyricbridge_search("kugou", "unknown") == []

    # Exit 1 with partial JSON stdout -> parses returned items
    partial = [{"provider": "migu", "items": [{"kind": "song", "display_id": "42", "title": "T", "artists": ["A"]}]}]
    monkeypatch.setattr(lyrics, "_lyricbridge", lambda *args: _cp(1, json.dumps(partial), "partial"))
    cands = lyrics.lyricbridge_search("all", "T")
    assert [(c.source, c.track_id) for c in cands] == [("migu", "42")]

    # Exit 3 (need login) and exit 4 (network/rate-limit) -> RuntimeError
    for code, err in ((3, "need login"), (4, "rate limited")):
        monkeypatch.setattr(lyrics, "_lyricbridge", lambda *args, c=code, e=err: _cp(c, "", e))
        with pytest.raises(RuntimeError, match=f"exit {code}: {err}"):
            lyrics.lyricbridge_search("qq", "晴天")


def test_lyricbridge_lrc_with_and_without_provider(monkeypatch):
    calls: list[tuple[str, ...]] = []

    def fake_lb(*args: str):
        calls.append(args)
        return _cp(0, SAMPLE_LRC)

    monkeypatch.setattr(lyrics, "_lyricbridge", fake_lb)

    assert lyrics.lyricbridge_lrc("kugou", "hash1") == SAMPLE_LRC
    assert calls[-1] == ("get", "hash1", "-s", "kugou", "--stdout", "--types", "origin", "--format", "lrc",
                         "--verbatim", "off")

    assert lyrics.lyricbridge_lrc(None, "https://music.163.com/song?id=186016") == SAMPLE_LRC
    assert "-s" not in calls[-1]
    assert calls[-1][:2] == ("get", "https://music.163.com/song?id=186016")


@pytest.mark.parametrize("source", ["netease", "kugou"])
def test_search_source_skips_bare_title_when_first_query_matches(monkeypatch, source):
    queries: list[str] = []

    def fake_search(provider: str, keyword: str, limit: int = 20):
        queries.append(keyword)
        return [Candidate(provider, "100", "晴天", ["周杰伦"], 269.0)]

    monkeypatch.setattr(lyrics, "_quiet_sources", set())
    monkeypatch.setattr(lyrics, "lyricbridge_search", fake_search)
    monkeypatch.setattr(lyrics, "lyricbridge_lrc", lambda p, tid: SAMPLE_LRC)

    found = lyrics.search_source(source, "晴天", "周杰伦", 270.0, log=lambda _: None)
    assert found is not None and found.source == source and found.track_id == "100"
    assert queries == ["晴天 周杰伦"]


@pytest.mark.parametrize("source", ["netease", "kugou"])
def test_search_source_retries_bare_title_when_first_query_unmatched(monkeypatch, source):
    queries: list[str] = []

    def fake_search(provider: str, keyword: str, limit: int = 20):
        queries.append(keyword)
        if keyword == "晴天 周杰伦":
            return [Candidate(provider, "wrong", "雨天", ["周杰伦"], 269.0)]
        return [Candidate(provider, "200", "晴天", ["周杰伦"], 269.0)]

    monkeypatch.setattr(lyrics, "_quiet_sources", set())
    monkeypatch.setattr(lyrics, "lyricbridge_search", fake_search)
    monkeypatch.setattr(lyrics, "lyricbridge_lrc", lambda p, tid: SAMPLE_LRC)

    found = lyrics.search_source(source, "晴天", "周杰伦", 270.0, log=lambda _: None)
    assert found is not None and found.track_id == "200"
    assert queries == ["晴天 周杰伦", "晴天"]


def test_search_source_netease_transient_fallback_not_sticky(monkeypatch):
    lb_calls = 0
    pub_calls = 0
    logs: list[str] = []

    def fake_lb_search(provider: str, keyword: str, limit: int = 20):
        nonlocal lb_calls
        lb_calls += 1
        if lb_calls == 1:
            raise RuntimeError("lyricbridge search exit 4: temporary network error")
        return [Candidate("netease", "2", "晴天", ["周杰伦"], 269.0)]

    def fake_pub_search(keyword: str, limit: int = 30):
        nonlocal pub_calls
        pub_calls += 1
        return [Candidate("netease", "1", "晴天", ["周杰伦"], 269.0)]

    monkeypatch.setattr(lyrics, "_quiet_sources", set())
    monkeypatch.setattr(lyrics, "lyricbridge_search", fake_lb_search)
    monkeypatch.setattr(lyrics, "netease_public_search", fake_pub_search)
    monkeypatch.setattr(lyrics, "lyricbridge_lrc", lambda p, tid: SAMPLE_LRC)

    # First call hits transient error -> falls back to public search
    f1 = lyrics.search_source("netease", "晴天", "周杰伦", 269.0, log=logs.append)
    assert f1 is not None and f1.track_id == "1"
    assert lb_calls == 1 and pub_calls == 1
    assert any("falling back to NetEase public search" in m for m in logs)

    # Second call uses lyricbridge again (no sticky latch)
    f2 = lyrics.search_source("netease", "晴天", "周杰伦", 269.0, log=logs.append)
    assert f2 is not None and f2.track_id == "2"
    assert lb_calls == 2 and pub_calls == 1


def test_search_source_exit_3_login_logged_once(monkeypatch):
    logs: list[str] = []
    monkeypatch.setattr(lyrics, "_quiet_sources", set())
    monkeypatch.setattr(
        lyrics,
        "lyricbridge_search",
        lambda provider, keyword, limit=20: (_ for _ in ()).throw(RuntimeError("lyricbridge search exit 3: auth")),
    )

    assert lyrics.search_source("qq", "晴天", "周杰伦", 269.0, log=logs.append) is None
    assert lyrics.search_source("qq", "晴天", "周杰伦", 269.0, log=logs.append) is None
    assert sum("needs a login cookie" in m for m in logs) == 1


def test_search_source_duration_zero_candidates(monkeypatch):
    monkeypatch.setattr(lyrics, "_quiet_sources", set())
    monkeypatch.setattr(
        lyrics,
        "lyricbridge_search",
        lambda provider, keyword, limit=20: [Candidate(provider, "migu1", "晴天", ["周杰伦"], 0.0)],
    )
    monkeypatch.setattr(lyrics, "lyricbridge_lrc", lambda p, tid: SAMPLE_LRC)

    found = lyrics.search_source("migu", "晴天", "周杰伦", 269.0, log=lambda _: None)
    assert found is not None and found.source == "migu" and found.track_id == "migu1" and found.duration == 0.0


def test_cli_parser_defaults_and_track_url_args():
    parser = cli.build_parser()
    expected_sources = ",".join(lyrics.DEFAULT_SOURCES)
    assert expected_sources == "netease,lrclib,qq,kugou,migu,kuwo"

    run_args = parser.parse_args(["run", "stream.mp4"])
    assert run_args.sources == expected_sources

    ly_default = parser.parse_args(["lyrics", "clip.mp4"])
    assert ly_default.sources == expected_sources

    ly_track = parser.parse_args(["lyrics", "clip.mp4", "--track", "kugou:abc123"])
    assert ly_track.track == "kugou:abc123" and ly_track.url is None

    ly_url = parser.parse_args(["lyrics", "clip.mp4", "--url", "https://music.163.com/song?id=186016"])
    assert ly_url.url == "https://music.163.com/song?id=186016" and ly_url.track is None

    with pytest.raises(SystemExit):
        parser.parse_args(["lyrics", "clip.mp4", "--track", "kugou:1", "--url", "https://example.com/1"])


def test_cmd_lyrics_track_url_and_language_update(monkeypatch, tmp_path):
    from songcut import media, tracks

    clip = tmp_path / "01_test.mp4"
    clip.write_bytes(b"")
    tracks.write(tmp_path / tracks.FILENAME, [tracks.Track(1, clip.name, 0.0, 100.0, 100.0, "晴天", "周杰伦")])

    lrc_calls: list[tuple[str | None, str]] = []

    def fake_lrc(provider: str | None, track_id: str) -> str:
        lrc_calls.append((provider, track_id))
        return SAMPLE_LRC

    monkeypatch.setattr(media, "probe", lambda p: (100.0, True))
    monkeypatch.setattr(lyrics, "lyricbridge_lrc", fake_lrc)

    # Valid --track
    args = cli.build_parser().parse_args(["lyrics", str(clip), "--track", "Kugou:abc:def", "--no-align"])
    assert cli.cmd_lyrics(args) == 0
    assert lrc_calls[-1] == ("kugou", "abc:def")
    row = tracks.read(tmp_path / tracks.FILENAME)[0]
    assert row.lyrics_source == "kugou" and row.track_id == "abc:def" and row.language == "zh"

    # Valid --url
    url = "https://music.163.com/song?id=186016"
    args = cli.build_parser().parse_args(["lyrics", str(clip), "--url", url, "--no-align"])
    assert cli.cmd_lyrics(args) == 0
    assert lrc_calls[-1] == (None, url)
    row = tracks.read(tmp_path / tracks.FILENAME)[0]
    assert row.lyrics_source == "url" and row.track_id == url and row.language == "zh"

    # Invalid --track
    for bad in ("kugou", ":id", "kugou:"):
        args = cli.build_parser().parse_args(["lyrics", str(clip), "--track", bad, "--no-align"])
        with pytest.raises(SystemExit, match="invalid --track"):
            cli.cmd_lyrics(args)


def test_cmd_lyrics_renames_clip_sidecars_and_tracks(monkeypatch, tmp_path):
    from songcut import media, tracks

    clip = tmp_path / "06_unknown.mp4"
    clip.write_bytes(b"video")
    old_lrc = clip.with_suffix(".lrc")
    old_lrc.write_text("[00:01.00]old\n", encoding="utf-8")
    old_burned = tmp_path / "06_unknown_burned.mp4"
    old_burned.write_bytes(b"burned")
    shazam_dir = tmp_path / ".songcut"
    shazam_dir.mkdir()
    shazam_path = shazam_dir / "shazam.json"
    shazam_path.write_text(json.dumps({clip.name: {"names": []}}), encoding="utf-8")
    tracks.write(tmp_path / tracks.FILENAME, [tracks.Track(6, clip.name, 0.0, 100.0, 100.0, "", "")])

    found = lyrics.Found(
        "netease", "42", "White Album live at campus fes", ["小木曽 雪菜"], SAMPLE_LRC, "zh", True, 100.0
    )
    monkeypatch.setattr(media, "probe", lambda p: (100.0, True))
    monkeypatch.setattr(lyrics, "find_lyrics", lambda names, dur, srcs, log=None: found)

    args = cli.build_parser().parse_args([
        "lyrics", str(clip),
        "--title", "White Album live at campus fes",
        "--artist", "小木曽 雪菜",
        "--no-align",
    ])
    assert cli.cmd_lyrics(args) == 0

    expected_stem = "06_White Album live at campus fes-小木曽 雪菜"
    new_clip = tmp_path / f"{expected_stem}.mp4"
    assert new_clip.exists() and not clip.exists()
    assert new_clip.read_bytes() == b"video"
    assert (tmp_path / f"{expected_stem}.lrc").exists() and not old_lrc.exists()
    assert (tmp_path / f"{expected_stem}.srt").exists()
    assert (tmp_path / f"{expected_stem}_burned.mp4").read_bytes() == b"burned" and not old_burned.exists()

    shazam_data = json.loads(shazam_path.read_text(encoding="utf-8"))
    assert new_clip.name in shazam_data and clip.name not in shazam_data

    row = tracks.read(tmp_path / tracks.FILENAME)[0]
    assert row.file == new_clip.name
    assert row.title == "White Album live at campus fes"
    assert row.artist == "小木曽 雪菜"


def test_cmd_lyrics_without_title_or_artist_does_not_rename(monkeypatch, tmp_path):
    from songcut import media, tracks

    clip = tmp_path / "06_unknown.mp4"
    clip.write_bytes(b"video")
    tracks.write(tmp_path / tracks.FILENAME, [tracks.Track(6, clip.name, 0.0, 100.0, 100.0, "晴天", "周杰伦")])

    monkeypatch.setattr(media, "probe", lambda p: (100.0, True))
    monkeypatch.setattr(lyrics, "lyricbridge_lrc", lambda provider, tid: SAMPLE_LRC)

    args = cli.build_parser().parse_args(["lyrics", str(clip), "--netease-id", "186016", "--no-align"])
    assert cli.cmd_lyrics(args) == 0

    assert clip.exists()
    assert not (tmp_path / "06_晴天-周杰伦.mp4").exists()
    assert clip.with_suffix(".lrc").exists() and clip.with_suffix(".srt").exists()
    assert tracks.read(tmp_path / tracks.FILENAME)[0].file == clip.name


def test_cmd_lyrics_skips_rename_when_target_exists(monkeypatch, tmp_path):
    from songcut import media, tracks

    clip = tmp_path / "06_unknown.mp4"
    clip.write_bytes(b"new-video")
    existing_target = tmp_path / "06_晴天-周杰伦.mp4"
    existing_target.write_bytes(b"keep-me")
    tracks.write(tmp_path / tracks.FILENAME, [tracks.Track(6, clip.name, 0.0, 100.0, 100.0, "", "")])

    monkeypatch.setattr(media, "probe", lambda p: (100.0, True))
    monkeypatch.setattr(lyrics, "lyricbridge_lrc", lambda provider, tid: SAMPLE_LRC)

    args = cli.build_parser().parse_args([
        "lyrics", str(clip), "--title", "晴天", "--artist", "周杰伦", "--netease-id", "186016", "--no-align",
    ])
    assert cli.cmd_lyrics(args) == 0

    assert clip.exists() and clip.read_bytes() == b"new-video"
    assert existing_target.read_bytes() == b"keep-me"
    assert clip.with_suffix(".lrc").exists() and clip.with_suffix(".srt").exists()
    row = tracks.read(tmp_path / tracks.FILENAME)[0]
    assert row.file == clip.name and row.title == "晴天" and row.artist == "周杰伦"
