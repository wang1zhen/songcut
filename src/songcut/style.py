"""Subtitle styling for burned-in lyrics: SRT cues -> ASS with sizes in video pixels."""

from __future__ import annotations

import argparse
import re
from dataclasses import dataclass
from pathlib import Path

from .subtitles import split_inline_bilingual

NAMED_COLORS = {
    "white": "#FFFFFF", "black": "#000000", "red": "#FF0000", "green": "#00FF00", "blue": "#0000FF",
    "yellow": "#FFFF00", "cyan": "#00FFFF", "magenta": "#FF00FF", "pink": "#FFC0CB", "orange": "#FFA500",
    "gray": "#808080", "grey": "#808080", "transparent": "#00000000",
}
POSITIONS = {"bottom": 2, "middle": 5, "top": 8,
             "bottom-left": 1, "bottom-right": 3, "top-left": 7, "top-right": 9}
LANGUAGE_FONTS = {"ja": "Noto Sans CJK JP", "zh": "Noto Sans CJK SC", "ko": "Noto Sans CJK KR",
                  "en": "Noto Sans CJK SC"}


@dataclass
class SubStyle:
    font: str | None = None          # None: Noto Sans CJK JP / SC / KR depending on the lyrics
    size: float = 80.0               # px
    color: str = "#FFFFFF"
    outline_color: str = "#9FCBE3"
    outline: float | None = None     # px; None: 7 % of the font size
    shadow: float = 2.0              # px offset
    shadow_color: str = "#00000080"
    bold: bool = False
    italic: bool = False
    spacing: float = 0.0             # extra px between letters
    position: str = "bottom"
    margin_v: float | None = None    # px from the top/bottom edge; None: 6 % of the height
    margin_h: float | None = None    # px from the left/right edge; None: 4 % of the width
    box: bool = False                # opaque box instead of an outline
    box_color: str = "#00000099"
    box_padding: float | None = None  # px; None: 25 % of the font size
    fonts_dir: str | None = None


def ass_color(value: str) -> str:
    """'#RRGGBB' or '#RRGGBBAA' (AA = opacity, FF opaque) or a name -> ASS '&HAABBGGRR' (AA = transparency)."""
    v = NAMED_COLORS.get(value.strip().lower(), value.strip())
    m = re.fullmatch(r"#?([0-9a-fA-F]{6})([0-9a-fA-F]{2})?", v)
    if not m:
        raise ValueError(f"bad color {value!r}: use #RRGGBB, #RRGGBBAA or a name like white")
    rr, gg, bb = m.group(1)[0:2], m.group(1)[2:4], m.group(1)[4:6]
    opacity = int(m.group(2), 16) if m.group(2) else 255
    return f"&H{255 - opacity:02X}{bb}{gg}{rr}".upper()


