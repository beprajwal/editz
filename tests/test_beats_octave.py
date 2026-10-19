"""Issue #56: tempo octave correction (Funkorama, ~100 BPM, was read as 200.8)."""
from pathlib import Path

import numpy as np
import pytest
from media import click_track, needs_ffmpeg

from editz.beatnp import octave_correct, offbeat_ratio, onset_strength
from editz.beats import ANALYSIS_VERSION, BeatInfo, beats_for

SR, HOP = 22050, 512
FUNKORAMA = Path(__file__).parent / "fixtures" / "audio" / "funkorama-excerpt.mp3"


def _hits(bpm: float, strengths: list[float], per_beat: int, seconds: float = 24.0, seed: int = 0) -> np.ndarray:
    """One drum sound on every 1/per_beat of a beat, cycling through `strengths`."""
    rng = np.random.default_rng(seed)
    n = int(seconds * SR)
    y = np.zeros(n)
    tm = np.arange(int(0.12 * SR)) / SR
    hit = (rng.standard_normal(len(tm)) * 0.6 + np.sin(2 * np.pi * (60 + 120 * np.exp(-tm * 40)) * tm)) * np.exp(-tm * 35)
    step = 60.0 / bpm / per_beat
    k = 0
    while k * step < seconds - 0.3:
        i = int(k * step * SR)
        e = min(n, i + len(hit))
        y[i:e] += hit[:e - i] * strengths[k % len(strengths)]
        k += 1
    return (y / np.abs(y).max() / 1.1).astype(np.float32)


def _funk(bpm: float, seconds: float = 24.0, seed: int = 0) -> np.ndarray:
    """Kick on 1, snare on 2 (of each pair of beats) and a bright hi-hat on every eighth note."""
    rng = np.random.default_rng(seed)
    n = int(seconds * SR)
    y = np.zeros(n)
    tm = np.arange(int(0.15 * SR)) / SR
    kick = np.sin(2 * np.pi * (50 + 100 * np.exp(-tm * 30)) * tm) * np.exp(-tm * 14)
    snare = rng.standard_normal(len(tm)) * np.exp(-tm * 28) * 0.6
    hat = np.diff(rng.standard_normal(len(tm) + 1)) * np.exp(-tm * 70) * 0.3  # first difference: a bright tick
    k = 0
    while k * 30.0 / bpm < seconds - 0.3:
        i = int(k * 30.0 / bpm * SR)
        for s in ([kick if k % 4 == 0 else snare] if k % 2 == 0 else []) + [hat]:
            e = min(n, i + len(s))
            y[i:e] += s[:e - i]
        k += 1
    return (y / np.abs(y).max() / 1.1).astype(np.float32)


def test_busy_eighths_read_as_double_time_are_halved():
    onset = onset_strength(_funk(100), SR, HOP)
    bpm, how = octave_correct(onset, 199.4, SR, HOP)  # what the autocorrelation says on a busy funk track
    assert bpm == pytest.approx(99.7, abs=3) and how.startswith("halved")


def test_equal_pulses_stay_where_they_are():
    """No accent at all: nothing says the fast pulse is a subdivision, so the estimate is kept."""
    onset = onset_strength(_hits(100, [1.0], per_beat=2), SR, HOP)
    assert octave_correct(onset, 199.4, SR, HOP) == (199.4, "kept")


def test_half_time_reading_with_real_backbeats_is_doubled():
    """Kick on 1 and 3 loud, snare on 2 and 4 softer: an estimate on every other beat (65) goes back to 130."""
    onset = onset_strength(_hits(130, [1.0, 0.65], per_beat=1), SR, HOP)
    assert offbeat_ratio(onset, 65.0, SR, HOP) >= 0.5
    bpm, how = octave_correct(onset, 65.0, SR, HOP)
    assert bpm == pytest.approx(130, abs=3) and how.startswith("doubled")


def test_a_slow_track_with_nothing_in_between_is_not_doubled():
    onset = onset_strength(_hits(62, [1.0], per_beat=1), SR, HOP)
    assert octave_correct(onset, 62.0, SR, HOP) == (62.0, "kept")


def test_out_of_range_alternatives_are_never_taken():
    onset = onset_strength(_funk(100), SR, HOP)
    assert octave_correct(onset, 104.0, SR, HOP)[0] == 104.0  # 52 is out of range and further from 110


@needs_ffmpeg
@pytest.mark.parametrize("bpm", [128, 174])
def test_fast_click_tracks_keep_their_tempo(tmp_path: Path, bpm: int):
    info = beats_for(click_track(tmp_path / f"c{bpm}.mp3", bpm=bpm, seconds=24, drop_at=12), tmp_path / "cache")
    assert abs(info.bpm - bpm) <= 0.5


@needs_ffmpeg
def test_real_funkorama_is_about_100_bpm(tmp_path: Path):
    info = beats_for(FUNKORAMA, tmp_path / "cache", backend="editz")
    assert info.bpm == pytest.approx(100, abs=3)
    gaps = np.diff(info.beats)
    assert np.median(gaps) == pytest.approx(0.6, abs=0.03)  # every beat ~0.6 s, not every eighth
    assert np.percentile(gaps, 95) < 0.66 and np.percentile(gaps, 5) > 0.54  # one tempo all through


def test_cache_version_is_bumped():
    assert ANALYSIS_VERSION == 5 and BeatInfo.model_fields["version"].default == 5
