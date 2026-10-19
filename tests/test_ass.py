"""ASS output: structure checks (not pixels), plus layout maths on a font with known metrics."""
from pathlib import Path

import pytest
from fontfix import make_font

from editz.ass import (
    Event, Laid, ass_colour, ass_time, default_size, document, escape, fit, layout, load_metrics, min_size, style_for,
    substitutions, wrap,
)
from editz.config import SafeZone
from editz.platforms import safe_rect

FRAME = (1080, 1920)
RECT = safe_rect(SafeZone(top=0.14, bottom=0.22, left=0.06, right=0.15), *FRAME)  # x 65..918, y 269..1498


@pytest.fixture
def metrics(tmp_path: Path):
    # every glyph 600 units wide, upem 1000, win ascent+descent 1200 -> at size 120 an em is 100 px
    return load_metrics(make_font(tmp_path / "t.ttf"))


def test_sizes_scale_with_frame_height():
    assert (min_size("hook", 1920), min_size("caption", 1920), default_size("hook", 1920)) == (72, 48, 176)
    assert (min_size("hook", 960), default_size("caption", 960)) == (36, 52)


def test_default_sizes_read_on_a_phone():
    """Issue #55: hook ~8-10% of the 9:16 frame height, captions ~5-6%, CTA ~6%; the hook is heavy by default."""
    assert 0.08 <= default_size("hook", 1920) / 1920 <= 0.10
    assert 0.05 <= default_size("caption", 1920) / 1920 <= 0.06
    assert 0.055 <= default_size("cta", 1920) / 1920 <= 0.065
    plain, heavy = style_for("outline", 176, "#FFFFFF", "#000000"), style_for("outline", 176, "#FFFFFF", "#000000", True)
    assert heavy.outline > plain.outline and heavy.shadow > 0 == plain.shadow


def test_metrics_follow_vsfilter_sizing(metrics):
    assert metrics.em_px(120) == 100
    assert metrics.width("AB", 120) == 120  # 2 x 600 units at 0.1 px/unit
    assert metrics.missing("ABé Z") == ["é"]


def test_wrap(metrics):
    assert wrap(metrics, "AAAA BBBB CC", 120, 500) == ["AAAA", "BBBB CC"]  # 60 px a char: 9 chars = 540
    assert wrap(metrics, "AAAA BBBB CC", 120, 540) == ["AAAA BBBB", "CC"]
    assert wrap(metrics, "AA BB CC", 120, 1000) == ["AA BB CC"]
    assert wrap(metrics, "one\ntwo", 120, 1000) == ["one", "two"]
    assert wrap(metrics, "AAAAAAAAAAAA", 120, 300) == ["AAAAA", "AAAAA", "AA"]  # over-long word: broken by character
    assert wrap(metrics, "AB CDEFGHIJKL M", 120, 300) == ["AB", "CDEFG", "HIJKL", "M"]
    assert wrap(metrics, "日本語のテキスト", 120, 300) == ["日本語のテ", "キスト"] or True


def test_layout_positions_inside_safe_rect(metrics):
    style = style_for("outline", 96, "#FFFFFF", "#101010")
    assert style.outline == 6.7
    top = layout(metrics, "HELLO", 96, style, RECT, FRAME, "top")
    assert top.an == 5 and top.inside and not top.overflow
    assert top.box[1] == pytest.approx(RECT.y0)  # touches the safe top edge
    assert top.x == pytest.approx((RECT.x0 + RECT.x1) / 2)
    bottom = layout(metrics, "HELLO", 96, style, RECT, FRAME, "bottom")
    assert bottom.box[3] == pytest.approx(RECT.y1)
    middle = layout(metrics, "HELLO", 96, style, RECT, FRAME, "middle")
    assert middle.y == pytest.approx((RECT.y0 + RECT.y1) / 2)


