"""The baked .cube must reproduce the filter chain: this is what proves the cube ordering is right."""
from pathlib import Path

import numpy as np
import pytest
from images import needs_ffmpeg, still

from editz.looks import ColorBalance, Colour, Curves, Eq, Hue, Rgb, colour_filter
from editz.lut import (
    CubeError, bake_table, cube_text, identity_grid, parse_cube, read_cube, table_distance,
)
from editz.raster import ffmpeg_argv, rgb_of, run_ff

LOOK = Colour(
    eq=Eq(brightness=0.04, contrast=1.15, saturation=1.25, gamma=0.95),
    hue=Hue(shift=8, saturation=1.05),
    colorbalance=ColorBalance(shadows=Rgb(r=0.08, b=-0.06), midtones=Rgb(r=0.03), highlights=Rgb(b=-0.05)),
    curves=Curves(preset="vintage"),
)


def test_identity_grid_layout():
    g = identity_grid(3)
    assert g.shape == (3, 9, 3)
    assert g[0, 1].tolist() == [0.5, 0, 0]  # red changes fastest along a row
    assert g[0, 3].tolist() == [0, 0.5, 0]  # then green
    assert g[1, 0].tolist() == [0, 0, 0.5]  # blue is the row


def test_cube_text_roundtrip():
    table = identity_grid(2).reshape(2, 2, 2, 3)
    text = cube_text(table, 'warm "film"')
    assert text.splitlines()[:6] == [
        "TITLE \"warm 'film'\"", "LUT_3D_SIZE 2", "DOMAIN_MIN 0.0 0.0 0.0", "DOMAIN_MAX 1.0 1.0 1.0",
        "0.000000 0.000000 0.000000", "1.000000 0.000000 0.000000"]  # red fastest
    assert np.array_equal(parse_cube(text), table)


@pytest.mark.parametrize(("text", "match"), [
    ("LUT_3D_SIZE 2\n0 0 0\n", "expected 8 entries"),
    ("0 0 0\n", "LUT_3D_SIZE"),
    ("LUT_1D_SIZE 4\n", "1D"),
    ("LUT_3D_SIZE 2\nDOMAIN_MAX 2 2 2\n", "domain"),
    ("LUT_3D_SIZE 2\n0 0 x\n", "line 2"),
])
def test_parse_cube_errors(text, match):
    with pytest.raises(CubeError, match=match):
        parse_cube(text)


def test_table_distance():
    a = np.zeros((2, 2, 2, 3))
    assert table_distance(a, a + 1 / 255) == pytest.approx(1.0)
    assert table_distance(a, np.zeros((3, 3, 3, 3))) == float("inf")


@needs_ffmpeg
def test_identity_bake_is_exact():
    assert np.abs(bake_table("") - identity_grid().reshape(33, 33, 33, 3)).max() < 1e-4


def _rgb24(path: Path, vf: str) -> np.ndarray:
    raw = run_ff(ffmpeg_argv("-i", str(path), "-vf", f"{vf},format=rgb24", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"))
    return rgb_of(raw, 320, 180) * 255


@needs_ffmpeg
@pytest.mark.parametrize("kind", ["testsrc2", "bars", "gradient", "noise"])
def test_baked_cube_matches_filter_chain(tmp_path: Path, kind: str):
    img = still(tmp_path / f"{kind}.png", kind)
    cube = tmp_path / "look.cube"
    cube.write_text(cube_text(bake_table(colour_filter(LOOK)), "look"))
    direct = _rgb24(img, colour_filter(LOOK))
    via_lut = _rgb24(img, f"lut3d=file={cube}")
    diff = np.abs(direct - via_lut)
    assert diff.mean() <= 1.5  # measured 0.42-0.86 on ffmpeg 9.0.1
    assert diff.max() <= 8  # measured 3-5


@needs_ffmpeg
def test_wrong_ordering_would_be_caught(tmp_path: Path):
    """Control: the same table written blue-fastest is far off, so the test above really checks the ordering."""
    img = still(tmp_path / "t.png")
    table = bake_table(colour_filter(LOOK))
    cube = tmp_path / "bgr.cube"
    cube.write_text(cube_text(np.ascontiguousarray(np.transpose(table, (2, 1, 0, 3))), "wrong"))
    assert np.abs(_rgb24(img, colour_filter(LOOK)) - _rgb24(img, f"lut3d=file={cube}")).mean() > 10


@needs_ffmpeg
def test_read_cube_roundtrips_a_bake(tmp_path: Path):
    table = bake_table("format=gbrp16le,curves=preset=lighter")
    (tmp_path / "x.cube").write_text(cube_text(table, "x"))
    assert np.abs(read_cube(tmp_path / "x.cube") - table).max() < 1e-6


@pytest.mark.parametrize(("text", "match"), [
    ("LUT_3D_SIZE two\n", "line 1"),
    ("LUT_3D_SIZE\n", "one integer"),
    ("LUT_3D_SIZE 999\n", "outside 2..256"),
    ("LUT_3D_SIZE 2\nnan 0 0\n", "non-finite"),
    ("0 0 0\nLUT_3D_SIZE 2\n", "before LUT_3D_SIZE"),
    ("TITLE x\n", "missing LUT_3D_SIZE"),
    ("LUT_3D_SIZE 2\nDOMAIN_MAX 255 255 255\n", "0..1 domain"),
])
def test_parse_cube_malformed_is_always_cube_error(text, match):
    with pytest.raises(CubeError, match=match):
        parse_cube(text)


def test_parse_cube_bom_and_input_range():
    table = identity_grid(2).reshape(2, 2, 2, 3)
    text = "﻿" + cube_text(table, "x").replace("LUT_3D_SIZE 2\n", "LUT_3D_SIZE 2\nLUT_3D_INPUT_RANGE 0.0 1.0\n")
    assert np.array_equal(parse_cube(text), table)


def test_read_cube_bad_encoding(tmp_path: Path):
    (tmp_path / "x.cube").write_bytes(b"\xff\xfe\x00bad")
    with pytest.raises(CubeError, match="cannot read"):
        read_cube(tmp_path / "x.cube")


def test_input_range_must_be_unit():
    table = identity_grid(2).reshape(2, 2, 2, 3)
    ok = cube_text(table, "x").replace("LUT_3D_SIZE 2\n", "LUT_3D_SIZE 2\nLUT_3D_INPUT_RANGE 0.0 1.0\n")
    assert np.array_equal(parse_cube(ok), table)
    with pytest.raises(CubeError, match="input range"):
        parse_cube(ok.replace("0.0 1.0", "0.0 255.0"))
    with pytest.raises(CubeError):
        parse_cube("LUT_1D_INPUT_RANGE x y\n")
