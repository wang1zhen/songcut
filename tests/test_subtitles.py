from songcut.subtitles import lrc_to_srt, parse_lrc, timed_line_count, to_cues

LRC = "[00:12.50]第一句\n[00:17.00]第二句\n"


def test_readme_example():
    srt = lrc_to_srt(LRC)
    assert "1\n00:00:12,500 --> 00:00:17,000\n第一句\n" in srt
    # last line stays 5 s
    assert "2\n00:00:17,000 --> 00:00:22,000\n第二句\n" in srt


def test_offset_moves_start_and_end():
    srt = lrc_to_srt(LRC, offset=2)
    assert "00:00:14,500 --> 00:00:19,000" in srt


def test_last_line_clamped_to_clip():
    cues = to_cues(parse_lrc(LRC), clip_duration=19.0)
    assert cues[-1] == (17.0, 19.0, "第二句")


def test_negative_offset_drops_and_clamps():
    cues = to_cues(parse_lrc("[00:01.00]a\n[00:03.00]b\n[00:06.00]c\n"), offset=-4)
    assert cues == [(0.0, 2.0, "b"), (2.0, 7.0, "c")]


def test_blank_line_ends_previous_line():
    cues = to_cues(parse_lrc("[00:10.00]a\n[00:14.00]\n[00:30.00]b\n"))
    assert cues[0] == (10.0, 14.0, "a")


def test_multiple_timestamps_tags_and_credits():
    text = (
        "[ti:晴天]\n[ar:周杰伦]\n[offset:500]\n"
        "[00:00.000]作词 : 周杰伦\n[00:01.000]作曲 : 周杰伦\n"
        "[00:10.00][01:10.00]副歌\n[00:20.00]<00:20.00>逐<00:20.50>字\n"
    )
    lines = parse_lrc(text)
    assert lines == [(9.5, "副歌"), (19.5, "逐字"), (69.5, "副歌")]
    assert timed_line_count(text) == 3


def test_three_digit_milliseconds():
    assert parse_lrc("[01:02.345]x")[0][0] == 62.345


def test_bilingual_same_timestamp_merges_into_multiline():
    text = (
        "[00:00.000]作词 : 作者\n[00:00.000]Lyricist : Author\n"
        "[00:13.060]華鳥風月\n[00:13.060]花鸟风月\n"
        "[00:18.000]重複\n[00:18.000]重複\n"
        "[00:22.000]\n[00:22.000]\n"
        "[00:30.000]最後の行\n[00:30.001]最后一行\n"
    )
    lines = parse_lrc(text)
    assert lines == [
        (13.06, "華鳥風月\n花鸟风月"),
        (18.0, "重複"),
        (22.0, ""),
        (30.0, "最後の行\n最后一行"),
    ]
    cues = to_cues(lines)
    assert cues == [
        (13.06, 18.0, "華鳥風月\n花鸟风月"),
        (18.0, 22.0, "重複"),
        (30.0, 35.0, "最後の行\n最后一行"),
    ]
    srt = lrc_to_srt(text)
    assert "1\n00:00:13,060 --> 00:00:18,000\n華鳥風月\n花鸟风月\n" in srt
    assert "3\n00:00:30,000 --> 00:00:35,000\n最後の行\n最后一行\n" in srt
