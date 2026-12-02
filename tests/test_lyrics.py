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