def _ass_time(t: float) -> str:
    cs = max(0, round(t * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _ass_text(text: str) -> str:
    return text.replace("\\", "＼").replace("{", "｛").replace("}", "｝").replace("\n", "\\N")


def to_ass(cues: list[tuple[float, float, str]], style: SubStyle, width: int, height: int,
           language: str = "zh") -> str:
    size = style.size or 80.0
    outline = style.outline if style.outline is not None else max(1.0, round(size * 0.07, 1))
    margin_v = style.margin_v if style.margin_v is not None else round(height * 0.06)
    margin_h = style.margin_h if style.margin_h is not None else round(width * 0.04)
    if style.position.isdigit():
        alignment = int(style.position)
    else:
        alignment = POSITIONS[style.position]
    if style.box:
        border_style, outline_colour = 3, ass_color(style.box_color)
        outline = style.box_padding if style.box_padding is not None else round(size * 0.25)
    else:
        border_style, outline_colour = 1, ass_color(style.outline_color)
    font = style.font or LANGUAGE_FONTS.get(language, "Noto Sans CJK SC")
    fields = [
        "Default", font, f"{size:g}", ass_color(style.color), ass_color(style.color), outline_colour,
        ass_color(style.shadow_color), "-1" if style.bold else "0", "-1" if style.italic else "0", "0", "0",
        "100", "100", f"{style.spacing:g}", "0", str(border_style), f"{outline:g}", f"{style.shadow:g}",
        str(alignment), f"{margin_h:g}", f"{margin_h:g}", f"{margin_v:g}", "1",
    ]
    head = (
        "[Script Info]\nScriptType: v4.00+\n"
        f"PlayResX: {width}\nPlayResY: {height}\nWrapStyle: 0\nScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, "
        "Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
        "MarginL, MarginR, MarginV, Encoding\n"
        f"Style: {','.join(fields)}\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    texts = split_inline_bilingual([text for _, _, text in cues])
    events = "".join(
        f"Dialogue: 0,{_ass_time(s)},{_ass_time(e)},Default,,0,0,0,,{_ass_text(text)}\n"
        for (s, e, _), text in zip(cues, texts, strict=True)
    )
    return head + events


# --- SRT reading (the user may have edited it by hand) ---------------------------------------------

_SRT_TIME = re.compile(r"(\d+):(\d{1,2}):(\d{1,2})[,.](\d{1,3})\s*-->\s*(\d+):(\d{1,2}):(\d{1,2})[,.](\d{1,3})")


def read_srt(text: str) -> list[tuple[float, float, str]]:
    cues = []
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n").strip()):
        lines = block.strip().split("\n")
        for i, line in enumerate(lines):
            m = _SRT_TIME.search(line)
            if m:
                g = [int(x) for x in m.groups()]
                ms1 = int(m.group(4).ljust(3, "0"))
                ms2 = int(m.group(8).ljust(3, "0"))
                start = g[0] * 3600 + g[1] * 60 + g[2] + ms1 / 1000
                end = g[4] * 3600 + g[5] * 60 + g[6] + ms2 / 1000
                body = "\n".join(lines[i + 1:]).strip()
                if body:
                    cues.append((start, end, body))
                break
    return cues


# --- command line --------------------------------------------------------------------------------

def add_arguments(parser: argparse.ArgumentParser) -> None:
    g = parser.add_argument_group("subtitle style (burned-in lyrics; sizes in video pixels)")
    g.add_argument("--font", help="font family (default: Noto Sans CJK JP/SC/KR by lyric language; "
                                  "see `songcut fonts`)")
    g.add_argument("--fonts-dir", metavar="DIR", help="extra .ttf/.otf/.ttc fonts (a folder under the current one)")
    g.add_argument("--font-size", type=float, default=80.0, metavar="PX", help="default: 80")
    g.add_argument("--bold", action="store_true")
    g.add_argument("--italic", action="store_true")
    g.add_argument("--letter-spacing", type=float, default=0.0, metavar="PX")
    g.add_argument("--color", default="#FFFFFF", help="text color, #RRGGBB, #RRGGBBAA or a name")
    g.add_argument("--outline", type=float, metavar="PX", help="outline width (default: 7%% of the font size)")
    g.add_argument("--outline-color", default="#9FCBE3")
    g.add_argument("--shadow", type=float, default=2.0, metavar="PX", help="shadow offset, 0 for none")
    g.add_argument("--shadow-color", default="#00000080", help="AA = opacity, so 80 is half transparent")
    g.add_argument("--box", action="store_true", help="opaque box behind the text instead of an outline")
    g.add_argument("--box-color", default="#00000099")
    g.add_argument("--box-padding", type=float, metavar="PX")
    g.add_argument("--position", default="bottom",
                   help="bottom, top, middle, bottom-left, bottom-right, top-left, top-right, or 1-9 (numpad)")
    g.add_argument("--margin-v", type=float, metavar="PX", help="distance from the edge (default: 6%% of height)")
    g.add_argument("--margin-h", type=float, metavar="PX", help="left/right margin (default: 4%% of width)")


def from_args(a: argparse.Namespace) -> SubStyle:
    style = SubStyle(
        font=a.font, size=a.font_size, color=a.color, outline_color=a.outline_color, outline=a.outline,
        shadow=a.shadow, shadow_color=a.shadow_color, bold=a.bold, italic=a.italic, spacing=a.letter_spacing,
        position=a.position, margin_v=a.margin_v, margin_h=a.margin_h, box=a.box, box_color=a.box_color,
        box_padding=a.box_padding, fonts_dir=a.fonts_dir,
    )
    for c in (style.color, style.outline_color, style.shadow_color, style.box_color):
        ass_color(c)  # fail early on a typo
    if not (style.position in POSITIONS or (style.position.isdigit() and 1 <= int(style.position) <= 9)):
        raise SystemExit(f"bad --position {style.position!r}")
    if style.fonts_dir and not Path(style.fonts_dir).is_dir():
        raise SystemExit(f"--fonts-dir {style.fonts_dir}: not a folder")
    return style
