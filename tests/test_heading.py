"""editz.heading: the bike-forward estimate (issue #65) on synthetic world-stabilised footage."""
import numpy as np
import pytest

from editz import heading as hd

W, H = hd.WIDTH, hd.HEIGHT
YAW = (np.arange(W) + 0.5) * 360 / W - 180
PITCH = 90 - (np.arange(H) + 0.5) * 180 / H


def ego_template(rng: np.random.Generator) -> tuple[np.ndarray, np.ndarray]:
    """A rig that rides along, in bike coordinates (forward at yaw 0): a tank ahead and below, the rider behind and
    their arms to the sides; mirror-symmetric about the bike's axis. Returns (rgb, mask)."""
    y, p = np.meshgrid(YAW, PITCH)
    a = np.abs(y)
    tank = (a < 30) & (p < -30)
    rider = (a > 110) & (p < 60)
    arms = (a > 55) & (a < 110) & (p > -15) & (p < 10)
    mask = tank | rider | arms
    img = np.zeros((H, W, 3))
    img[tank] = (220, 205, 170)
    img[rider] = (230, 170, 40)
    img[arms] = (240, 180, 60)
    stripes = (np.sin(np.radians(a) * 9) > 0) & rider  # a strap and folds: texture to match on
    img[stripes] = (30, 30, 30)
    texture = rng.normal(0, 25, (H, W // 2, 3))
    img += np.concatenate([texture, texture[:, ::-1]], 1) * mask[..., None]  # symmetric texture
    return img, mask


def render(template: np.ndarray, mask: np.ndarray, forward: float, rng: np.random.Generator) -> np.ndarray:
    """One world-stabilised frame: fresh world texture, the rig turned to `forward`."""
    world = rng.integers(40, 200, (H, W, 3)).astype(float)
    shift = int(round(forward * W / 360))
    rig, m = np.roll(template, shift, axis=1), np.roll(mask, shift, axis=1)
    return np.where(m[..., None], rig, world).clip(0, 255).astype(np.uint8)


@pytest.fixture
def ride():
    rng = np.random.default_rng(7)
    times = np.arange(0, 60, 1 / hd.SAMPLE_FPS)
    truth = 5 + 70 * np.sin(times / 9) - 40 * (times > 30)  # wanders, and a quick turn at 30 s
    template, mask = ego_template(rng)
    frames = np.stack([render(template, mask, f, rng) for f in truth])
    return times, truth, frames


def errors(a, b):
    return np.abs((np.asarray(a) - np.asarray(b) + 180) % 360 - 180)


def test_template_corrects_a_drifting_gyro(ride):
    times, truth, frames = ride
    # the gyro sees the turns (with the stabiliser's sign: heading = -integral) but drifts off by 30 degrees
    gyro_t = np.arange(0, 60, 0.001)
    gyro = (gyro_t, -(np.interp(gyro_t, times, truth) + 0.5 * gyro_t))
    forward, conf, method, notes = hd.estimate(frames, times, gyro)
    assert method == "gyro+template" and notes == []
    assert np.median(errors(forward, truth)) < 4 and np.percentile(errors(forward, truth), 95) < 15
    assert np.median(conf) > hd.MIN_CONFIDENCE


def test_inverted_gyro_sign_is_detected(ride):
    times, truth, frames = ride
    gyro_t = np.arange(0, 60, 0.001)
    forward, _, _, notes = hd.estimate(frames, times, (gyro_t, np.interp(gyro_t, times, truth)))
    assert notes == ["gyro yaw sign is inverted for this camera"]
    assert np.median(errors(forward, truth)) < 4


def test_forward_is_the_axis_end_nearest_the_start(ride):
    times, truth, frames = ride
    gyro_t = np.arange(0, 60, 0.001)
    forward, *_ = hd.estimate(frames, times, (gyro_t, -np.interp(gyro_t, times, truth)))
    assert errors(forward[0], truth[0]) < 10  # not the rider's back, 180 degrees away


def test_yaw_from_imu_integrates_about_gravity():
    t = np.arange(0, 10, 0.001)
    accel = np.tile([0.0, 0.0, 9.8], (len(t), 1))  # z is up
    gyro = np.tile([0.3, 0.0, np.radians(10)], (len(t), 1))  # 10 deg/s about z; roll about x is ignored
    assert hd.yaw_from_imu(t, gyro, accel)[-1] == pytest.approx(100, abs=0.2)


def test_rider_share_forward_clear_back_full():
    w, h = 1080, 1920
    assert hd.rider_share(30, -10, 62, w, h, forward=30) == 0
    assert 0 < hd.rider_share(30, -40, 62, w, h, forward=30) < 0.3  # looking down over the tank: the knees
    assert hd.rider_share(210, -10, 62, w, h, forward=30) == 1
    assert hd.rider_share(30 + 90, 0, 62, w, h, forward=30) > 0.5  # the arm
    # uncertainty: the worst of forward +- u
    assert hd.rider_share(30 + 20, -5, 62, w, h, forward=30, uncertainty=25) > hd.rider_share(
        30 + 20, -5, 62, w, h, forward=30)


def test_uncertainty_grows_in_fast_turns():
    forward = np.array([0, 0, 0, 0, 20, 40, 60, 60, 60, 60], float)
    u = hd.uncertainty(forward, np.full(10, 0.8))
    assert u[0] == hd.BASE_UNCERTAINTY and u[5] > 2 * hd.BASE_UNCERTAINTY and u.max() <= hd.MAX_UNCERTAINTY
    assert hd.uncertainty(forward, np.full(10, 0.1))[0] > hd.BASE_UNCERTAINTY  # a weak match is unsure too


def test_heading_interpolates_the_short_way():
    h = hd.Heading("s", [0.0, 1.0], [170.0, -170.0], [0.9, 0.9], [5.0, 5.0], True, "gyro+template", [])
    assert float(h.forward_at(0.5)) == pytest.approx(180, abs=1e-6) or float(h.forward_at(0.5)) == pytest.approx(
        -180, abs=1e-6)
    s = h.summary(0.0, 1.0, step=0.5)
    assert s["t"] == [0.0, 0.5, 1.0] and len(s["forward_yaw"]) == 3
