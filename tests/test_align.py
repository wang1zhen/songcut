import numpy as np

from songcut.align import (
    FRAME,
    SR,
    AlignParams,
    activity,
    decide,
    find_anchors,
    find_offset,
    fine_offset,
    guess_language,
    reading,
    review_text,
    sung_text,
    to_cues,
    vote_offset,
)


def tone(spans, total):
    """Fake vocal track: a 220 Hz tone during each (start, end)."""
    x = np.zeros(int(total * SR), dtype=np.float32)
    for s, e in spans:
        t = np.arange(int(s * SR), int(e * SR))
        x[t] = 0.3 * np.sin(2 * np.pi * 220 * t / SR)
    return x


def act_from(spans, total):
    a = np.zeros(int(total / FRAME), dtype=bool)
    for s, e in spans:
        a[int(s / FRAME):int(e / FRAME)] = True
    return a


def test_activity_follows_singing():
    act = activity(tone([(1, 3), (5, 6)], 8))
    assert act[int(2 / FRAME)] and act[int(5.5 / FRAME)]
    assert not act[int(4 / FRAME)] and not act[int(7.5 / FRAME)]


def test_find_offset_recovers_shift():
    times = [0, 4, 8, 15, 19, 30, 34]  # irregular so only one shift fits
    spans = [(t + 7.3, t + 7.3 + 3) for t in times]
    off, score = find_offset(times, act_from(spans, 60), max_offset=20)
    assert abs(off - 7.3) < 0.05 and score > 0.5


def test_vote_offset_prefers_unique_lines():
    lines = [(10.0, "a"), (20.0, "b"), (30.0, "c")]
    anchors = [[(12.0, 1.0)], [(22.1, 1.0)], [(50.0, 0.5)]]
    off, w = vote_offset(lines, anchors)
    assert abs(off - 2.05) < 0.1 and w == 2.0


def test_anchor_from_transcription():
    lines = [(10.0, "惹かれ合うのに"), (20.0, "一瞬の夏だったよ")]
    hyp = reading("もう居ないのに光れ合うのに", "ja")
    times = [30.0 + 0.2 * i for i in range(len(hyp))]
    anchors = find_anchors(lines, [(hyp, times)], "ja")
    assert anchors[0] and abs(anchors[0][0][0] - (30.0 + 0.2 * hyp.index("ひかれ"))) < 0.5
    assert not anchors[1]


def test_decide_keeps_lrc_when_alignment_jumps_into_interlude():
    # line 2 is sung at 84 s (as in the LRC); the forced alignment wrongly put it at 73 s, where it is silent
    lines = [(60.0, "a"), (84.0, "b"), (88.0, "c")]
    forced = [(60.1, 62.0, 0.8), (73.0, 75.0, 0.6), (88.2, 90.0, 0.8)]
    act = act_from([(60, 72), (84, 92)], 100)
    r = decide(lines, forced, 0.0, act, 100, AlignParams())
    assert [ln.source for ln in r.lines] == ["aligned", "lrc", "aligned"]
    assert abs(r.lines[1].start - (84.0 - AlignParams().lead_in)) < 1e-6


def test_decide_flags_silence():
    lines = [(10.0, "a"), (20.0, "b")]
    forced = [(10.0, 12.0, 0.9), (40.0, 42.0, 0.1)]
    act = act_from([(10, 14)], 60)
    r = decide(lines, forced, 0.0, act, 60, AlignParams())
    assert r.lines[1].source == "flagged" and not r.ok


def test_fine_offset_is_median_of_agreeing_lines():
    lines = [(10.0, "a"), (20.0, "b"), (30.0, "c"), (40.0, "d")]
    forced = [(10.3, 0, 0.9), (20.2, 0, 0.9), (30.25, 0, 0.9), (55.0, 0, 0.9)]
    assert abs(fine_offset(lines, forced, 0.0) - 0.25) < 1e-6


def test_language_and_reading():
    assert guess_language(["君の記憶"]) == "ja" and guess_language(["晴天"]) == "zh"
    assert reading("晴天", "zh") == "qingtian"
    assert reading("ＡＢＣ！", "en") == "abc"


def test_sung_text_selects_matching_language():
    assert sung_text("single line", "ja") == "single line"
    assert sung_text("吸引彼此\n惹かれ合うのに", "ja") == "惹かれ合うのに"
    assert sung_text("惹かれ合うのに\n吸引彼此", "ja") == "惹かれ合うのに"
    assert sung_text("惹かれ合うのに\n吸引彼此", "zh") == "吸引彼此"
    assert sung_text("English line\n사랑해", "ko") == "사랑해"
    assert sung_text("中文翻译\nHello world", "en") == "Hello world"
    # fallback to first non-empty line when no line matches
    assert sung_text("華鳥風月\n花鸟风月", "ja") == "華鳥風月"
    assert sung_text("123\n456", "en") == "123"


def test_bilingual_preserved_through_align_output():
    lines = [(10.0, "惹かれ合うのに\n吸引彼此"), (20.0, "一瞬の夏だったよ\n一瞬的夏天")]
    hyp = reading("もう居ないのに惹かれ合うのに", "ja")
    times = [30.0 + 0.2 * i for i in range(len(hyp))]
    anchors = find_anchors(lines, [(hyp, times)], "ja")
    assert anchors[0] and not anchors[1]

    forced = [(10.1, 13.0, 0.9), (20.1, 23.0, 0.9)]
    act = act_from([(10, 14), (20, 24)], 30)
    res = decide(lines, forced, 0.0, act, 30.0, AlignParams())
    cues = to_cues(res)
    assert [text for _, _, text in cues] == ["惹かれ合うのに\n吸引彼此", "一瞬の夏だったよ\n一瞬的夏天"]

    review = review_text(res, lambda t: f"{t:.1f}")
    assert "惹かれ合うのに / 吸引彼此" in review
    assert "一瞬の夏だったよ / 一瞬的夏天" in review
