"""Plan 5: one camera path, every output format (editz.camera.lens)."""
import hashlib
import json
import subprocess

import numpy as np
import pytest
from media import needs_ffmpeg

from editz.camera import MAX_H_FOV, Pose, capped_frames, frame_point, lens, path_for, poses_for, sendcmd_script, v360_filter
from editz.edit import CameraPath
from editz.views import angles_to_equirect

SID = "VID_20261012_101500_007"
PAN = {"space": "stitched", "source": SID, "smoothing_s": 0.25,
       "keyframes": [{"t": 0, "yaw": -30, "pitch": 5, "fov": 75, "ease": "ease"},
                     {"t": 1.0, "yaw": 40, "pitch": -10, "fov": 60}]}


def test_9x16_is_byte_identical_to_before_plan_5():
    """Golden values printed by the pre-Plan-5 code (main @ 2afb502) for this path at 216x384."""
    poses = poses_for(CameraPath.model_validate_json(json.dumps(PAN)), [k / 10 for k in range(12)], 10.0, 0.05)
    assert v360_filter(poses[0], 216, 384, "line") == (
        "v360@cam=e:flat:yaw=-18.75:pitch=2.6:roll=0:d_fov=112.5609:w=216:h=384:reset_rot=1:interp=line")
    script = sendcmd_script(poses, 10.0, 216, 384)
    assert script.splitlines()[3] == "0.350000 v360@cam yaw -0.7, v360@cam pitch -1.3, v360@cam d_fov 108.6924;"
    assert hashlib.sha256(script.encode()).hexdigest() == (
        "3d9d9dd749c628ed5c9a1e9757fd45fbfaf2c2067d5f8e5ce4f855f6f20814f9")
    assert lens(70.0, 1080, 1920).h_fov == 70.0 == lens(70.0, 216, 384).h_fov and not lens(120.0, 1080, 1920).capped


@pytest.mark.parametrize(("size", "h", "v", "capped"), [
    ((1080, 1920), 70.0, 102.4479, False),   # 9:16, the reference
    ((1080, 1350), 89.7618, 102.4479, False),  # 4:5: same vertical field, wider
    ((1080, 1080), 102.4479, 102.4479, False),  # 1:1
    ((1440, 1080), 117.8621, 102.4479, False),  # 4:3: just under the cap
    ((1920, 1080), 120.0, 88.5072, True),      # 16:9: 131 degrees capped to 120, the vertical field narrows
    ((1080, 2160), 63.7968, 102.4479, False),  # 1:2: narrower than 9:16
])
def test_formats_keep_the_vertical_field_of_view(size, h, v, capped):
    got = lens(70.0, *size)
    assert (round(got.h_fov, 4), round(got.v_fov, 4), got.capped) == (h, v, capped)
    assert got.h_fov <= MAX_H_FOV + 1e-9


def test_cap_counts_frames_and_frame_point_follows_the_lens():
    poses = [Pose(0, 0, 40, 0), Pose(0, 0, 60, 0), Pose(0, 0, 70, 0)]
    assert capped_frames(poses, 1920, 1080) == 2 and capped_frames(poses, 1080, 1350) == 0
    # a point 10 degrees right of the centre, at the horizon: same angle, different pixels per format
    for w, h in ((1080, 1920), (1920, 1080), (1080, 1350)):
        u, v = frame_point(Pose(0, 0, 70, 0), w, h, 10.0, 0.0)
        half = np.tan(np.radians(lens(70, w, h).h_fov) / 2)
        assert (u, v) == pytest.approx((w / 2 * (1 + np.tan(np.radians(10)) / half), h / 2))


def test_path_for_uses_a_format_override():
    over = {**PAN, "overrides": {"16:9": [{"t": 0.0, "yaw": 90.0, "pitch": 0.0}]}}
    path = CameraPath.model_validate_json(json.dumps(over))
    assert path_for(path, "16:9").keyframes[0].yaw == 90.0 and path_for(path, "4:5") is path


def _render(vf: str, w: int, h: int, src: str) -> np.ndarray:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", src, "-frames:v", "1", "-vf",
                          vf + ",format=gray", "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(h, w).astype(float)


@needs_ffmpeg
@pytest.mark.parametrize("size", [(384, 216), (216, 270), (216, 216), (288, 216)])
def test_one_d_fov_command_frames_like_explicit_h_and_v(size):
    """v360 derives h_fov/v_fov from d_fov and the output aspect: the d_fov editz sends frames exactly what
    explicit h_fov/v_fov from lens() would (mean difference under 1/255 on a test pattern)."""
    w, h = size
    src = "testsrc2=s=960x480:d=1"
    pose = Pose(20.0, -5.0, 70.0, 0.0)
    got = _render(v360_filter(pose, w, h, "line"), w, h, src)
    ln = lens(pose.fov, w, h)
    want = _render(f"v360=e:flat:yaw=20:pitch=-5:h_fov={ln.h_fov:.4f}:v_fov={ln.v_fov:.4f}:w={w}:h={h}:interp=line",
                   w, h, src)
    assert np.abs(got - want).mean() < 1.0


@needs_ffmpeg
@pytest.mark.parametrize("size", [(216, 384), (384, 216), (216, 270), (216, 216), (288, 216), (192, 384)])
@pytest.mark.parametrize(("yaw", "pitch"), [(25.0, 0.0), (-25.0, 30.0), (0.0, -40.0)])
def test_off_centre_markers_land_where_frame_point_says(size, yaw, pitch):
    """Numerical projection per format, away from the centre (two subjects near the frame edges)."""
    w, h = size
    pose = Pose(0.0, 0.0, 70.0, 0.0)
    expected = frame_point(pose, w, h, yaw, pitch)
    x, y = angles_to_equirect(yaw, pitch, 1440, 720)
    src = f"color=c=black:s=1440x720:d=1,drawbox=x={round(x) - 2}:y={round(y) - 2}:w=4:h=4:c=white:t=fill"
    img = _render(v360_filter(pose, w, h, "line"), w, h, src)
    inside = expected is not None and 3 <= expected[0] <= w - 3 and 3 <= expected[1] <= h - 3
    ys, xs = np.nonzero(img > 60)
    assert bool(len(xs)) == inside, (size, yaw, pitch, expected)
    if inside:
        wts = img[ys, xs]
        centre = ((xs * wts).sum() / wts.sum() + 0.5, (ys * wts).sum() / wts.sum() + 0.5)
        assert centre == pytest.approx(expected, abs=1.5)
