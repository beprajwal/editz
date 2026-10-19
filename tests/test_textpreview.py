import shutil
from pathlib import Path

import numpy as np
import pytest
from fontfix import make_font
from images import flat, needs_ffmpeg, split

from editz.config import Config, SafeZone
from editz.fonts import add_font, find_family, load_catalog
from editz.platforms import safe_rect
from editz.raster import read_rgb
from editz.textpreview import (
    FFMPEG_FULL, TextError, TextSpec, has_ass_filter, libass_ffmpeg, safe_zone_filter, text_preview,
)

ZONE = SafeZone(top=0.14, bottom=0.22, left=0.06, right=0.15)
FILTERS = b" T.C ass               V->V       Render ASS subtitles onto input video using the libass library.\n"
NO_ASS = b" T.. asendcmd          A->A       Send commands to filters.\n"


def _runner(with_ass: set[str]):
    def run(cmd, timeout, stdin):
        return 0, FILTERS if cmd[0] in with_ass else NO_ASS, ""
    return run


def test_has_ass_filter():
    assert has_ass_filter("x", _runner({"x"}))
    assert not has_ass_filter("x", _runner(set()))
    assert not has_ass_filter("x", lambda cmd, t, i: (127, b"", "not found"))


def _platform(monkeypatch, name: str) -> None:
    import types

    import editz.textpreview as tp

    monkeypatch.setattr(tp, "sys", types.SimpleNamespace(platform=name))


def test_libass_hint_per_os(monkeypatch):
    _platform(monkeypatch, "linux")
    with pytest.raises(TextError, match="apt-get install ffmpeg") as e:
        libass_ffmpeg(None, _runner(set()), is_file=lambda p: False)
    assert "brew" not in str(e.value)


def test_libass_ffmpeg_resolution(monkeypatch):
    _platform(monkeypatch, "darwin")
    full = str(FFMPEG_FULL)
    assert libass_ffmpeg(None, _runner({full, "ffmpeg"}), is_file=lambda p: True) == full
    assert libass_ffmpeg(None, _runner({"ffmpeg"}), is_file=lambda p: False) == "ffmpeg"
    assert libass_ffmpeg(Path("/opt/x/ffmpeg"), _runner({"/opt/x/ffmpeg"})) == "/opt/x/ffmpeg"
    with pytest.raises(TextError, match="brew install ffmpeg-full.*tried: .*ffmpeg-full/bin/ffmpeg, ffmpeg"):
        libass_ffmpeg(None, _runner(set()), is_file=lambda p: True)


def test_safe_zone_filter():
    f = safe_zone_filter(safe_rect(ZONE, 1080, 1920), 1080, 1920)
    assert f.split(",")[0] == "drawbox=x=0:y=0:w=1080:h=269:color=red@0.35:t=fill"
    assert f.split(",")[-1] == "drawbox=x=65:y=269:w=853:h=1229:color=yellow@0.9:t=3"
    assert f.count("drawbox") == 5


@pytest.fixture
def families(tmp_path: Path):
    root = tmp_path / "fonts"
    add_font(root, make_font(tmp_path / "Display.ttf", family="Test Display", advance=600), ["bold"], ["display"])
    add_font(root, make_font(tmp_path / "Body.ttf", family="Test Body", advance=500), ["calm"], ["body"])
    cat = load_catalog(root)
    return root, find_family(cat, "Test Display"), find_family(cat, "Test Body")


def _preview(tmp_path, still, specs, root, **kw):
    return text_preview(still, tmp_path / "out.png", specs, Config(), root, ZONE, ["reels", "shorts", "tiktok"],
                        size=(108, 192), render=False, **kw)


@needs_ffmpeg
def test_contrast_follows_the_background(tmp_path: Path, families):
    root, display, body = families
    still = split(tmp_path / "split.png", "white", "black")
    report = _preview(tmp_path, still, [TextSpec("hook", "BIG", display, size=8, position="top"),
                                        TextSpec("caption", "small", body, size=6, position="bottom")], root,
                      ass_out=tmp_path / "t.ass")
    hook, cap = report["items"]
    assert (hook["contrast"]["text"], hook["style"], hook["contrast_ok"]) == ("#101010", "outline", True)
    assert (cap["contrast"]["text"], cap["style"]) == ("#FFFFFF", "outline")
    assert hook["inside_safe_zone"] and cap["inside_safe_zone"]
    assert (hook["ass_fontname"], hook["min_size"], report["out"]) == ("Test Display", 7, None)
    assert report["safe_rect"] == [6, 27, 92, 150]
    doc = (tmp_path / "t.ass").read_text()
    assert "Style: hook0,Test Display,8," in doc and "Style: caption1,Test Body,6," in doc


