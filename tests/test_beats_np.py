"""The numpy-only beat backend (editz/beatnp.py): tempo/beat accuracy on synthetic audio, agreement with librosa."""
import wave
from pathlib import Path

import numpy as np
import pytest
from media import click_track, needs_ffmpeg

import editz.beats as beats_mod
from editz.beats import BeatsError, beats_for, resolve_backend
from editz.beatnp import estimate_bpm, mel_filterbank, onset_strength, rms, track_beats

SR = 22050


def _write_wav(path: Path, y: np.ndarray) -> Path:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((np.clip(y, -1, 1) * 32767).astype("<i2").tobytes())
    return path


def _drum_loop(bpm: float, seconds: float = 24.0, seed: int = 0) -> tuple[np.ndarray, list[float]]:
    """Kick on 1 and 3, snare on 2 and 4, off-beat hats, one syncopated kick per bar; returns audio and beat times."""
    rng = np.random.default_rng(seed)
    n = int(seconds * SR)
    y = np.zeros(n)
    beat = 60.0 / bpm

    def add(t: float, s: np.ndarray) -> None:
        i = int(t * SR)
        e = min(n, i + len(s))
        y[i:e] += s[:e - i]

    t = np.arange(int(0.25 * SR)) / SR
    kick = np.sin(2 * np.pi * (50 + 90 * np.exp(-t * 30)) * t) * np.exp(-t * 12)
    snare = (rng.standard_normal(len(t)) * np.exp(-t * 25) + 0.4 * np.sin(2 * np.pi * 190 * t) * np.exp(-t * 20)) * 0.7
    th = np.arange(int(0.06 * SR)) / SR
    hat = rng.standard_normal(len(th)) * np.exp(-th * 90) * 0.25
    k = 0
    while k * beat < seconds - 0.3:
        tt = k * beat
        add(tt, kick if k % 4 in (0, 2) else snare)
        add(tt, hat)
        add(tt + beat / 2, hat)
        if k % 4 == 3:
            add(tt + beat * 0.75, kick * 0.6)
        k += 1
    y /= np.abs(y).max() * 1.1
    return y.astype(np.float32), [i * beat for i in range(int((seconds - 0.3) / beat))]


def _f_measure(a: list[float], b: list[float], tol: float = 0.07) -> float:
    a_, b_ = np.array(a), np.array(b)
    if len(a_) == 0 or len(b_) == 0:
        return 0.0
    p = np.mean([np.min(np.abs(b_ - x)) <= tol for x in a_])
    r = np.mean([np.min(np.abs(a_ - x)) <= tol for x in b_])
    return float(2 * p * r / (p + r)) if p + r else 0.0


def test_mel_filterbank_covers_the_spectrum():
    fb = mel_filterbank(SR)
    assert fb.shape == (128, 1025) and (fb >= 0).all()
    assert (fb.sum(axis=1) > 0).all()  # no empty band


def test_rms_of_a_constant_signal():
    assert rms(np.full(SR, 0.5, dtype=np.float32), 512)[10] == pytest.approx(0.5, abs=1e-3)


def test_estimate_bpm_and_track_beats_on_a_pulse_train():
    hop = 512
    onset = np.zeros(2000)
    onset[np.round(np.arange(90) * 21.533).astype(int)] = 1.0  # a pulse every 0.5 s: 120 BPM at 22.05 kHz / 512 hop
    onset = np.convolve(onset, np.exp(-0.5 * (np.arange(-4, 5) / 1.5) ** 2), mode="same")  # as smooth as a real envelope
    bpm = estimate_bpm(onset, SR, hop)
    assert bpm == pytest.approx(120.0, abs=0.8)
    frames = track_beats(onset, bpm, SR, hop)
    assert len(frames) > 80 and set(np.diff(frames)) <= {21, 22, 23}
    assert estimate_bpm(np.zeros(500), SR, hop) == 0.0
    assert len(track_beats(np.zeros(500), 120.0, SR, hop)) == 0


@needs_ffmpeg
@pytest.mark.parametrize("bpm", [90, 120, 128, 174])
def test_click_tracks_within_half_a_bpm(tmp_path: Path, bpm: int):
    track = click_track(tmp_path / f"click{bpm}.mp3", bpm=bpm, seconds=24, drop_at=12)
    info = beats_for(track, tmp_path / "cache", backend="editz")
    assert info.backend == "editz" and abs(info.bpm - bpm) <= 0.5
    assert np.median(np.diff(info.beats)) == pytest.approx(60 / bpm, abs=0.03)


@needs_ffmpeg
def test_mp3_click_track_bpm_and_drop(tmp_path: Path):
    track = click_track(tmp_path / "click120.mp3", bpm=120, seconds=16, drop_at=8)
    info = beats_for(track, tmp_path / "cache", backend="editz")
    assert info.bpm == pytest.approx(120.2, abs=0.3)
    assert len(info.drops) == 1 and info.drops[0] == pytest.approx(8.0, abs=0.1)


