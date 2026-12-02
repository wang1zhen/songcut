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
