"""Issues #54 / #57: the Cameraman's shot-variety and moving-hook checks."""
import json

from editz.agents.variety import classify, min_classes, variety_problems
from editz.edit import CameraPath
from editz.views import wrap_yaw


def path(*kfs) -> CameraPath:
    return CameraPath.model_validate_json(json.dumps({"space": "stitched", "source": "s", "keyframes": [
        {"t": t, "yaw": wrap_yaw(y), "pitch": p, "fov": f} for t, y, p, f in kfs]}))


def still(t0: float, yaw: float, pitch: float = 0.0, fov: float = 62.0) -> CameraPath:
    return path((t0, yaw, pitch, fov))


def sweep(t0: float, y0: float, y1: float, fov: float = 62.0) -> CameraPath:
    return path((t0, y0, 0.0, fov), (t0 + 0.8, y0 + (y1 - y0) / 3, 0.0, fov), (t0 + 2.0, y1, 0.0, fov))


def reel(paths, forwards):
    return [(f"c{i + 1}", p, 10.0 * i, 10.0 * i + 2.4, fwd) for i, (p, fwd) in enumerate(zip(paths, forwards))]


def test_the_first_real_reel_twelve_forward_views_is_refused():
    """What the Cameraman made for the first real reel (#54): yaw = the road ahead in every clip, fov 75."""
    forwards = [0, 0, 0, 5, -30, 0, -10, -80, -100, 180, 180, 70]
    clips = reel([still(10.0 * i, f, 0.0, 75.0) for i, f in enumerate(forwards)], forwards)
    problems, shots = variety_problems(clips)
    assert {s.kind for s in shots} == {"forward"}
    text = " ".join(problems)
    assert "use only ['forward']" in text and "static forward view" in text and "no clip moves" in text
    assert "nearly the same view" in text and "hook clip c1" in text
    assert "fisheye" not in text  # 75 is allowed for a still view (the limit is 80)


def test_a_varied_reel_passes():
    f = [10.0, -40.0, 170.0, 90.0, 0.0, -120.0, 30.0, 60.0]
    paths = [sweep(0.0, f[0] + 150, f[0] + 20),            # hook: reveal from the rider round to the road
             still(10.0, f[1]),                             # forward
             still(20.0, f[2] + 180, -10.0),                # look back at the rider
             still(30.0, f[3] + 90.0),                      # side right
             still(40.0, f[4], 0.0, 62.0),                  # forward again, not next to the other forward
             still(50.0, f[5] - 90.0),                      # side left
             still(60.0, f[6], 35.0),                       # up
             sweep(70.0, f[7], f[7] + 100)]                 # reveal
    problems, shots = variety_problems(reel(paths, f))
    assert problems == [], problems
    assert [s.kind for s in shots] == ["move", "forward", "back", "side-right", "forward", "side-left", "up", "move"]


def test_forward_is_relative_to_each_clips_direction_of_travel():
    assert classify("x", still(0.0, 180.0), 0.0, 2.0, 180.0).kind == "forward"
    assert classify("x", still(0.0, 0.0), 0.0, 2.0, 180.0).kind == "back"
    assert classify("x", still(0.0, -100.0), 0.0, 2.0, 0.0).kind == "side-left"
    assert classify("x", still(0.0, 0.0, -40.0), 0.0, 2.0, 0.0).kind == "down"
    assert classify("x", sweep(0.0, 170.0, -150.0), 0.0, 2.4, 0.0).kind == "move"  # the short way through 180


def test_forward_yaw_is_required_and_short_reels_are_not_judged():
    clips = reel([sweep(0.0, 0, 90)] + [still(10.0 * i, 0.0) for i in range(1, 4)], [None, 0.0, 0.0, 0.0])
    (problem,), _ = variety_problems(clips)
    assert "forward_yaw" in problem and "['c1']" in problem
    assert variety_problems(reel([still(0.0, 0.0)] * 3, [None] * 3)) == ([], [])
    assert [min_classes(n) for n in (4, 6, 9, 12, 20)] == [2, 2, 3, 4, 4]


def test_wide_still_views_and_a_static_hook_are_flagged():
    f = [0.0, 0.0, 0.0, 0.0]
    paths = [still(0.0, 0.0, 0.0, 95.0), sweep(10.0, 0.0, 100.0), still(20.0, 180.0), still(30.0, 90.0)]
    problems, _ = variety_problems(reel(paths, f))
    text = " ".join(problems)
    assert "fisheye" in text and "['c1']" in text and "hook clip c1" in text
    assert variety_problems(reel(paths, f), "16:9")[0] == [p for p in problems if "fisheye" not in p]
    zoom = path((0.0, 0.0, 0.0, 70.0), (0.8, 0.0, 0.0, 55.0))  # a push-in also opens on motion
    assert not any("hook" in p for p in variety_problems(reel([zoom, *paths[1:]], f))[0])