@needs_ffmpeg
def test_busy_background_gets_a_box_unless_forced(tmp_path: Path, families):
    root, display, _ = families
    still = tmp_path / "mid.png"
    flat(still, "0x777777")
    auto = _preview(tmp_path, still, [TextSpec("hook", "HI", display, size=8)], root)["items"][0]
    assert auto["style"] == "box" and auto["contrast"]["box"] and auto["contrast_ok"]
    forced = _preview(tmp_path, still, [TextSpec("hook", "HI", display, size=8, preset="shadow")], root)["items"][0]
    assert forced["style"] == "shadow" and not forced["contrast_ok"]


@needs_ffmpeg
def test_size_rules_and_missing_glyphs(tmp_path: Path, families):
    root, display, _ = families
    still = flat(tmp_path / "b.png", "black")
    with pytest.raises(TextError, match="hook text must be at least 7 px"):
        _preview(tmp_path, still, [TextSpec("hook", "x", display, size=3)], root)
    item = _preview(tmp_path, still, [TextSpec("caption", "café", display)], root)["items"][0]
    assert item["size"] == 10 and item["missing_glyphs"] == ["é"]
    with pytest.raises(TextError, match="nothing to render"):
        _preview(tmp_path, still, [], root)


@needs_ffmpeg
def test_render_command_uses_only_the_fonts_it_needs(tmp_path: Path, families, monkeypatch):
    root, display, body = families
    still = flat(tmp_path / "b.png", "black", 108, 192)
    seen = {}

    def fake_run(cmd, timeout, stdin):
        if "-filters" in cmd:
            return 0, FILTERS, ""
        if cmd[0] == "/opt/libass/ffmpeg":
            vf = cmd[cmd.index("-vf") + 1]
            seen["vf"] = vf
            fonts_dir = Path(vf.split("fontsdir=")[1].split(",")[0])
            seen["fonts"] = sorted(p.name for p in fonts_dir.iterdir())
            Path(cmd[-1]).write_bytes(b"png")
            return 0, b"", ""
        from editz.raster import run_bytes
        return run_bytes(cmd, timeout, stdin)

    cfg = Config.model_validate({"text": {"ffmpeg": "/opt/libass/ffmpeg"}})
    report = text_preview(still, tmp_path / "o.png", [TextSpec("hook", "HI", display)], cfg, root, ZONE, ["reels"],
                          size=(108, 192), show_safe_zone=True, run=fake_run)
    assert report["renderer"] == "/opt/libass/ffmpeg" and (tmp_path / "o.png").read_bytes() == b"png"
    assert seen["fonts"] == ["f0.ttf"]
    assert "drawbox" in seen["vf"] and "setpts=PTS+1.0/TB" in seen["vf"] and ",ass=filename=" in seen["vf"]


def _libass() -> str | None:
    for c in (str(FFMPEG_FULL), "ffmpeg"):
        if shutil.which(c) and has_ass_filter(c):
            return c
    return None


@pytest.mark.libass
@pytest.mark.skipif(_libass() is None, reason="no ffmpeg with libass (brew install ffmpeg-full)")
def test_libass_renders_the_catalog_font_inside_the_box(tmp_path: Path, families):
    """The test font draws every glyph as a solid block, so if libass picked a fallback font instead the
    text area would be far less filled."""
    root, display, _ = families
    still = flat(tmp_path / "b.png", "black", 1080, 1920)
    report = text_preview(still, tmp_path / "o.png", [TextSpec("hook", "HHHH", display, size=120, preset="outline")],
                          Config(), root, ZONE, ["reels"], size=(1080, 1920))
    img = read_rgb(tmp_path / "o.png", 1080, 1920).mean(axis=2)
    x0, y0, x1, y1 = (int(v) for v in report["items"][0]["box"])
    inside = img[y0:y1, x0:x1]
    outside = img.copy()
    outside[y0:y1, x0:x1] = 0
    assert outside.max() < 0.05  # nothing drawn outside the predicted box
    assert (inside > 0.5).mean() > 0.35  # solid blocks: 4 x 500 x 700 units in a ~2400 x 1200 box
    lit_cols = np.nonzero((inside > 0.5).any(axis=0))[0]
    width = lit_cols[-1] - lit_cols[0]
    assert width == pytest.approx(4 * 600 * 0.1 - 100 * 0.1, rel=0.1)  # metrics model: em = 100 px at size 120


