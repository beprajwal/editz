"""Beat times against sample-accurate ground truth: signed error, not just BPM or a +-70 ms F-measure."""
import wave
from pathlib import Path

import numpy as np
import pytest
from media import needs_ffmpeg

from editz.beats import SR, analyse, beats_for

FRAME_30FPS = 1 / 30


def _hits(sr: int, kind: str, truth: np.ndarray, seconds: float) -> np.ndarray:
    y = np.zeros(int(sr * seconds), dtype=np.float32)
    if kind == "impulse":
        hit = np.array([1.0], dtype=np.float32)
    else:
        t = np.arange(round(0.04 * sr)) / sr
        hit = np.random.default_rng(7).standard_normal(len(t)) * np.exp(-150 * t)
        hit = (hit / np.abs(hit).max()).astype(np.float32)
    for stamp in truth:
        i = round(stamp * sr)
        y[i:i + len(hit)] += hit
    return y


def _check(grid, truth) -> None:
    grid = np.asarray(grid)
    assert len(grid) >= len(truth) - 2
    errors = grid - truth[np.argmin(np.abs(grid[:, None] - truth[None, :]), axis=1)]
    assert abs(float(np.median(errors))) <= 0.005, f"median {np.median(errors) * 1000:.1f} ms"
    assert np.mean(np.abs(errors) <= FRAME_30FPS) >= 0.95


@pytest.mark.parametrize("kind", ["impulse", "percussive"])
@pytest.mark.parametrize("start", [0.5, 0.37])  # a click track whose first hit is off the frame grid
def test_beats_sit_on_the_sample_accurate_onsets(kind, start):
    truth = np.arange(start, 16.0, 0.5)
    info = analyse(_hits(SR, kind, truth, 16.0), "gt", backend="editz")
    _check(info.beats, truth)
    assert abs(info.bpm - 120.0) <= 0.5


@needs_ffmpeg
@pytest.mark.parametrize("rate", [44100, 48000])
@pytest.mark.parametrize("kind", ["impulse", "percussive"])
def test_timing_survives_decoding_from_other_sample_rates(tmp_path: Path, rate: int, kind: str):
    truth = np.arange(0.5, 16.0, 0.5)
    y = _hits(rate, kind, truth, 16.0)
    path = tmp_path / f"{kind}{rate}.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.clip(y, -1, 1) * 32767).astype("<i2").tobytes())
    info = beats_for(path, tmp_path / "cache", backend="editz")
    _check(info.beats, truth)
