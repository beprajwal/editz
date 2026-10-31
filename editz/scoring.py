"""Candidate scoring maths (no media): content type, weights, smoothing, peak-picked windows.

score(t) = w_gyro*gyro_energy + w_speed*gps_speed_peak + w_scene*scene_change + w_look*look_appeal
per second, each signal in 0..1, weights from [candidates.travel] / [candidates.action]. A signal a
source doesn't have (no telemetry, no GPS fix) is dropped and the remaining weights are rescaled to
sum to 1, so footage without GPS isn't ranked below footage with it.
"""
from dataclasses import dataclass

import numpy as np

from editz.config import CandidatesConfig, Weights
from editz.signals import Telemetry

SIGNALS = ("gyro", "speed", "scene", "look")


def classify(tel: Telemetry, cfg: CandidatesConfig) -> tuple[str, str]:
    """('travel' | 'action', reason). Sustained speed or gyro variance above a threshold means action."""
    if cfg.content_type != "auto":
        return cfg.content_type, "set by [candidates] content_type"
    if tel.median_speed is not None and tel.median_speed >= cfg.action_speed_mps:
        return "action", f"median speed {tel.median_speed:.1f} m/s >= {cfg.action_speed_mps:g}"
    if tel.gyro_var is not None and tel.gyro_var >= cfg.action_gyro_var:
        return "action", f"gyro variance {tel.gyro_var:.2f} >= {cfg.action_gyro_var:g}"
    sustained = sustained_motion(tel)
    if sustained is not None and sustained >= cfg.action_gyro_sustained:
        return "action", (f"sustained motion: the calmest 10% of seconds still turn at {sustained:.2f} rad/s "
                          f">= {cfg.action_gyro_sustained:g} (a vehicle mount)")
    speed = "n/a" if tel.median_speed is None else f"{tel.median_speed:.1f} m/s"
    var = "n/a" if tel.gyro_var is None else f"{tel.gyro_var:.2f}"
    calm = "n/a" if sustained is None else f"{sustained:.2f}"
    return "travel", (f"median speed {speed}, gyro variance {var}, sustained motion {calm}: below action "
                      "thresholds")


def sustained_motion(tel: Telemetry) -> float | None:
    """10th percentile of the per-second gyro RMS (rad/s): how much the calmest seconds still move."""
    if tel.gyro_rms is None or len(tel.gyro_rms) < 10:
        return None
    return float(np.percentile(tel.gyro_rms, 10))


def effective_weights(weights: Weights, available: set[str]) -> dict[str, float]:
    raw = {k: getattr(weights, k) for k in SIGNALS if k in available}
    total = sum(raw.values())
    if total <= 0:
        return {k: 1 / len(raw) for k in raw}
    return {k: v / total for k, v in raw.items()}


def robust_scale(arrays: list[np.ndarray]) -> float:
    """95th percentile across every source's samples (1.0 if there is nothing to scale)."""
    present = [np.asarray(a, dtype=np.float64) for a in arrays if a is not None and len(a)]
    if not present:
        return 1.0
    values = np.concatenate(present)
    values = values[np.isfinite(values)]  # NaN/inf would otherwise turn the percentile into NaN
    if not len(values):
        return 1.0
    p95 = float(np.percentile(values, 95))
    return p95 if p95 > 0 else 1.0


def smooth(x: np.ndarray, window: int) -> np.ndarray:
    """Centred moving average over `window` seconds (made odd); edges average what exists."""
    x = np.asarray(x, dtype=np.float64)
    if window <= 1 or len(x) == 0:
        return x
    half = window // 2
    sums = np.concatenate([[0.0], np.cumsum(x)])
    idx = np.arange(len(x))
    lo, hi = np.maximum(0, idx - half), np.minimum(len(x), idx + half + 1)
    return (sums[hi] - sums[lo]) / (hi - lo)


def combine(signals: dict[str, np.ndarray], weights: dict[str, float]) -> np.ndarray:
    n = len(next(iter(signals.values())))
    out = np.zeros(n)
    for k, w in weights.items():
        out += w * np.nan_to_num(np.asarray(signals[k], dtype=np.float64), nan=0.0, posinf=0.0, neginf=0.0)
    return out


@dataclass(frozen=True)
class Window:
    in_s: float
    out_s: float
    peak_s: float
    score: float


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= 1e-9 * max(1.0, abs(a))


def local_maxima(s: np.ndarray) -> list[int]:
    """Peaks of s. A run of (numerically) equal values is one plateau: it is a peak only if it is strictly higher than
    both neighbours outside the run (an array edge counts as lower), and it is reported at its last index.
    Equality is tolerant (1e-9 relative) so float noise (e.g. a few ULP from another FFmpeg build) cannot turn the
    end of a flat descending tail into a peak."""
    n = len(s)
    peaks: list[int] = []
    start = 0
    while start < n:
        end = start
        while end + 1 < n and _close(s[end + 1], s[end]):
            end += 1
        if (s[end] > 0 and (start == 0 or s[start - 1] < s[start]) and (end == n - 1 or s[end + 1] < s[end])):
            peaks.append(end)
        start = end + 1
    return peaks


def fit_window(lo: float, hi: float, peak: float, duration: float, min_len: float, max_len: float) -> tuple[float, float]:
    """Clamp [lo, hi) to min_len..max_len around the peak, inside [0, duration]."""
    a, b = lo, hi
    if b - a > max_len:
        a = min(max(lo, peak - max_len / 2), hi - max_len)
        b = a + max_len
    if b - a < min_len:
        a = peak - min_len / 2
        b = a + min_len
    if a < 0:
        a, b = 0.0, b - a
    if b > duration:
        a, b = a - (b - duration), duration
    return max(0.0, a), b


def pick_windows(s: np.ndarray, duration: float, min_len: float, max_len: float, frac: float) -> list[Window]:
    """Peaks in descending score; each grows while frac * peak <= score <= peak (it never climbs into a
    higher neighbour), then is clamped to min_len..max_len.

    A peak inside an accepted window, or a window overlapping one by more than half its length, is dropped.
    """
    n = len(s)
    accepted: list[Window] = []
    for i in sorted(local_maxima(s), key=lambda i: (-s[i], i)):
        thr = frac * s[i]
        lo = hi = i
        while lo > 0 and thr <= s[lo - 1] <= s[i]:
            lo -= 1
        while hi < n - 1 and thr <= s[hi + 1] <= s[i]:
            hi += 1
        peak = (i + min(i + 1.0, duration)) / 2
        a, b = fit_window(float(lo), float(hi + 1), peak, duration, min_len, max_len)
        if any(w.in_s <= peak < w.out_s or min(b, w.out_s) - max(a, w.in_s) > 0.5 * (b - a) for w in accepted):
            continue
        accepted.append(Window(round(a, 3), round(b, 3), round(peak, 3), round(float(s[i]), 4)))
    return accepted


def window_means(signals: dict[str, np.ndarray], w: Window) -> dict[str, float]:
    lo, hi = int(np.floor(w.in_s)), max(int(np.ceil(w.out_s)), int(np.floor(w.in_s)) + 1)
    return {k: round(float(np.mean(v[lo:hi])), 4) for k, v in signals.items()}
