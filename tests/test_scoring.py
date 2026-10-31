import numpy as np
import pytest

from editz.config import CandidatesConfig, Weights
from editz.scoring import (
    Window, classify, combine, effective_weights, fit_window, local_maxima, pick_windows, robust_scale, smooth,
    window_means,
)
from editz.signals import Telemetry

CFG = CandidatesConfig()


def test_spec_default_weights():
    assert CFG.travel == Weights(gyro=0.15, speed=0.15, scene=0.30, look=0.40)
    assert CFG.action == Weights(gyro=0.35, speed=0.25, scene=0.20, look=0.20)


def test_classify():
    assert classify(Telemetry(median_speed=6.0, gyro_var=0.1), CFG)[0] == "action"
    assert classify(Telemetry(median_speed=1.0, gyro_var=0.9), CFG)[0] == "action"
    kind, reason = classify(Telemetry(), CFG)
    assert kind == "travel" and "n/a" in reason
    assert classify(Telemetry(median_speed=9.0), CandidatesConfig(content_type="travel"))[0] == "travel"


def test_a_vehicle_mount_is_action_by_sustained_motion():
    """#46: the owner's motorbike rides (no GPS): gyro variance 0.20 / 0.08 but the calmest seconds still turn at
    0.30 / 0.26 rad/s. A handheld shot with still moments stays travel."""
    rng = np.random.default_rng(1)
    ride = Telemetry(gyro_rms=rng.uniform(0.26, 0.55, 88), gyro_var=0.08)
    kind, reason = classify(ride, CFG)
    assert kind == "action" and "sustained motion" in reason
    handheld = Telemetry(gyro_rms=np.r_[np.full(30, 0.03), rng.uniform(0.2, 0.9, 60)], gyro_var=0.15)
    kind, reason = classify(handheld, CFG)
    assert kind == "travel" and "sustained motion 0.03" in reason
    assert classify(Telemetry(gyro_rms=np.full(5, 0.5)), CFG)[0] == "travel"  # too short to tell


def test_effective_weights_drop_missing_signals():
    w = effective_weights(CFG.travel, {"scene", "look", "gyro", "speed"})
    assert w == pytest.approx({"gyro": 0.15, "speed": 0.15, "scene": 0.30, "look": 0.40})
    w = effective_weights(CFG.travel, {"scene", "look"})
    assert w == pytest.approx({"scene": 0.3 / 0.7, "look": 0.4 / 0.7})
    assert effective_weights(Weights(gyro=0, speed=0, scene=0, look=0), {"scene", "look"}) == {"scene": 0.5, "look": 0.5}


def test_robust_scale():
    assert robust_scale([np.arange(101.0), None]) == pytest.approx(95.0)
    assert robust_scale([]) == 1.0 and robust_scale([np.zeros(5)]) == 1.0


def test_smooth_keeps_level_and_spreads_spikes():
    assert smooth(np.ones(5), 3).tolist() == [1, 1, 1, 1, 1]
    assert smooth(np.array([0, 0, 3.0, 0, 0]), 3) == pytest.approx([0, 1, 1, 1, 0])
    assert smooth(np.array([1.0, 2.0]), 1).tolist() == [1, 2]
    assert len(smooth(np.zeros(4), 4)) == 4  # even windows become odd


def test_combine():
    out = combine({"scene": np.array([1.0, 0.0]), "look": np.array([0.5, 1.0])}, {"scene": 0.5, "look": 0.5})
    assert out.tolist() == [0.75, 0.5]


def test_local_maxima_and_fit():
    assert local_maxima(np.array([0, 1, 1, 0.5, 2, 0])) == [2, 4]
    assert fit_window(3, 20, 10.5, 30, 2, 8) == (6.5, 14.5)
    assert fit_window(5, 6, 5.5, 30, 2, 8) == (4.5, 6.5)
    assert fit_window(0, 1, 0.5, 30, 2, 8) == (0.0, 2.0)
    assert fit_window(11, 12, 11.5, 12, 2, 8) == (10.0, 12.0)
    assert fit_window(0, 1, 0.5, 1.5, 2, 8) == (0.0, 1.5)  # clip shorter than min_len


