"""Plan 5: text previews (and so captions) in landscape and feed formats, through libass."""
import json
import shutil
from pathlib import Path

import numpy as np
import pytest
from fontfix import make_font
from images import flat
from typer.testing import CliRunner

from editz.cli import app
from editz.config import Config
from editz.fonts import add_font, find_family, load_catalog
from editz.platforms import safe_rect, safe_zone_for
from editz.raster import read_rgb
from editz.textpreview import FFMPEG_FULL, TextSpec, has_ass_filter, text_preview


def _libass() -> str | None:
    for c in (str(FFMPEG_FULL), "ffmpeg"):
        if shutil.which(c) and has_ass_filter(c):
            return c
    return None


@pytest.mark.libass
@pytest.mark.skipif(_libass() is None, reason="no ffmpeg with libass (brew install ffmpeg-full)")
@pytest.mark.parametrize(("aspect", "size", "platform"), [("16:9", (960, 540), "youtube"), ("4:5", (540, 675), "feed")])
def test_libass_renders_long_text_inside_each_formats_safe_zone(tmp_path: Path, aspect, size, platform):
    root = tmp_path / "fonts"
    add_font(root, make_font(tmp_path / "D.ttf", family="Test Display", advance=600), ["bold"], ["display"])
    display = find_family(load_catalog(root), "Test Display")
    w, h = size
    cfg = Config()
    zone = safe_zone_for(cfg, [platform], aspect)
    still = flat(tmp_path / "b.png", "black", w, h)
    text = "a long lower third that has to wrap onto more lines in this format"
    report = text_preview(still, tmp_path / "o.png", [TextSpec("caption", text, display, position="bottom",
                                                               preset="outline")],
                          cfg, root, zone, [platform], size=size, aspect=aspect)
    (item,) = report["items"]
    assert report["warnings"] == [] and item["inside_safe_zone"] and len(item["lines"]) >= 2
    # the 104 px default at a 1080 short side, here 540 (x0.6 for the landscape frame, #55)
    assert item["size"] == {"16:9": 31, "4:5": 52}[aspect]
    img = read_rgb(tmp_path / "o.png", w, h).mean(axis=2)
    rect = safe_rect(zone, w, h)
    ys, xs = np.nonzero(img > 0.5)
    assert len(xs) and rect.x0 <= xs.min() and xs.max() < rect.x1 and rect.y0 <= ys.min() and ys.max() < rect.y1


def test_cli_text_preview_takes_a_format(tmp_path: Path):
    root = tmp_path / "fonts"
    add_font(root, make_font(tmp_path / "D.ttf", family="Hook Face"), ["bold"], ["display"])
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'[paths]\nfonts_dir = "{root}"\n')
    still = flat(tmp_path / "s.png", "black", 64, 36)
    r = CliRunner().invoke(app, ["text-preview", str(still), "--font", "Hook Face", "--hook", "go", "--aspect",
                                 "16:9", "--no-render"], env={"EDITZ_CONFIG": str(cfg)})
    assert r.exit_code == 0, r.output
    report = json.loads(r.output)
    assert (report["aspect"], report["size"], report["platforms"]) == ("16:9", [1920, 1080], ["youtube"])
    assert report["safe_zone"] == {"top": 0.05, "bottom": 0.12, "left": 0.05, "right": 0.05}
    r = CliRunner().invoke(app, ["text-preview", str(still), "--font", "Hook Face", "--hook", "go", "--aspect",
                                 "4:5", "--platform", "shorts", "--no-render"], env={"EDITZ_CONFIG": str(cfg)})
    assert r.exit_code == 1 and "shorts takes 9:16" in r.output
