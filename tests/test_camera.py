import json
import subprocess

import numpy as np
import pytest
from media import needs_ffmpeg

from editz.camera import (
    Pose, channel, d_fov, frame_point, poses_for, sendcmd_script, smooth, unwrap, v360_filter,
)
from editz.edit import CameraPath
from editz.views import angles_to_equirect

SID = "VID_20261012_101500_007"


def path(keyframes, smoothing_s=0.0) -> CameraPath:
    return CameraPath.model_validate_json(json.dumps(
        {"space": "stitched", "source": SID, "keyframes": keyframes, "smoothing_s": smoothing_s}))


def test_unwrap_takes_the_short_way_round():
    assert unwrap([170.0, -170.0, -150.0, 170.0]) == [170.0, 190.0, 210.0, 170.0]
    assert unwrap([]) == []


def test_channel_eases():
    t = np.array([0.0, 0.5, 1.0, 1.5, 2.0, 3.0])
    assert channel([0.0, 2.0], [0.0, 10.0], ["linear", "linear"], t).tolist() == [0, 2.5, 5, 7.5, 10, 10]
    assert channel([0.0, 2.0], [0.0, 10.0], ["hold", "linear"], t).tolist() == [0, 0, 0, 0, 10, 10]
    ease = channel([0.0, 2.0], [0.0, 10.0], ["ease", "linear"], np.array([0.0, 0.02, 1.0, 1.98, 2.0]))
    assert ease[2] == pytest.approx(5) and ease[1] < 0.01 and ease[3] > 9.99  # slow in, slow out
    assert channel([1.0], [7.0], ["smooth"], t).tolist() == [7.0] * 6


def test_smooth_interpolation_never_overshoots():
    times, values = [0.0, 1.0, 2.0, 3.0], [0.0, 10.0, 10.0, 30.0]
    t = np.linspace(0, 3, 301)
    v = channel(times, values, ["smooth"] * 4, t)
    assert v.min() >= 0 and v.max() <= 30 and np.all(np.diff(v) >= -1e-9)  # monotone data stays monotone
    assert v[np.searchsorted(t, 1.5)] == pytest.approx(10)  # flat between equal keyframes (no bulge)


def test_smoothing_is_zero_phase_and_keeps_constants():
    assert smooth(np.full(50, 3.0), 25, 0.5).tolist() == pytest.approx([3.0] * 50)
    step = np.r_[np.zeros(50), np.ones(50)]
    out = smooth(step, 25, 0.2)
    assert out[49] == pytest.approx(1 - out[50], abs=1e-6)  # symmetric about the step: no lag
    assert 0.3 < out[49] < 0.5 and out[0] == pytest.approx(0, abs=1e-3) and out[-1] == pytest.approx(1, abs=1e-3)
    assert smooth(step, 25, 0.0).tolist() == step.tolist()


def test_poses_wrap_across_the_seam_and_round():
    p = path([{"t": 1.0, "yaw": 170.0, "pitch": 0.0, "fov": 60.0, "ease": "linear"},
              {"t": 2.0, "yaw": -170.0, "pitch": 10.0, "fov": 80.0}])
    poses = poses_for(p, [1.0, 1.5, 2.0, 2.5])
    assert [q.yaw for q in poses] == [170.0, 180.0, -170.0, -170.0]
    assert [q.pitch for q in poses] == [0.0, 5.0, 10.0, 10.0] and poses[1].fov == 70.0
    assert poses[0] == Pose(170.0, 0.0, 60.0, 0.0)


def test_d_fov_and_filter():
    assert d_fov(90, 1080, 1920) == pytest.approx(127.7662, abs=1e-4)
    assert v360_filter(Pose(-12.5, 3.0, 90.0, 0.0), 1080, 1920, "cubic") == (
        "v360@cam=e:flat:yaw=-12.5:pitch=3:roll=0:d_fov=127.7662:w=1080:h=1920:reset_rot=1:interp=cubic")


def test_sendcmd_script_sends_only_changes_half_a_frame_early():
    poses = [Pose(0, 0, 70, 0), Pose(1, 0, 70, 0), Pose(1, 0, 70, 0), Pose(2, -1, 72, 0)]
    lines = sendcmd_script(poses, 25.0, 1080, 1920).splitlines()
    assert lines == [
        "0.020000 v360@cam yaw 1;",
        f"0.100000 v360@cam yaw 2, v360@cam pitch -1, v360@cam d_fov {d_fov(72, 1080, 1920):.4f};",
    ]
    assert sendcmd_script(poses[:1], 25.0, 1080, 1920) == ""


def test_frame_point_centre_roll_and_behind():
    pose = Pose(30.0, -10.0, 70.0, 0.0)
    assert frame_point(pose, 1080, 1920, 30.0, -10.0) == pytest.approx((540, 960))
    assert frame_point(pose, 1080, 1920, -150.0, 10.0) is None
    u0, v0 = frame_point(pose, 1080, 1920, 40.0, -10.0)
    u1, v1 = frame_point(Pose(30.0, -10.0, 70.0, 90.0), 1080, 1920, 40.0, -10.0)
    assert u0 > 540 and (u1, v1) == pytest.approx((540 - (960 - v0), 960 - (u0 - 540)))  # +roll: right goes up


@needs_ffmpeg
@pytest.mark.parametrize("pose", [Pose(40, 20, 90, 30), Pose(30, 5, 90, -30), Pose(30, 5, 60, 0),
                                  Pose(-170, 0, 80, 10)])
def test_frame_point_matches_ffmpeg(pose):
    """A dot drawn at (yaw 50, pitch 20) or (yaw 175, pitch 0) lands where frame_point predicts."""
    yaw, pitch = (175.0, 0.0) if pose.yaw < 0 else (50.0, 20.0)
    w, h = 1440, 720
    x, y = angles_to_equirect(yaw, pitch, w, h)
    src = f"color=c=black:s={w}x{h}:d=1,drawbox=x={round(x) - 2}:y={round(y) - 2}:w=4:h=4:c=white:t=fill"
    raw = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", src, "-frames:v", "1",
                          "-vf", v360_filter(pose, 640, 360, "line") + ",format=gray", "-f", "rawvideo", "-"],
                         capture_output=True, check=True)
    img = np.frombuffer(raw.stdout, np.uint8).reshape(360, 640).astype(float)
    ys, xs = np.nonzero(img > 60)
    wts = img[ys, xs]
    centre = ((xs * wts).sum() / wts.sum() + 0.5, (ys * wts).sum() / wts.sum() + 0.5)
    assert centre == pytest.approx(frame_point(pose, 640, 360, yaw, pitch), abs=1.5)


def test_pose_quantisation_cuts_commands():
    drift = [{"t": 0.0, "yaw": 10.0, "pitch": 0.0, "fov": 70.0, "ease": "linear"},
             {"t": 2.0, "yaw": 10.12, "pitch": 0.03, "fov": 70.0}]  # a tiny drift: 0.12 degrees over 2 s
    times = [k / 25 for k in range(51)]
    fine = poses_for(path(drift), times, 25.0, step=0.01)
    coarse = poses_for(path(drift), times, 25.0, step=0.05)
    assert len(sendcmd_script(coarse, 25.0, 1080, 1920).splitlines()) < len(sendcmd_script(fine, 25.0, 1080, 1920).splitlines())
    assert all(abs(p.yaw / 0.05 - round(p.yaw / 0.05)) < 1e-6 for p in coarse) and max(
        abs(a.yaw - b.yaw) for a, b in zip(fine, coarse)) <= 0.025 + 1e-9
