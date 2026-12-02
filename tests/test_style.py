from songcut.style import SubStyle, ass_color, read_srt, to_ass


def test_ass_color():
    assert ass_color("#FF8000") == "&H000080FF"
    assert ass_color("#00000080") == "&H7F000000"
    assert ass_color("white") == "&H00FFFFFF"


def test_read_srt_handles_hand_edits():
    srt = "1\r\n00:00:01,500 --> 00:00:03,000\r\n第一句\r\n\r\n2\n00:00:03.000 --> 00:00:05.25\n第二句\n第二行\n\n3\n"
    assert read_srt(srt) == [(1.5, 3.0, "第一句"), (3.0, 5.25, "第二句\n第二行")]


def test_to_ass_uses_video_pixels_and_style():
    ass = to_ass([(1.0, 2.5, "a{b}\nc")], SubStyle(color="#FFFF00", bold=True, position="top"), 1920, 1080, "ja")
    assert "PlayResX: 1920\nPlayResY: 1080" in ass
    style = next(line for line in ass.splitlines() if line.startswith("Style:")).split(",")
    assert style[1] == "Noto Sans CJK JP" and style[2] == "59" and style[3] == "&H0000FFFF"
    assert style[7] == "-1" and style[18] == "8"  # bold, top-center
    assert "Dialogue: 0,0:00:01.00,0:00:02.50,Default,,0,0,0,,a｛b｝\\Nc" in ass


def test_box_style():
    ass = to_ass([], SubStyle(box=True, box_color="#00000099"), 1280, 720)
    style = next(line for line in ass.splitlines() if line.startswith("Style:")).split(",")
    assert style[15] == "3" and style[5] == "&H66000000"
