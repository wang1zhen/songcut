import argparse

from songcut.style import SubStyle, add_arguments, ass_color, from_args, read_srt, to_ass


def test_ass_color():
    assert ass_color("#FF8000") == "&H000080FF"
    assert ass_color("#00000080") == "&H7F000000"
    assert ass_color("white") == "&H00FFFFFF"


def test_read_srt_handles_hand_edits():
    srt = "1\r\n00:00:01,500 --> 00:00:03,000\r\n第一句\r\n\r\n2\n00:00:03.000 --> 00:00:05.25\n第二句\n第二行\n\n3\n"
    assert read_srt(srt) == [(1.5, 3.0, "第一句"), (3.0, 5.25, "第二句\n第二行")]


def test_default_style_and_cli_args():
    p = argparse.ArgumentParser()
    add_arguments(p)
    style = from_args(p.parse_args([]))
    assert style.size == 80.0
    assert style.color == "#FFFFFF"
    assert style.outline_color == "#9FCBE3"
    assert style.shadow == 2.0
    assert style.shadow_color == "#00000080"
    assert style.margin_v is None

    ass = to_ass([(1.0, 2.5, "華鳥風月\n花鸟风月")], style, 1920, 1080, "ja")
    fields = next(line for line in ass.splitlines() if line.startswith("Style:")).split(",")
    assert fields[2] == "80"
    assert fields[3] == "&H00FFFFFF"  # #FFFFFF
    assert fields[5] == "&H00E3CB9F"  # #9FCBE3
    assert fields[6] == "&H7F000000"  # #00000080
    assert fields[17] == "2"          # shadow
    assert fields[21] == "65"         # 6% of 1080
    assert "Dialogue: 0,0:00:01.00,0:00:02.50,Default,,0,0,0,,華鳥風月\\N花鸟风月" in ass


def test_to_ass_uses_video_pixels_and_style():
    ass = to_ass([(1.0, 2.5, "a{b}\nc")], SubStyle(color="#FFFF00", bold=True, position="top"), 1920, 1080, "ja")
    assert "PlayResX: 1920\nPlayResY: 1080" in ass
    style = next(line for line in ass.splitlines() if line.startswith("Style:")).split(",")
    assert style[1] == "Noto Sans CJK JP" and style[2] == "80" and style[3] == "&H0000FFFF"
    assert style[7] == "-1" and style[18] == "8"  # bold, top-center
    assert "Dialogue: 0,0:00:01.00,0:00:02.50,Default,,0,0,0,,a｛b｝\\Nc" in ass


def test_box_style():
    ass = to_ass([], SubStyle(box=True, box_color="#00000099"), 1280, 720)
    style = next(line for line in ass.splitlines() if line.startswith("Style:")).split(",")
    assert style[15] == "3" and style[5] == "&H66000000"


def test_to_ass_splits_inline_bilingual_cues():
    cues = [
        (1.0, 2.0, "風に乗って聞こえる 『随风传来』"),
        (2.0, 3.0, "西日に染まる部屋は 『夕阳尽染的房间』"),
        (3.0, 4.0, "乾いたオレンジの色 『泛着枯黄的橙色』"),
    ]
    ass = to_ass(cues, SubStyle(), 1920, 1080, "ja")
    assert "Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,風に乗って聞こえる\\N随风传来" in ass
    assert "Dialogue: 0,0:00:02.00,0:00:03.00,Default,,0,0,0,,西日に染まる部屋は\\N夕阳尽染的房间" in ass
    assert "Dialogue: 0,0:00:03.00,0:00:04.00,Default,,0,0,0,,乾いたオレンジの色\\N泛着枯黄的橙色" in ass
