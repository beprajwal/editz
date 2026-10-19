"""Graphic templates: library, expressions, params, rendering with resvg, placement, ffmpeg overlay graph."""
import json
from pathlib import Path

import numpy as np
import pytest
from fontfix import make_font

from editz.config import SafeZone
from editz.edit import Graphic, Point
from editz.graphics import (
    GraphicFonts, GraphicsError, Overlay, Telemetry, anchor_box, canvas, evaluate, filled_svg, load_library,
    overlay_graph, png_size, render_graphic, resolve_params, route_path, substitute,
)
from editz.platforms import safe_rect

FRAME = (1080, 1920)
RECT = safe_rect(SafeZone(top=0.1, bottom=0.2, left=0.05, right=0.1), *FRAME)


@pytest.fixture
def fonts(tmp_path: Path) -> GraphicFonts:
    return GraphicFonts(make_font(tmp_path / "d.ttf", family="Disp Test", weight=700, style="Bold"),
                        make_font(tmp_path / "b.ttf", family="Body Test"))


def graphic(**kw) -> Graphic:
    return Graphic.model_validate_json(json.dumps({"template": "title-card", "start_s": 0.0, "end_s": 2.0, **kw}))


def test_builtins_load_and_are_sanitised():
    lib = load_library(None)
    assert {"title-card", "lower-third", "location-tag", "sticker", "callout", "route"} <= set(lib.templates)
    assert all(t.origin == "built-in" for t in lib.templates.values())
    assert lib.get("callout").summary()["params"]["value"]["type"] == "number"
    with pytest.raises(GraphicsError, match="no graphic template"):
        lib.get("nope")


