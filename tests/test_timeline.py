import json

import pytest

from editz.edit import ClipPlan
from editz.timeline import Piece, TimelineError, check_beats, clip_frames, cut_times, reel_timeline

SID = "VID_20261012_101500_007"


def clip(**kw) -> ClipPlan:
    return ClipPlan.model_validate_json(json.dumps({"id": "c1", "source": SID, **kw}))


def test_clip_frames():
    assert clip_frames(clip(in_s=1.0, out_s=3.0), 25.0, 611) == (25, 75)
    assert clip_frames(clip(frames=[10, 30]), 25.0, 611) == (10, 30)
    with pytest.raises(TimelineError, match="past the source"):
        clip_frames(clip(frames=[600, 620]), 25.0, 611)


def test_pieces_fill_gaps_and_pick_blends():
    c = clip(in_s=1.0, out_s=4.0, speed=[{"from_s": 2.0, "to_s": 3.0, "speed": 0.5},
                                         {"from_s": 3.0, "to_s": 3.5, "speed": 2.0, "blend": "mci"}])
    (t,) = reel_timeline([(c, 25.0, 25, 100)], 30, "none", "blend")
    assert t.pieces == (Piece(25, 50, 1.0, "none"), Piece(50, 75, 0.5, "blend"), Piece(75, 88, 2.0, "mci"),
                        Piece(88, 100, 1.0, "none"))  # 3.5 s x 25 = 87.5 rounds half up to frame 88
    # 1 s + 2 s + 0.26 s + 0.48 s = 3.74 s -> 112.2 -> 112 frames at 30 fps
    assert (t.out_frames, t.start_frame) == (112, 0)
    assert t.duration_s == pytest.approx(112 / 30)


def test_segments_outside_a_frames_clip_are_an_error():
    # 0.5-1.0 s fits frames 25-50 only at 50 fps, so the schema accepts it and the timeline (25 fps) refuses it
    c = clip(frames=[25, 50], speed=[{"from_s": 0.5, "to_s": 1.0, "speed": 0.5}])
    with pytest.raises(TimelineError, match="outside the clip"):
        reel_timeline([(c, 25.0, 25, 50)], 30, "none", "blend")


def test_reel_cuts_and_time_maps():
    a = clip(in_s=0.0, out_s=2.0)
    b = clip(in_s=5.0, out_s=7.0, speed=[{"from_s": 5.0, "to_s": 6.0, "speed": 0.5}]).model_copy(update={"id": "c2"})
    ta, tb = reel_timeline([(a, 25.0, 0, 50), (b, 25.0, 125, 175)], 30, "none", "blend")
    assert (ta.out_frames, tb.start_frame, tb.out_frames) == (60, 60, 90)
    assert cut_times([ta, tb]) == [2.0]
    assert tb.reel_time(5.5) == pytest.approx(3.0)  # 0.5 s at half speed = 1 s after the cut at 2 s
    assert tb.reel_time(6.5) == pytest.approx(4.5)
    assert tb.source_time(3.0) == pytest.approx(5.5) and tb.source_time(4.5) == pytest.approx(6.5)
    assert ta.source_time(-1) == 0.0 and tb.reel_time(99) == pytest.approx(tb.end_s)


def test_check_beats():
    beats = [0.5 * i for i in range(40)]
    ok, report = check_beats([2.0, 4.0], beats, offset_s=1.0, fps=30, tolerance_frames=1.0)
    assert ok and [r.off_frames for r in report] == [0.0, 0.0]
    ok, report = check_beats([2.1], beats, offset_s=1.0, fps=30, tolerance_frames=1.0)
    assert not ok and report[0].beat == 3.0 and report[0].off_frames == pytest.approx(3.0)
    ok, report = check_beats([2.0], [], 0.0, 30, 1.0)
    assert not ok and report[0].beat is None
    assert check_beats([], beats, 0.0, 30, 1.0) == (True, [])


def test_out_s_past_the_source_is_an_error_not_a_clamp():
    assert clip_frames(clip(in_s=1.0, out_s=24.44), 25.0, 611) == (25, 611)  # the last frame: 24.44 s = 611 frames
    assert clip_frames(clip(in_s=1.0, out_s=24.45), 25.0, 611)[1] == 611  # within half a frame of the end
    with pytest.raises(TimelineError, match="out_s 25s is past the end of the source"):
        clip_frames(clip(in_s=1.0, out_s=25.0), 25.0, 611)


def test_exact_ntsc_rate_loses_no_frames():
    from fractions import Fraction
    c = clip(frames=[0, 3000])
    (t,) = reel_timeline([(c, 30000 / 1001, 0, 3000)], 30000 / 1001, "none", "blend")
    assert (t.out_frames, t.fps, t.out_fps) == (3000, Fraction(30000, 1001), Fraction(30000, 1001))
    (t,) = reel_timeline([(c, 25.0, 0, 3000)], 25, "none", "blend")
    assert t.out_frames == 3000
    ok, report = check_beats([1.0], [], 0.0, 30, 1.0)
    assert not ok and report[0].off_frames is None
