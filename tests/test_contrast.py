import numpy as np
import pytest

from editz.contrast import contrast_ratio, hex_colour, luminance, pick


def _field(rgb, h=10, w=10):
    return np.tile(np.array(rgb, dtype=float), (h, w, 1))


def test_luminance_and_ratio_match_wcag():
    assert luminance(np.array([1.0, 1.0, 1.0])) == pytest.approx(1.0)
    assert luminance(np.array([0.0, 0.0, 0.0])) == 0.0
    assert luminance(np.array([0.5, 0.5, 0.5])) == pytest.approx(0.2140, abs=1e-4)
    assert contrast_ratio(1.0, 0.0) == pytest.approx(21.0)
    assert contrast_ratio(0.0, 1.0) == pytest.approx(21.0)
    # #777777 on white is the classic 4.48:1
    assert contrast_ratio(1.0, float(luminance(np.array([0x77 / 255] * 3)))) == pytest.approx(4.48, abs=0.01)
    assert hex_colour((1.0, 0.0627, 0.5)) == "#FF1080"


def test_dark_background_gets_white_text():
    p = pick(_field([0.1, 0.1, 0.15]))
    assert (p.text, p.outline, p.box) == ("#FFFFFF", "#101010", False)
    assert p.contrast_ratio > 15


def test_bright_background_gets_dark_text():
    p = pick(_field([0.95, 0.92, 0.85]))
    assert (p.text, p.outline, p.box) == ("#101010", "#FFFFFF", False)
    assert p.contrast_ratio > 12


def test_mid_grey_busy_background_gets_a_box():
    rng = np.random.default_rng(3)
    busy = rng.uniform(0.2, 0.8, size=(40, 40, 1)).repeat(3, axis=2)
    p = pick(busy, min_ratio=4.5)
    assert p.box is True and p.contrast_ratio >= 4.5
    plain = pick(busy, box=False)
    assert plain.box is False and plain.contrast_ratio < 4.5


def test_worst_case_not_mean():
    """Half black, half white: the mean says 'mid grey', but each colour must survive its worst half."""
    half = np.concatenate([_field([0, 0, 0], 5), _field([1, 1, 1], 5)])
    p = pick(half)
    assert p.background_luminance == pytest.approx(0.5)
    assert p.box is True


def test_as_dict_rounds():
    d = pick(_field([0.1, 0.1, 0.1])).as_dict()
    assert set(d) == {"text", "outline", "background_luminance", "worst_luminance", "contrast_ratio", "box"}
    assert d["contrast_ratio"] == round(d["contrast_ratio"], 3)


def test_box_ratio_blends_in_encoded_srgb():
    """White text on a dark box over a mid-grey worst case: the box is mixed in sRGB (as libass does), not linear."""
    from editz.contrast import BOX_OPACITY, DARK, encode, linear
    p = pick(_field([0.5, 0.5, 0.5]), box=True)
    assert p.text == "#FFFFFF" or p.text == "#101010"
    bg = encode(p.worst_luminance)
    other = DARK[0] if p.text == "#FFFFFF" else 1.0
    blended = float(linear(np.array(BOX_OPACITY * other + (1 - BOX_OPACITY) * bg)))
    text_l = 1.0 if p.text == "#FFFFFF" else float(luminance(np.array(DARK)))
    assert p.contrast_ratio == pytest.approx(contrast_ratio(text_l, blended))
