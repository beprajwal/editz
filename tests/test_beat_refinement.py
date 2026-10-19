"""Bounded in-memory background/boundary checks for e805572; no media or external tools."""
import numpy as np
import pytest

from editz.beatnp import analyse_audio
from editz.beats import HOP, SR, analyse


def synth(kind="percussive", duration=16.0, background="none", amplitude=0.0, frequency=55.0):
    truth = np.arange(0.5, 16.0, 0.5)
    n = max(round(duration * SR), round(truth[-1] * SR) + 1)
    whole_t = np.arange(n) / SR
    if background == "sine":
        y = amplitude * np.sin(2 * np.pi * frequency * whole_t + 0.4)
    elif background == "noise":
        y = amplitude * np.random.default_rng(99).standard_normal(n)
    else:
        y = np.zeros(n)
    if kind == "impulse":
        hit = np.array([1.0])
    elif kind == "kick":
        t = np.arange(round(0.25 * SR)) / SR
        hit = np.sin(2 * np.pi * (50 + 90 * np.exp(-30 * t)) * t) * np.exp(-12 * t)
    else:
        t = np.arange(round(0.04 * SR)) / SR
        hit = np.random.default_rng(7).standard_normal(len(t)) * np.exp(-150 * t)
    hit /= np.max(np.abs(hit))
    for stamp in truth:
        i = round(stamp * SR)
        end = min(n, i + len(hit))
        y[i:end] += hit[:end - i]
    return y.astype(np.float32), truth


def timing_errors(grid, truth):
    grid = np.asarray(grid)
    return grid - truth[np.argmin(np.abs(grid[:, None] - truth[None, :]), axis=1)]


@pytest.mark.parametrize("kind", ["kick", "percussive"])
@pytest.mark.parametrize("background,frequency", [("noise", 0), ("sine", 30), ("sine", 55), ("sine", 440)])
def test_refinement_with_quiet_background(kind, background, frequency):
    y, truth = synth(kind, background=background, amplitude=0.05, frequency=frequency)
    info = analyse(y, "background", backend="editz")
    # Some raw trackers extrapolate a terminal beat after the final hit. Check attack refinement here;
    # the separate boundary fixture checks the output-domain invariant without a sustained outro.
    grid = np.asarray(info.beats)
    grid = grid[(grid >= truth[0] - 0.1) & (grid <= truth[-1] + 0.1)]
    assert len(grid) >= len(truth) - 1
    assert np.max(np.abs(timing_errors(grid, truth))) < 0.01


@pytest.mark.parametrize("kind", ["impulse", "percussive"])
@pytest.mark.parametrize("tail", [0.001, 0.003, 0.01, 0.025, 0.05])
def test_refinement_at_end_is_ordered_and_within_track(kind, tail):
    y, truth = synth(kind, duration=15.5 + tail)
    info = analyse(y, "boundary", backend="editz")
    grid = np.asarray(info.beats)
    assert np.all(np.diff(grid) > 0)
    assert grid.min() >= 0 and grid.max() <= info.duration_s
    assert abs(grid[-1] - truth[-1]) < 0.01


@pytest.mark.parametrize("frequency", [40, 55, 80])
def test_refinement_does_not_follow_bass_cycles_away_from_known_kick_attacks(frequency):
    # A steady sub-bass bed at 30% of the kick's peak amplitude, about -10.5dB.
    y, truth = synth("kick", background="sine", amplitude=0.3, frequency=frequency)
    _, frames, _, _ = analyse_audio(y, SR, HOP)
    if frequency == 55:  # the reviewer's case: the raw grid is already right, so refinement must not move it away
        raw_errors = timing_errors(frames * HOP / SR, truth)
        assert np.all(np.abs(raw_errors) <= 1 / 30), "the beat tracker already had a different phase"
    info = analyse(y, "bass-bed", backend="editz")
    grid = np.asarray(info.beats)
    grid = grid[(grid >= truth[0] - 0.1) & (grid <= truth[-1] + 0.1)]  # a terminal extrapolated beat is not a timing error
    errors = timing_errors(grid, truth)
    assert np.max(np.abs(errors)) <= 0.01, f"worst {np.max(np.abs(errors)) * 1000:.1f} ms"
    assert np.mean(np.abs(errors) <= 1 / 30) >= 0.95, (
        f"refined: "
        f"{int((np.abs(errors) > 1 / 30).sum())}/{len(errors)} outside it, "
        f"worst={np.max(np.abs(errors)) * 1000:.1f}ms, bad signed errors="
        f"{np.round(errors[np.abs(errors) > 1 / 30] * 1000, 1).tolist()}ms"
    )