def test_user_templates_are_checked(tmp_path: Path):
    user = tmp_path / "graphics"
    user.mkdir()
    ok = {"version": 1, "name": "badge", "width": 100, "height": 40, "params": {"t": {"type": "text", "default": "x"}}}
    (user / "badge.json").write_text(json.dumps(ok))
    (user / "badge.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"><text>{{t}}</text></svg>')
    (user / "evil.json").write_text(json.dumps({**ok, "name": "evil"}))
    (user / "evil.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"><script>x()</script></svg>')
    (user / "title-card.json").write_text(json.dumps({**ok, "name": "title-card"}))
    (user / "title-card.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
    lib = load_library(user)
    assert lib.get("badge").origin == "user"
    assert "evil" not in lib.templates and lib.get("title-card").origin == "built-in"
    assert any("script" in b for b in lib.broken) and any("built-in" in b for b in lib.broken)


def test_expressions_are_tiny_and_safe():
    env = {"a": 10, "s": "x<y"}
    assert evaluate("max(a, 4) + 2 * 3 - -1", env) == 17
    assert evaluate("has(s)", env) == 1
    assert substitute("w={{a / 4}} t={{s}}", env) == "w=2.5 t=x&lt;y"
    for bad in ("__import__('os')", "a.__class__", "[1][0]", "open('x')", "a ** 2", "lambda: 1", "s + s", "a / 0"):
        with pytest.raises(GraphicsError):
            evaluate(bad, env)


def test_params_validate_and_measure(fonts):
    lib = load_library(None)
    tpl = lib.get("callout")
    env = resolve_params(tpl, {"value": 48.4, "label": "SPEED"}, None, fonts)
    assert env["value_text"] == "48" and env["value_w"] > 0 and env["accent"] == "#F59E0B"
    assert env["font_display"] == "Disp Test"
    with pytest.raises(GraphicsError, match="no param"):
        resolve_params(tpl, {"colour": "#fff"}, None, fonts)
    with pytest.raises(GraphicsError, match="not #RRGGBB"):
        resolve_params(tpl, {"accent": "red; x"}, None, fonts)
    with pytest.raises(GraphicsError, match="needs GPS"):
        resolve_params(tpl, {"value": "@speed"}, Telemetry(where="source A"), fonts)
    assert resolve_params(tpl, {"value": "@speed"}, Telemetry(speed_kmh=61.7), fonts)["value_text"] == "62"
    with pytest.raises(GraphicsError, match="required"):
        resolve_params(lib.get("location-tag"), {}, None, fonts)
    with pytest.raises(GraphicsError, match="at most"):
        resolve_params(lib.get("location-tag"), {"label": "x" * 40}, None, fonts)
    with pytest.raises(GraphicsError, match="no GPS route"):
        resolve_params(lib.get("route"), {}, Telemetry(where="source A"), fonts)


def test_markup_in_params_stays_text(fonts):
    tpl = load_library(None).get("title-card")
    env = resolve_params(tpl, {"title": '<script>a</script>"&'}, None, fonts)
    svg = filled_svg(tpl, env, canvas(tpl, env))
    assert "<script" not in svg and "&lt;script&gt;" in svg


def test_route_path_fits_the_box():
    d, a, b = route_path([(85.3, 27.7), (85.4, 27.7), (85.4, 27.8)], 160)
    assert d.startswith("M") and d.count("L") == 2
    xs = [float(v) for v in d.replace("M", "").replace("L", "").split()][::2]
    assert min(xs) >= -0.01 and max(xs) <= 160.01 and a != b


def test_render_static_graphic(tmp_path: Path, fonts):
    lib = load_library(None)
    ov = render_graphic(0, graphic(params={"title": "Ride", "subtitle": "morning"}), lib, fonts, FRAME, RECT, 30.0,
                        tmp_path / "g", None)
    assert len(ov.files) == 1 and (ov.w, ov.h) == png_size(ov.files[0].read_bytes())
    assert RECT.contains(*ov.box) and ov.placement == "center"
    assert ov.w > 300 and ov.h > 150


def test_landscape_scales_down_and_anchor_sits_in_safe_zone(tmp_path: Path, fonts):
    lib = load_library(None)
    wide = (1920, 1080)
    rect = safe_rect(SafeZone(top=0.05, bottom=0.05, left=0.05, right=0.05), *wide)
    g = graphic(template="location-tag", params={"label": "Mugling road"}, placement="bottom-right")
    a = render_graphic(0, g, lib, fonts, FRAME, RECT, 30.0, tmp_path / "a", None)
    b = render_graphic(0, g, lib, fonts, wide, rect, 30.0, tmp_path / "b", None)
    assert b.h < a.h and rect.contains(*b.box)
    assert b.x + b.w == rect.x1 - round(0.02 * 1080) and b.y + b.h == rect.y1 - round(0.02 * 1080)


def test_too_big_graphic_shrinks_to_the_safe_zone(tmp_path: Path, fonts):
    g = graphic(params={"title": "W" * 32}, scale=2.0)
    ov = render_graphic(0, g, load_library(None), fonts, FRAME, RECT, 30.0, tmp_path / "g", None)
    assert RECT.contains(*ov.box)


def test_point_and_anchor_boxes():
    assert anchor_box("top-left", (100, 50), RECT, FRAME) == (RECT.x0 + 22, RECT.y0 + 22)
    x, y = anchor_box("center", (100, 50), RECT, FRAME)
    assert x == round((RECT.x0 + RECT.x1 - 100) / 2)
    from editz.graphics import point_box
    assert point_box(Point(x=0.0, y=0.0), (100, 50), RECT, FRAME) == (RECT.x0, RECT.y0)


def test_keyframes_and_pop_render_a_fixed_canvas_sequence(tmp_path: Path, fonts):
    g = graphic(template="callout", params={"value": 0}, keyframes=[{"t": 0.0, "params": {"value": 0}},
                                                                     {"t": 0.5, "params": {"value": 120}}])
    ov = render_graphic(0, g, load_library(None), fonts, FRAME, RECT, 10.0, tmp_path / "g", None)
    assert len(ov.files) == 6 and len({png_size(f.read_bytes()) for f in ov.files}) == 1
    assert ov.files[0].read_bytes() != ov.files[-1].read_bytes()
    pop = render_graphic(1, graphic(animation="pop"), load_library(None), fonts, FRAME, RECT, 30.0, tmp_path / "p",
                         None)
    assert len(pop.files) == 10


def test_overlay_graph_windows_and_animations(tmp_path: Path):
    ov = Overlay(0, "t", [tmp_path / "g00-00000.png"], 10, 20, 100, 50, 1.0, 3.0, "slide", "top")
    graph = overlay_graph("[v0]", [ov], 2, "[vg]")
    assert "[2:v]format=rgba,fade=t=in:st=0:d=0.300:alpha=1,fade=t=out:st=1.700:d=0.300:alpha=1," in graph
    assert "setpts=PTS-STARTPTS+1.0000/TB" in graph and "enable='between(t,1.0000,3.0000)'[vg]" in graph
    assert "y='20+12*pow(" in graph
    seq = Overlay(1, "t", [tmp_path / "a-00000.png", tmp_path / "a-00001.png"], 0, 0, 10, 10, 0.0, 1.0, "none", "x")
    assert "tpad=stop_mode=clone" in overlay_graph("[a]", [seq], 3, "[b]")
    assert overlay_graph("[a]", [], 2, "[b]") == "[a]null[b]"


def test_rendered_png_has_transparency(tmp_path: Path, fonts):
    import subprocess
    ov = render_graphic(0, graphic(template="sticker"), load_library(None), fonts, FRAME, RECT, 30.0, tmp_path, None)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(ov.files[0]), "-f", "rawvideo", "-pix_fmt", "rgba", "-"],
                         capture_output=True, check=True).stdout
    px = np.frombuffer(raw, np.uint8).reshape(ov.h, ov.w, 4)
    assert px[0, 0, 3] == 0 and px[ov.h // 2, ov.w // 2, 3] == 255


def test_check_plan_graphics(fonts):
    lib = load_library(None)
    gs = [graphic(params={"title": "Ride"}), graphic(template="nope"), graphic(start_s=9.0, end_s=12.0),
          graphic(template="callout", params={"value": "fast"})]
    from editz.graphics import check_plan_graphics
    errors = check_plan_graphics(gs, lib, fonts, 10.0)
    assert len(errors) == 3 and "graphic 1 (nope)" in errors[0] and "not inside the reel" in errors[1]
    assert "@speed" in errors[2]


def test_cli_list_and_preview(tmp_path: Path, monkeypatch):
    from typer.testing import CliRunner

    from editz.cli import app
    from editz.fonts import add_font

    root = tmp_path / "fonts"
    add_font(root, make_font(tmp_path / "D.ttf", family="Test Display"), ["bold"], ["display"])
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'[paths]\nfonts_dir = "{root}"\ngraphics_dir = "{tmp_path / "graphics"}"\n')
    monkeypatch.setenv("EDITZ_CONFIG", str(cfg))
    r = CliRunner().invoke(app, ["graphics", "list", "--json"])
    assert r.exit_code == 0 and "location-tag" in r.output
    out = tmp_path / "p.png"
    r = CliRunner().invoke(app, ["graphics", "preview", "location-tag", "--param", "label=Baglung highway",
                                 "--aspect", "16:9", "-o", str(out)])
    assert r.exit_code == 0, r.output
    assert png_size(out.read_bytes()) == (1920, 1080) and "location-tag" in r.output
    r = CliRunner().invoke(app, ["graphics", "preview", "location-tag", "-o", str(out)])
    assert r.exit_code == 1 and "label is required" in r.output
