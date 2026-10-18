from pathlib import Path

import numpy as np
import pytest
from images import flat, needs_ffmpeg, still

from editz.raster import (
    RasterError, chain, ffmpeg_argv, filter_path, filter_rgb, image_size, read_rgb, render_to, rgb_of, run_ff,
)


def test_argv_and_chain():
    assert ffmpeg_argv("-i", "a.png", binary="/x/ffmpeg") == [
        "/x/ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y", "-i", "a.png"]
    assert chain("", "eq=contrast=1.1", "") == "eq=contrast=1.1"
    assert chain("", "") == "null"


def test_run_ff_reports_stderr():
    assert run_ff(["ffmpeg"], run=lambda cmd, t, i: (0, b"ok", "")) == b"ok"
    with pytest.raises(RasterError, match="exit 1.*Invalid"):
        run_ff(["ffmpeg"], run=lambda cmd, t, i: (1, b"", "Invalid data"))


def test_filter_path_refuses_escaping(tmp_path: Path):
    assert filter_path(Path("/a/b c/x.cube")) == "/a/b c/x.cube"
    for bad in ("/a:b/x.cube", "/a/it's.cube", "/a/b,c.cube", "/a/[x].cube"):
        with pytest.raises(RasterError, match="must not contain"):
            filter_path(Path(bad))


def test_rgb_of_checks_size():
    assert rgb_of(bytes([255, 0, 0]), 1, 1).tolist() == [[[1.0, 0.0, 0.0]]]
    with pytest.raises(RasterError, match="expected 6"):
        rgb_of(bytes(3), 2, 1)


@needs_ffmpeg
def test_filter_rgb_identity_and_negate():
    px = np.linspace(0, 1, 4 * 2 * 3).reshape(2, 4, 3)
    assert filter_rgb(px, "") == pytest.approx(px, abs=1 / 65535)
    assert filter_rgb(px, "negate") == pytest.approx(1 - px, abs=2 / 65535)


@needs_ffmpeg
def test_read_rgb_and_size(tmp_path: Path):
    img = flat(tmp_path / "w.png", "white", 40, 20)
    assert image_size(img) == (40, 20)
    assert read_rgb(img, 8, 4).mean() == pytest.approx(1.0)
    assert image_size(still(tmp_path / "t.png")) == (320, 180)
    with pytest.raises(RasterError, match="cannot read the size"):
        image_size(tmp_path / "missing.png")


@needs_ffmpeg
def test_render_to_is_atomic(tmp_path: Path):
    src = flat(tmp_path / "w.png", "white", 16, 16)
    out = tmp_path / "out" / "x.png"
    render_to(out, lambda tmp: ffmpeg_argv("-i", str(src), "-vf", "negate", str(tmp)))
    assert read_rgb(out, 4, 4).mean() == pytest.approx(0.0)
    with pytest.raises(RasterError):
        render_to(tmp_path / "y.png", lambda tmp: ffmpeg_argv("-i", str(tmp_path / "missing.png"), str(tmp)))
    assert not (tmp_path / "y.png").exists()
    assert [p.name for p in (tmp_path / "out").iterdir()] == ["x.png"]  # no temp files left behind