@needs_ffmpeg
def test_tempo_change_is_followed(tmp_path: Path):
    a, _ = _drum_loop(120, 12)
    b, _ = _drum_loop(150, 12, seed=1)
    track = _write_wav(tmp_path / "change.wav", np.concatenate([a, b]))
    info = beats_for(track, tmp_path / "cache", backend="editz")
    beats = np.array(info.beats)
    first, second = np.diff(beats[(beats > 2) & (beats < 10)]), np.diff(beats[(beats > 15) & (beats < 23)])
    assert np.median(first) == pytest.approx(0.5, abs=0.03)
    assert np.median(second) == pytest.approx(0.4, abs=0.03)


@needs_ffmpeg
def test_short_track_gives_a_result_or_a_clear_error(tmp_path: Path):
    y, _ = _drum_loop(120, 1.6)
    track = _write_wav(tmp_path / "short.wav", y)
    try:
        info = beats_for(track, tmp_path / "cache", backend="editz")
    except BeatsError as e:
        assert "beat" in str(e)
    else:
        assert info.duration_s == pytest.approx(1.6, abs=0.1)


@needs_ffmpeg
def test_silence_is_a_clear_error(tmp_path: Path):
    track = _write_wav(tmp_path / "silence.wav", np.zeros(SR * 6, dtype=np.float32))
    with pytest.raises(BeatsError, match="silent"):
        beats_for(track, tmp_path / "cache", backend="editz")


@needs_ffmpeg
def test_noise_without_rhythm_does_not_crash(tmp_path: Path):
    noise = np.random.default_rng(3).standard_normal(SR * 8).astype(np.float32) * 0.1
    track = _write_wav(tmp_path / "noise.wav", noise)
    try:
        beats_for(track, tmp_path / "cache", backend="editz")
    except BeatsError:
        pass


def test_backend_selection(monkeypatch):
    assert resolve_backend() == "editz" and resolve_backend("editz") == "editz"
    with pytest.raises(BeatsError, match="unknown beat backend"):
        resolve_backend("nope")
    monkeypatch.setattr("importlib.util.find_spec", lambda name: None)
    with pytest.raises(BeatsError, match="librosa extra.*beat_backend = \"editz\""):
        resolve_backend("librosa")


@needs_ffmpeg
def test_cache_is_per_backend_and_version(tmp_path: Path):
    track = _write_wav(tmp_path / "loop.wav", _drum_loop(120, 10)[0])
    cache = tmp_path / "cache"
    info = beats_for(track, cache, backend="editz")
    assert (cache / f"{info.sha256[:16]}-editz.json").exists() and beats_mod.ANALYSIS_VERSION == 4


@needs_ffmpeg
@pytest.mark.parametrize("bpm", [100, 118, 126])
def test_agrees_with_librosa_on_drum_loops(tmp_path: Path, bpm: int):
    pytest.importorskip("librosa", reason="librosa not installed (uv sync --extra librosa)")
    y, truth = _drum_loop(bpm)
    track = _write_wav(tmp_path / f"loop{bpm}.wav", y)
    ours = beats_for(track, tmp_path / "c1", backend="editz")
    theirs = beats_for(track, tmp_path / "c2", backend="librosa")
    assert abs(ours.bpm - theirs.bpm) / theirs.bpm <= 0.01
    assert _f_measure(ours.beats, theirs.beats) >= 0.9
    assert _f_measure(ours.beats, truth) >= 0.9


@needs_ffmpeg
def test_agent_tool_honours_the_context_backend_without_silent_fallback(tmp_path: Path, monkeypatch):
    """The backend comes from the tool context's config, not module state; librosa missing is an error."""
    import importlib.util

    from editz.agents.runner import ImageBudget
    from editz.agents.tools import ToolContext, beats_tool
    from editz.config import Config
    from editz.project import Project

    cfg = Config()
    cfg.music.beat_backend = "librosa"
    cfg.paths.music_dir = tmp_path / "music"
    original = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *a, **kw: None if name == "librosa" else original(name, *a, **kw))
    track = click_track(tmp_path / "click120.mp3", bpm=120, seconds=16)
    ctx = ToolContext(Project(tmp_path, None), cfg, tmp_path / "images", ImageBudget(4))
    result = beats_tool(ctx, {"click": track}).handler({"track": "click", "from_s": 0, "to_s": 16})
    assert result.is_error and "librosa extra" in result.text
    cfg.music.beat_backend = "auto"
    ok = beats_tool(ctx, {"click": track}).handler({"track": "click", "from_s": 0, "to_s": 16})
    assert not ok.is_error
