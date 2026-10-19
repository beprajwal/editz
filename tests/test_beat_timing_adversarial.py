"""Ground-truth timing checks for the NumPy beat tracker; tiny in-memory audio, no external tools."""
import os
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from editz.beats import HOP, SR, analyse  # noqa: E402


def clicks(kind):
    truth = np.arange(0.5, 16.0, 0.5)
    y = np.zeros(SR * 16, dtype=np.float32)
    if kind == "impulse":
        hit = np.array([1.0], dtype=np.float32)
    else:
        t = np.arange(round(0.04 * SR)) / SR
        hit = np.random.default_rng(7).standard_normal(len(t)) * np.exp(-150 * t)
        hit = (hit / np.abs(hit).max()).astype(np.float32)
    for stamp in truth:
        index = round(stamp * SR)
        y[index:index + len(hit)] += hit
    return y, truth


@pytest.mark.parametrize("kind", ["impulse", "percussive"])
def test_beat_grid_has_no_systematic_lead_larger_than_one_analysis_hop(kind):
    y, truth = clicks(kind)
    info = analyse(y, "synthetic-ground-truth", backend="editz")
    grid = np.array(info.beats)
    assert abs(info.bpm - 120.0) < 0.5
    assert len(grid) >= len(truth) - 1
    nearest = np.argmin(np.abs(grid[:, None] - truth[None, :]), axis=1)
    errors = grid - truth[nearest]
    median = float(np.median(errors))
    assert abs(median) <= HOP / SR, (
        f"{kind}: BPM={info.bpm}, {len(grid)} beats, median signed timing error={median:.6f}s, "
        f"range=[{errors.min():.6f},{errors.max():.6f}]s; "
        f"{int((np.abs(errors) > 1 / 30).sum())}/{len(grid)} exceed one 30fps frame; "
        f"hop={HOP / SR:.6f}s. The grid systematically anticipates the known onsets."
    )
