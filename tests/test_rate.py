from fractions import Fraction

import pytest

from editz.rate import exact_fps, fps_json, fps_str


@pytest.mark.parametrize(("raw", "want"), [
    (25.0, Fraction(25)), (29.97003, Fraction(30000, 1001)), (30000 / 1001, Fraction(30000, 1001)),
    (23.976, Fraction(24000, 1001)), (59.94, Fraction(60000, 1001)), (50, Fraction(50)),
    ("30000/1001", Fraction(30000, 1001)), (Fraction(24), Fraction(24)),
])
def test_exact_fps(raw, want):
    assert exact_fps(raw) == want


def test_rendering():
    assert fps_str(Fraction(25)) == "25" and fps_str(Fraction(30000, 1001)) == "30000/1001" and fps_str(30) == "30"
    assert fps_json(Fraction(25)) == 25 and fps_json(Fraction(30000, 1001)) == pytest.approx(29.97003)