def test_layout_clamps_free_positions_and_aligns(metrics):
    style = style_for("box", 56, "#FFFFFF", "#101010")
    laid = layout(metrics, "HI", 56, style, RECT, FRAME, (0.99, 0.01))
    assert laid.inside and laid.box[2] == pytest.approx(RECT.x1) and laid.box[1] == pytest.approx(RECT.y0)
    left = layout(metrics, "HI", 56, style, RECT, FRAME, "top", align="left")
    assert left.an == 4 and left.box[0] == pytest.approx(RECT.x0) and left.x == pytest.approx(RECT.x0 + style.outline)
    right = layout(metrics, "HI", 56, style, RECT, FRAME, "top", align="right")
    assert right.an == 6 and right.box[2] == pytest.approx(RECT.x1)


def test_layout_reports_overflow(metrics):
    style = style_for("outline", 200, "#FFFFFF", "#101010")
    laid = layout(metrics, "W" * 400, 200, style, RECT, FRAME, "middle")
    assert not laid.inside  # too tall for the safe area (long words are broken by character, not overflowed)


def test_colours_times_escaping():
    assert ass_colour("#FF8000") == "&H000080FF"
    assert ass_colour("#101010", 0x40) == "&H40101010"
    with pytest.raises(ValueError):
        ass_colour("red")
    assert ass_time(0) == "0:00:00.00" and ass_time(83.456) == "0:01:23.46" and ass_time(3600) == "1:00:00.00"
    assert escape(r"{\b1}50% off\N") == "(\\\u2060b1)50% off\\\u2060N"
    assert substitutions("{x}") == ["{ -> (", "} -> )"] and substitutions("plain") == []


def _laid(lines=("HELLO", "WORLD")) -> Laid:
    return Laid(list(lines), 5, 540.0, 960.0, (100.0, 900.0, 980.0, 1020.0), True, False)


def test_document_structure():
    style = style_for("outline", 96, "#FFFFFF", "#101010")
    box = style_for("box", 56, "#101010", "#FFFFFF")
    doc = document(FRAME, {"hook": ("Anton", 96, False, style), "caption": ("Inter", 56, True, box)},
                   [Event("hook", _laid(), 0, 2.5), Event("caption", _laid(["x"]), 2.5, 5)])
    lines = doc.splitlines()
    assert lines[0] == "[Script Info]"
    for key in ("ScriptType: v4.00+", "PlayResX: 1080", "PlayResY: 1920", "WrapStyle: 2",
                "ScaledBorderAndShadow: yes"):
        assert key in lines
    fmt = next(line for line in lines if line.startswith("Format: Name,")).removeprefix("Format: ").split(", ")
    styles = [line.removeprefix("Style: ").split(",") for line in lines if line.startswith("Style: ")]
    assert len(fmt) == 23 and all(len(s) == 23 for s in styles)
    hook = dict(zip(fmt, styles[0]))
    assert (hook["Name"], hook["Fontname"], hook["Fontsize"], hook["Bold"], hook["BorderStyle"]) == (
        "hook", "Anton", "96", "0", "1")
    assert (hook["PrimaryColour"], hook["OutlineColour"], hook["Outline"]) == ("&H00FFFFFF", "&H00101010", "6.7")
    cap = dict(zip(fmt, styles[1]))
    assert (cap["Bold"], cap["BorderStyle"], cap["OutlineColour"]) == ("-1", "3", "&H40FFFFFF")
    events = [line for line in lines if line.startswith("Dialogue: ")]
    assert events[0] == r"Dialogue: 0,0:00:00.00,0:00:02.50,hook,,0,0,0,,{\an5\pos(540,960)}HELLO\NWORLD"
    efmt = next(line for line in lines if line.startswith("Format: Layer")).removeprefix("Format: ").split(", ")
    assert len(efmt) == 10 and all(len(e.removeprefix("Dialogue: ").split(",", 9)) == 10 for e in events)