@needs_ffmpeg
def test_size_cap_shrink_substitutions_and_aspect_warning(tmp_path: Path, families):
    root, display, _ = families
    still = flat(tmp_path / "b.png", "black")
    with pytest.raises(TextError, match="more than 25% of the frame height"):
        _preview(tmp_path, still, [TextSpec("hook", "x", display, size=60)], root)
    # a long hook shrinks (down to the 7 px minimum) instead of overflowing
    long = _preview(tmp_path, still, [TextSpec("hook", "BIG " * 6, display, size=40)], root)["items"][0]
    assert long["shrunk"] and 7 <= long["size"] < 40 == long["requested_size"] and not long["overflow"]
    # text that cannot fit even at the minimum is reported clearly
    huge = _preview(tmp_path, still, [TextSpec("hook", "WORD " * 80, display, size=12)], root)["items"][0]
    assert huge["overflow"] and "shorten the text" in huge["fit_note"] and huge["size"] == 7
    # substitutions are reported, and the drawn lines are the escaped text
    item = _preview(tmp_path, still, [TextSpec("caption", r"{x}\c", display)], root)["items"][0]
    assert item["substitutions"] == ["{ -> (", "} -> )"] and item["lines"] == ["(x)\\⁠c"]
    report = text_preview(still, tmp_path / "o.png", [TextSpec("hook", "A", display, size=8)], Config(), root, ZONE,
                          ["reels"], size=(120, 120), render=False)
    assert "not 9:16" in report["warnings"][0]
    assert _preview(tmp_path, still, [TextSpec("hook", "A", display, size=8)], root)["warnings"] == []


@pytest.mark.libass
@pytest.mark.skipif(_libass() is None, reason="no ffmpeg with libass (brew install ffmpeg-full)")
def test_libass_draws_braces_and_backslashes_literally(tmp_path: Path, families):
    """Tag-like user text must be drawn (braces as parentheses, a backslash as a backslash), never interpreted."""
    root, display, _ = families
    still = flat(tmp_path / "b.png", "black", 1080, 1920)
    report = text_preview(still, tmp_path / "o.png", [TextSpec("hook", r"{\fs10}A\NB", display, size=100)],
                          Config(), root, ZONE, ["reels"], size=(1080, 1920))
    item = report["items"][0]
    img = read_rgb(tmp_path / "o.png", 1080, 1920).mean(axis=2)
    x0, y0, x1, y1 = (int(v) for v in item["box"])
    assert len(item["lines"]) == 1  # \N was not interpreted as a line break
    rows = np.nonzero((img[y0:y1, x0:x1] > 0.5).any(axis=1))[0]
    assert rows[-1] - rows[0] < 1.5 * 100  # one line of ink: the \\N was drawn, not turned into a line break


@needs_ffmpeg
def test_missing_glyphs_note_and_conservative_inside(tmp_path: Path, families):
    root, display, _ = families
    still = flat(tmp_path / "b.png", "black")
    ok = _preview(tmp_path, still, [TextSpec("caption", "CAFE", display)], root)["items"][0]
    assert "fallback_font_note" not in ok
    item = _preview(tmp_path, still, [TextSpec("caption", "日本語" * 20, display)], root)["items"][0]
    assert item["missing_glyphs"] and "fallback font" in item["fallback_font_note"]
    assert item["lines"] and len(item["lines"]) > 1  # full-em CJK advance: wraps rather than overflowing


@pytest.mark.libass
@pytest.mark.skipif(_libass() is None, reason="no ffmpeg with libass (brew install ffmpeg-full)")
def test_libass_typewriter_shows_no_stray_tags(tmp_path: Path, families):
    """Typewriter text with a backslash and braces renders exactly like the same text without animation."""
    root, display, _ = families
    still = flat(tmp_path / "b.png", "black", 1080, 1920)
    outs = {}
    for anim in ("none", "typewriter"):
        text_preview(still, tmp_path / f"{anim}.png",
                     [TextSpec("hook", "a\\b \\N c\\{d}", display, size=100, animation=anim)],
                     Config(), root, ZONE, ["reels"], size=(1080, 1920))
        outs[anim] = read_rgb(tmp_path / f"{anim}.png", 1080, 1920).mean(axis=2)
    ink = lambda img: (img > 0.5)  # noqa: E731
    a, b = ink(outs["none"]), ink(outs["typewriter"])
    assert a.sum() > 0 and abs(int(a.sum()) - int(b.sum())) < 0.05 * a.sum()  # same glyphs, no raw "{\ko3}" text
    rows_a, rows_b = np.nonzero(a.any(axis=1))[0], np.nonzero(b.any(axis=1))[0]
    assert (rows_a[0], rows_a[-1]) == pytest.approx((rows_b[0], rows_b[-1]), abs=3)
