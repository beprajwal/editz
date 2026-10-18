import numpy as np
import pytest
from images import needs_ffmpeg
from pydantic import ValidationError

from editz.looks import (
    ColorBalance, Colour, Curves, Eq, Finish, Hue, Look, Rgb, base_colour_filter, colour_filter, finish_filter,
    look_seed, slugify,
)
from editz.raster import filter_rgb
from editz.stitch import ColorParams


def test_names_and_slugs():
    assert slugify("  Warm Film #2 ") == "warm-film-2"
    assert Look(name="warm-film-2").name == "warm-film-2"
    for bad in ("Warm", "-x", "a/b", "../x", "a" * 65, ""):
        with pytest.raises(ValidationError):
            Look(name=bad)
    with pytest.raises(ValidationError, match="invalid tag"):
        Look(name="x", tags=["Golden Hour"])


@pytest.mark.parametrize("bad", [
    {"eq": {"contrast": 3}}, {"eq": {"brightness": -0.5}}, {"hue": {"shift": 200}},
    {"colorbalance": {"shadows": {"r": 0.8}}}, {"curves": {"preset": "none"}},
    {"curves": {"master": [[0, 0], [0, 1]]}}, {"curves": {"master": [[0, 0]]}},
    {"curves": {"preset": "vintage", "red": [[0, 0], [1, 1]]}}, {"bogus": 1},
])
def test_colour_validation(bad):
    with pytest.raises(ValidationError):
        Colour.model_validate(bad)


def test_finish_validation():
    with pytest.raises(ValidationError):
        Finish(grain=41)
    with pytest.raises(ValidationError):
        Finish(vignette=2.0)


def test_identity_look_has_no_filters():
    assert colour_filter(Colour()) == ""
    assert finish_filter(Finish(), seed=1) == ""
    assert base_colour_filter(ColorParams()) == ""


def test_colour_filter_canonical_order():
    colour = Colour(
        eq=Eq(contrast=1.15, saturation=1.25),
        hue=Hue(shift=8),
        colorbalance=ColorBalance(shadows=Rgb(r=0.08), highlights=Rgb(b=-0.05), preserve_lightness=True),
        curves=Curves(preset="vintage"),
    )
    assert colour_filter(colour) == (
        "format=yuv444p,eq=brightness=0:contrast=1.15:saturation=1.25:gamma=1,hue=h=8:s=1,"
        "format=gbrp16le,colorbalance=rs=0.08:bh=-0.05:pl=1,curves=preset=vintage")
    rgb_only = Colour(curves=Curves(master=[(0, 0.05), (0.5, 0.55), (1, 1)]))
    assert colour_filter(rgb_only) == "format=gbrp16le,curves=master='0/0.05 0.5/0.55 1/1'"


def test_finish_filter_and_seed():
    assert finish_filter(Finish(grain=12, vignette=0.5), seed=7) == (
        "format=yuv444p,noise=c0s=12:c0f=t+u:all_seed=7,vignette=angle=0.5")
    assert look_seed("warm") == look_seed("warm") != look_seed("warm", "reel-2")
    assert 0 <= look_seed("x") < 2**31


def test_base_colour_filter_mapping():
    f = base_colour_filter(ColorParams(exposure=50, contrast=20, warmth=70, shadows=30, definition=25))
    assert f == ("format=gbrpf32le,exposure=exposure=1,format=yuv444p,"
                 "eq=brightness=0:contrast=1.1:saturation=1:gamma=1,"
                 "format=gbrp16le,curves=master='0/0 0.25/0.28 1/1',colorchannelmixer=rr=1.14:gg=1:bb=0.86,"
                 "format=yuv444p,unsharp=13:13:0.2:5:5:0")


@needs_ffmpeg
def test_base_colour_filter_directions():
    """Each approximated param moves the image the way its name says."""
    px = np.full((8, 8, 3), 0.5)
    mean = lambda c: filter_rgb(px, base_colour_filter(c)).mean(axis=(0, 1))  # noqa: E731
    assert mean(ColorParams(exposure=40)).mean() > 0.6
    assert mean(ColorParams(brightness=-60)).mean() < 0.45
    r, g, b = mean(ColorParams(warmth=80))
    assert r > 0.52 and b < 0.48
    assert mean(ColorParams(tint=80))[1] < 0.48


@needs_ffmpeg
def test_every_look_part_runs_in_ffmpeg():
    px = np.random.default_rng(1).random((6, 10, 3))
    colour = Colour(eq=Eq(brightness=0.05, gamma=0.9), hue=Hue(shift=-20, saturation=1.3),
                    colorbalance=ColorBalance(midtones=Rgb(g=0.1)),
                    curves=Curves(red=[(0, 0), (0.5, 0.6), (1, 1)], blue=[(0, 0.1), (1, 0.9)]))
    out = filter_rgb(px, colour_filter(colour))
    assert out.shape == px.shape and np.abs(out - px).mean() > 0.02
    for preset in ("vintage", "strong_contrast", "cross_process"):
        filter_rgb(px, colour_filter(Colour(curves=Curves(preset=preset))))
