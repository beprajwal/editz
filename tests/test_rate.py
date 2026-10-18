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


def test_ffprobes_own_rational_wins_over_snapping():
    from pathlib import Path

    from editz.edit import ClipPlan
    from editz.ffprobe import parse_ffprobe
    from editz.reel import ClipInput
    info = parse_ffprobe('{"streams": [{"codec_type": "video", "codec_name": "h264", "width": 4, "height": 4,'
                         '"avg_frame_rate": "2997/100", "r_frame_rate": "30000/1001"}]}')
    assert info.fps_exact == "30000/1001" and info.fps == pytest.approx(29.97)
    clip = ClipPlan.model_validate_json('{"id": "a", "source": "S", "frames": [0, 10]}')

    def inp(fps, hint):
        return ClipInput(clip, "k", "frames", fps, 0, 10, (Path("0.jpg"),) * 10, None, 0, {}, "s", hint)
    # snapping 29.97 would say 30000/1001; a file that really is 2997/100 says so, and ffprobe's word wins
    assert inp(29.97, "2997/100").rate == Fraction(2997, 100)
    assert inp(29.97003, None).rate == Fraction(30000, 1001)
    assert inp(25.0, "30000/1001").rate == Fraction(25)  # a hint that disagrees with the frame counts is ignored
    assert inp(25.0, "garbage").rate == Fraction(25)