def test_pick_windows_two_peaks():
    s = np.zeros(30)
    s[5:8] = [0.6, 0.9, 0.6]  # peak at second 6
    s[20:23] = [0.5, 0.7, 0.5]  # peak at second 21; its neighbours stay above 0.7 * 0.7
    ws = pick_windows(s, 30.0, 2.0, 8.0, 0.7)
    assert ws == [Window(5.5, 7.5, 6.5, 0.9), Window(20.0, 23.0, 21.5, 0.7)]


def test_pick_windows_long_plateau_is_capped():
    s = np.full(20, 0.5)
    s[10] = 0.6
    ws = pick_windows(s, 20.0, 2.0, 8.0, 0.7)
    assert ws[0] == Window(6.5, 14.5, 10.5, 0.6)  # whole clip qualifies: capped to 8 s around the peak
    assert all(w.out_s - w.in_s <= 8.0 for w in ws)


def test_pick_windows_suppresses_overlaps():
    s = np.array([0, 0.8, 0.7, 0.75, 0, 0, 0, 0, 0, 0.0])
    ws = pick_windows(s, 10.0, 2.0, 8.0, 0.7)
    assert [w.peak_s for w in ws] == [1.5]


def test_window_means():
    sig = {"scene": np.array([0, 1, 1, 0.0])}
    assert window_means(sig, Window(1.0, 3.0, 2.5, 1.0)) == {"scene": 1.0}
    assert window_means(sig, Window(0.5, 2.5, 1.5, 1.0)) == {"scene": pytest.approx(0.6667, abs=1e-4)}


def test_pick_windows_does_not_climb_into_a_higher_peak():
    s = np.array([0, 0, 0.9, 0.85, 0.5, 0.45, 0.55, 0.5, 0, 0, 0, 0.0])
    ws = pick_windows(s, 12.0, 2.0, 8.0, 0.7)
    assert ws[0] == Window(2.0, 4.0, 2.5, 0.9)  # 0.85 >= 0.63 joins; 0.5 does not
    assert ws[1] == Window(4.0, 8.0, 6.5, 0.55)  # grows over 0.45-0.5 but not up into 0.85


def test_robust_scale_and_combine_survive_non_finite():
    assert robust_scale([np.array([1.0, np.nan, np.inf, 3.0, 2.0])]) == pytest.approx(np.percentile([1, 3, 2], 95))
    assert robust_scale([np.array([np.nan, np.inf])]) == 1.0
    out = combine({"a": np.array([1.0, np.nan, np.inf])}, {"a": 1.0})
    assert out.tolist() == [1.0, 0.0, 0.0]


def test_local_maxima_plateaus():
    assert local_maxima(np.array([0, 1, 2, 2, 1, 0.0])) == [3]            # interior plateau: last index
    assert local_maxima(np.array([2, 1, 1.0])) == [0]                      # flat DESCENDING tail is not a peak
    assert local_maxima(np.array([0, 1, 1.0])) == [2]                      # flat ascending tail at the end is
    assert local_maxima(np.array([1, 1, 0.5])) == [1]                      # plateau at the start
    assert local_maxima(np.array([0, 2, 1, 1 + 1e-16, 1 - 1e-16])) == [1]  # ULP noise on a tail


def test_local_maxima_ignores_ulp_noise_on_a_descending_tail():
    # the probe's smoothed scores: the last two bins differ by ~3 ULP on one platform and are equal on another
    base = [0.0857, 0.0857, 0.0857, 0.383, 0.541, 0.7032, 0.569, 0.5486, 0.4265, 0.3037, 0.2062]
    a = np.array(base + [0.2062])
    b = np.array(base + [0.2062 - 8.33e-17])
    c = np.array(base + [0.2062 + 8.33e-17])
    assert local_maxima(a) == local_maxima(b) == local_maxima(c) == [5]
