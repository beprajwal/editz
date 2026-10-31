"""Audio QA of the sfx bus (v0.9, issue #95): how loud the cues sit against the music, and where they pile up.

Loudness is ITU-R BS.1770 short-term loudness (K-weighted, 3 s window) measured in NumPy on the bus and on the
music bed as they enter the mix (bed at its mix gain, before ducking; bus at its level, before its limiter). The
K-weighting is applied as its magnitude response in the frequency domain: power over a 3 s window doesn't depend
on phase. For every cue, compose.json gets the bus's and the music's short-term loudness around the cue's peak; a
cue more than OVER_MUSIC_LU above the music is a QA issue (it jumps out of the mix), and so are two cues that
overlap by more than OVERLAP_SHARE of the shorter one (mud), counting each sound's body (within 12 dB of its
peak), not its decaying tail.
"""
import math

import numpy as np

SR = 48000
WINDOW_S = 3.0
OVER_MUSIC_LU = 6.0
OVERLAP_SHARE = 0.5
SILENT_LUFS = -70.0

# BS.1770-4 K-weighting at 48 kHz: high shelf, then the RLB high-pass
_SHELF = ([1.53512485958697, -2.69169618940638, 1.19839281085285], [1.0, -1.69065929318241, 0.73248077421585])
_RLB = ([1.0, -2.0, 1.0], [1.0, -1.99004745483398, 0.99007225036621])


def _response(b, a, n: int) -> np.ndarray:
    w = np.exp(-1j * np.pi * np.arange(n // 2 + 1) / (n // 2))
    return np.abs(np.polyval(b[::-1], w) / np.polyval(a[::-1], w))


def k_weighted_power(x: np.ndarray) -> np.ndarray:
    """Per-sample K-weighted power summed over channels: (n,)."""
    x = x if x.ndim == 2 else x[None, :]
    n = x.shape[-1]
    if n < 2:
        return np.zeros(n)
    h = _response(*_SHELF, n) * _response(*_RLB, n)
    y = np.fft.irfft(np.fft.rfft(x, axis=-1) * h, n, axis=-1)
    return (y ** 2).sum(axis=0)


def short_term(power: np.ndarray, t: float) -> float:
    """Short-term loudness (LUFS) of the 3 s window centred on t (clipped to the signal)."""
    n = len(power)
    half = int(WINDOW_S * SR / 2)
    c = int(round(t * SR))
    a, b = max(0, c - half), min(n, c + half)
    if b <= a:
        return SILENT_LUFS
    ms = float(power[a:b].sum()) / (2 * half)  # a window cut by the reel's edge is quieter, like a meter's
    return max(SILENT_LUFS, -0.691 + 10 * math.log10(ms)) if ms > 0 else SILENT_LUFS


def check(cues, bus: np.ndarray, music: np.ndarray | None, duration_s: float) -> dict:
    """`cues`: editz.sfxbus.BusCue (time order); `bus`/`music`: (2, n) at their mix levels. Returns the report:
    per-cue loudness, the bus's loudest short-term moment, the overlaps and the QA issues."""
    pb = k_weighted_power(bus)
    pm = k_weighted_power(music) if music is not None else None
    rows, issues = [], []
    for c in cues:
        t = min(max(c.start_s + c.peak_s, 0.0), duration_s)
        fx = short_term(pb, t)
        mu = short_term(pm, t) if pm is not None else None
        over = None if mu is None or mu <= SILENT_LUFS else round(fx - mu, 2)
        rows.append({"index": c.index, "ref": c.ref, "peak_s": round(t, 3), "short_term_lufs": round(fx, 2),
                     "music_short_term_lufs": None if mu is None else round(mu, 2), "over_music_lu": over})
        if over is not None and over > OVER_MUSIC_LU:
            issues.append({"time_s": round(t, 3), "issue": f"sfx {c.ref.split('#')[0]} at {t:.2f}s is {over:.1f} LU "
                                                           f"louder than the music (short-term); lower its gain_db"})
    overlaps = []
    for i, a in enumerate(cues):
        for b in cues[i + 1:]:
            (a0, a1), (b0, b1) = a.body_s, b.body_s
            lo, hi = max(a0, b0, 0.0), min(a1, b1, duration_s)
            shorter = min(min(a1, duration_s) - max(a0, 0.0), min(b1, duration_s) - max(b0, 0.0))
            if hi <= lo or shorter <= 0:
                continue
            share = (hi - lo) / shorter
            if share > OVERLAP_SHARE:
                overlaps.append({"a": a.index, "b": b.index, "from_s": round(lo, 3), "to_s": round(hi, 3),
                                 "share": round(share, 3)})
                issues.append({"time_s": round(lo, 3), "issue": f"sfx {a.ref.split('#')[0]} and {b.ref.split('#')[0]} "
                                                                f"overlap {share:.0%} from {lo:.2f}s (mud); drop or "
                                                                "move one"})
    n = len(pb)
    step = SR // 10
    bus_max = max((short_term(pb, k / SR) for k in range(0, n, step)), default=SILENT_LUFS)
    return {"loudness": rows, "bus_max_short_term_lufs": round(bus_max, 2), "overlaps": overlaps, "issues": issues}