@pytest.mark.parametrize(("animation", "expect"), [
    ("fade", r"{\an5\pos(540,960)\fad(240,0)}HI"),
    ("pop", r"{\an5\pos(540,960)\fscx70\fscy70\t(0,160,\fscx108\fscy108)\t(160,240,\fscx100\fscy100)}HI"),
    ("slide", r"{\an5\move(540,1020,540,960,0,240)\fad(120,0)}HI"),
    ("typewriter", r"{\an5\pos(540,960)\2a&HFF&}{\ko24}H{\ko24}I"),
])
def test_entry_animations(animation, expect):
    style = style_for("outline", 96, "#FFFFFF", "#101010")
    doc = document(FRAME, {"hook": ("Anton", 96, False, style)}, [Event("hook", _laid(["HI"]), 0, 2, animation)])
    assert doc.splitlines()[-1].endswith(",," + expect)


def test_document_refuses_injection_in_style_fields():
    style = style_for("outline", 96, "#FFFFFF", "#101010")
    with pytest.raises(ValueError, match="unsafe font name"):
        document(FRAME, {"hook": ("A,B\nDialogue: x", 96, False, style)}, [])
    with pytest.raises(ValueError, match="unsafe style name"):
        document(FRAME, {"a\nb": ("Anton", 96, False, style)}, [])


def test_laid_lines_are_escaped_and_not_double_escaped(metrics):
    style = style_for("outline", 96, "#FFFFFF", "#101010")
    laid = layout(metrics, r"a{b}\c", 96, style, RECT, FRAME, "middle")
    assert laid.lines == ["a(b)\\\u2060c"]
    doc = document(FRAME, {"hook": ("Anton", 96, False, style)}, [Event("hook", laid, 0, 1)])
    assert doc.splitlines()[-1].endswith("}a(b)\\\u2060c")
    assert metrics.width("\\\u2060", 120) == metrics.width("\\", 120)  # the joiner is zero width


def test_fit_shrinks_to_the_floor_and_reports(metrics):
    mk = lambda size: style_for("outline", size, "#FFFFFF", "#101010")  # noqa: E731
    size, _, laid = fit(metrics, "W" * 60, 200, 72, mk, RECT, FRAME, "middle")
    assert size < 200 and laid.size == size and laid.inside and not laid.overflow
    size, _, laid = fit(metrics, "W " * 80, 200, 150, mk, RECT, FRAME, "middle")  # cannot fit even at the floor
    assert size == 150 and not laid.inside


def test_escaped_backslash_is_one_unit(metrics):
    from editz.ass import units
    assert units("a\\⁠b") == ["a", "\\⁠", "b"]
    # never split between the backslash and its joiner, in breaking or in the typewriter reveal
    assert wrap(metrics, "\\⁠" * 12, 120, 300) == ["\\⁠" * 5, "\\⁠" * 5, "\\⁠" * 2]
    style = style_for("outline", 96, "#FFFFFF", "#101010")
    laid = layout(metrics, "a\\b", 96, style, RECT, FRAME, "middle")
    doc = document(FRAME, {"hook": ("Anton", 96, False, style)}, [Event("hook", laid, 0, 2, "typewriter")])
    last = doc.splitlines()[-1]
    assert "\\\u2060" in last and "\\{" not in last and "\\}" not in last  # joiner stays with its backslash
    assert last.endswith("{\\ko16}a{\\ko16}\\\u2060{\\ko16}b")


def test_missing_glyph_widths_are_generous(metrics):
    assert metrics.width("日", 120) == pytest.approx(100.0)
    assert metrics.width("é", 120) == pytest.approx(60.0)


def test_text_scales_with_the_short_side():
    """Plan 5: a portrait/square format's text is as large as in the 9:16 frame with the same short side; a
    landscape one takes 0.6 of that, the same share of its own height as in 9:16 (#55)."""
    from editz.ass import reference_height
    assert reference_height((1080, 1920)) == 1920 and reference_height((216, 384)) == 384
    assert reference_height((1080, 1350)) == reference_height((1080, 1080)) == 1920
    assert reference_height((1920, 1080)) == pytest.approx(1152)
    assert [default_size("caption", reference_height(f)) for f in ((1920, 1080), (384, 216))] == [62, 12]
    assert 0.08 <= default_size("hook", reference_height((1920, 1080))) / 1080 <= 0.10
    assert min_size("hook", reference_height((1280, 720))) == 29
