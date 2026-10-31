"""editz.rider: bike-relative camera paths and the rider rule (issue #65)."""
import numpy as np
import pytest

from editz.camera import poses_for
from editz.config import Config
from editz.edit import CameraPath, Keyframe
from editz.heading import Heading
from editz.rider import bake_keyframes, rider_mode, rider_problems


def turning(t0=0.0, t1=10.0, start=-170.0, rate=20.0) -> Heading:
    """A bike whose forward turns at `rate` deg/s through the +-180 seam."""
    times = list(np.arange(t0, t1 + 0.5, 0.5))
    fwd = [((start + rate * t + 180) % 360) - 180 for t in times]
    return Heading("s", times, fwd, [0.9] * len(times), [5.0] * len(times), True, "gyro+template", [])


def path(kfs, overrides=None) -> CameraPath:
    return CameraPath(space="stitched", source="s", keyframes=kfs, smoothing_s=0.0, overrides=overrides or {})


def test_baked_view_follows_the_bike():
    h = turning()
    kfs = bake_keyframes([Keyframe(t=0.0, yaw=0, pitch=-20, fov=60)], h, 0.0, 10.0, "s")
    assert all(k.ease == "linear" and k.pitch == -20 and k.fov == 60 for k in kfs)
    poses = poses_for(path(kfs), [2.0, 5.0, 8.0])
    for t, p in zip([2.0, 5.0, 8.0], poses):
        assert abs(((p.yaw - float(h.forward_at(t))) + 180) % 360 - 180) < 3


def test_baked_move_is_relative_to_the_bike():
    h = turning(rate=0.0, start=40.0)
    kfs = bake_keyframes([Keyframe(t=0.0, yaw=-20, pitch=0), Keyframe(t=4.0, yaw=20, pitch=0)], h, 0.0, 4.0, "s")
    assert kfs[0].yaw == pytest.approx(20, abs=0.5) and kfs[-1].yaw == pytest.approx(60, abs=0.5)


def test_rider_problems_flag_a_look_back_and_pass_the_road():
    cfg = Config()
    h = turning(rate=0.0, start=100.0)
    back = path([Keyframe(t=0.0, yaw=-80, pitch=-10)])
    road = path([Keyframe(t=0.0, yaw=100, pitch=-20, fov=60)])
    probs = rider_problems("c1", back, 0.0, 3.0, h, ["9:16"], cfg)
    assert len(probs) == 1 and probs[0].mean > 0.9 and "rider" in probs[0].message()
    assert rider_problems("c2", road, 0.0, 3.0, h, ["9:16"], cfg) == []


def test_wide_format_needs_its_own_narrower_view():
    cfg = Config()
    h = turning(rate=0.0, start=0.0)
    shared = [Keyframe(t=0.0, yaw=0, pitch=-15, fov=62)]
    probs = rider_problems("c1", path(shared), 0.0, 3.0, h, ["9:16", "16:9"], cfg)
    assert [p.aspect for p in probs] == ["16:9"] and 'overrides["16:9"]' in probs[0].message()
    narrow = path(shared, {"16:9": [Keyframe(t=0.0, yaw=0, pitch=-15, fov=36)]})
    assert rider_problems("c1", narrow, 0.0, 3.0, h, ["9:16", "16:9"], cfg) == []


def test_rider_mode():
    ok = turning()
    assert rider_mode(Config(), {"s": ok}) is True
    assert rider_mode(Config(), {}) is False
    assert rider_mode(Config.model_validate({"camera": {"rider": "allow"}}), {"s": ok}) is False
    assert rider_mode(Config.model_validate({"camera": {"rider": "avoid"}}), {}) is True


def test_fit_formats_narrows_only_the_format_that_shows_the_rider():
    from editz.rider import fit_formats
    cfg = Config()
    h = turning(rate=0.0, start=0.0)
    shared = path([Keyframe(t=0.0, yaw=0, pitch=-15, fov=62)])
    fitted = fit_formats("c1", shared, 0.0, 3.0, h, ["9:16", "16:9"], cfg)
    assert fitted.keyframes == shared.keyframes and set(fitted.overrides) == {"16:9"}
    assert fitted.overrides["16:9"][0].fov < 62
    assert rider_problems("c1", fitted, 0.0, 3.0, h, ["9:16", "16:9"], cfg) == []
    own = path(shared.keyframes, {"16:9": [Keyframe(t=0.0, yaw=0, pitch=-25, fov=62)]})
    narrowed = fit_formats("c1", own, 0.0, 3.0, h, ["9:16", "16:9"], cfg).overrides["16:9"]
    assert narrowed[0].pitch == -25 and narrowed[0].fov < 62  # its own override, narrowed
    fine = path(shared.keyframes, {"16:9": [Keyframe(t=0.0, yaw=0, pitch=-15, fov=30)]})
    assert fit_formats("c1", fine, 0.0, 3.0, h, ["9:16", "16:9"], cfg).overrides == fine.overrides


def test_a_vehicle_mount_counts_the_bikes_own_bars_as_ego():
    """#65: on the owner's ride YOLO boxed the bike's own bars/tank as an 86 x 51 degree 'motorcycle'; #58's rule
    (70 x 55) let it through, so a narrowed 16:9 was refused for 'losing' it."""
    from editz.captions import is_ego
    from editz.track import SubjectTrack

    def track(w, h):
        return SubjectTrack.model_validate({"id": 8, "label": "motorcycle", "score": 0.7, "samples": [
            {"t": 0.0, "yaw": -89.0, "pitch": -30.0, "w_deg": w, "h_deg": h, "conf": 0.7}]})

    bars, car = track(86, 51), track(25, 15)
    assert not is_ego(bars) and is_ego(bars, vehicle=True)
    assert not is_ego(car, vehicle=True)
    assert is_ego(track(95, 86)) and is_ego(track(95, 86), vehicle=True)


def test_fit_formats_turns_a_wide_diagonal_back_towards_forward():
    """The acceptance run's c06: a 28-degree right diagonal passes in 9:16 but its 16:9 sees the arm at any fov."""
    from editz.rider import fit_formats
    cfg = Config()
    h = turning(rate=0.0, start=-40.0)
    diag = path([Keyframe(t=0.0, yaw=-12, pitch=6, fov=60), Keyframe(t=2.3, yaw=-12, pitch=2, fov=60)])
    assert rider_problems("c06", diag, 0.0, 2.3, h, ["9:16"], cfg) == []
    fitted = fit_formats("c06", diag, 0.0, 2.3, h, ["9:16", "16:9"], cfg)
    assert rider_problems("c06", fitted, 0.0, 2.3, h, ["9:16", "16:9"], cfg) == []
    assert fitted.keyframes == diag.keyframes and -40 < fitted.overrides["16:9"][0].yaw < -12
