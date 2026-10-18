import subprocess

import numpy as np
import pytest
from media import needs_ffmpeg

from editz.views import (
    View, angles_to_equirect, angles_to_flat, equirect_to_angles, flat_to_angles, parse_size, wrap_yaw,
)


def test_wrap_yaw():
    assert [wrap_yaw(y) for y in (0, 180, -180, 190, -190, 540, 359.5)] == [0, 180, 180, -170, 170, 180, -0.5]


def test_v_fov_follows_aspect():
    assert View(0, 0, 90, 100, 100).v_fov == pytest.approx(90)
    assert View(0, 0, 90, 1080, 1920).v_fov == pytest.approx(121.28, abs=0.01)
    assert View(10, -5, 90, 640, 360).v360() == "v360=e:flat:yaw=10:pitch=-5:h_fov=90:v_fov=58.7155:w=640:h=360"


def test_equirect_angles_roundtrip():
    assert equirect_to_angles(1440, 240, 1920, 960) == (90.0, 45.0)
    assert angles_to_equirect(-90, -45, 1920, 960) == (480.0, 720.0)


@pytest.mark.parametrize("view", [View(30, -20, 90, 640, 360), View(-170, 35, 100, 640, 640), View(0, 0, 60, 1080, 1920)])
def test_flat_angles_roundtrip(view: View):
    for du, dv in [(0.5, 0.5), (0.1, 0.9), (0.95, 0.2)]:
        u, v = du * view.width, dv * view.height
        yaw, pitch = flat_to_angles(view, u, v)
        assert angles_to_flat(view, yaw, pitch) == pytest.approx((u, v), abs=1e-6)


def test_view_centre_and_behind():
    view = View(30, -20, 90, 640, 360)
    assert flat_to_angles(view, 320, 180) == pytest.approx((30, -20))
    assert angles_to_flat(view, -150, 20) is None


def test_parse_size():
    assert parse_size("1080x1920") == (1080, 1920)
    with pytest.raises(ValueError):
        parse_size("big")


@needs_ffmpeg
@pytest.mark.parametrize(("yaw", "pitch", "vy", "vp"), [(50, 20, 30, 10), (-120, -30, -100, -15), (170, 5, -170, 0)])
def test_projection_matches_ffmpeg(yaw, pitch, vy, vp):
    """A 4 px dot drawn at (yaw, pitch) lands where angles_to_flat predicts in ffmpeg's flat view."""
    w, h = 1440, 720
    x, y = angles_to_equirect(yaw, pitch, w, h)
    src = f"color=c=black:s={w}x{h}:d=1,drawbox=x={int(x) - 2}:y={int(y) - 2}:w=4:h=4:c=white:t=fill"
    view = View(vy, vp, 90, 640, 360)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", src, "-frames:v", "1",
                          "-vf", view.v360() + ",format=gray", "-f", "rawvideo", "-"], capture_output=True, check=True)
    img = np.frombuffer(raw.stdout, np.uint8).reshape(360, 640).astype(float)
    ys, xs = np.nonzero(img > 60)
    wts = img[ys, xs]
    centre = ((xs * wts).sum() / wts.sum() + 0.5, (ys * wts).sum() / wts.sum() + 0.5)
    assert flat_to_angles(view, *centre) == pytest.approx((yaw, pitch), abs=0.5)
