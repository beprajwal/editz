from pathlib import Path

import numpy as np
import pytest
from media import equirect_clip, install_proxy, moving_box_clip, needs_ffmpeg, new_project, write_telemetry

import editz.generations as generations
from editz.candidates import (
    CandidatesError, active_yaw, candidates_fingerprint, current_candidates, golden_hour, load_candidates,
    moment_times, run_candidates,
)
from editz.ff import FFmpegError
from editz.config import CandidatesConfig, Config
from editz.ffprobe import probe_file
from editz.project import load_project
from editz.scoring import Window
from editz.signals import FrameSeries, Telemetry

SUNSET_KTM_MS = 1_791_805_500_000  # 2026-10-12 11:45 UTC: the sun is ~1 degree up in Kathmandu


def _fs(warmth: float, luma: float) -> FrameSeries:
    z = np.zeros(10)
    return FrameSeries(scene=z, look=z, warmth=np.full(10, warmth), luma=np.full(10, luma))


def test_golden_hour_from_sun_when_gps_has_time():
    tel = Telemetry(fix=(27.7172, 85.3240), utc_mid=SUNSET_KTM_MS / 1000)
    assert golden_hour(tel, _fs(0, 0.5), Window(0, 4, 2, 1), CandidatesConfig()) == (True, "sun", 0.94)
    noon = Telemetry(fix=(27.7172, 85.3240), utc_mid=SUNSET_KTM_MS / 1000 - 5.5 * 3600)
    golden, basis, elev = golden_hour(noon, _fs(0.2, 0.5), Window(0, 4, 2, 1), CandidatesConfig())
    assert (golden, basis) == (False, "sun") and elev > 50


def test_golden_hour_falls_back_to_frames():
    w = Window(0, 4, 2, 1)
    assert golden_hour(Telemetry(), _fs(0.05, 0.4), w, CandidatesConfig()) == (True, "frames", None)
    assert golden_hour(Telemetry(), _fs(0.0, 0.4), w, CandidatesConfig())[0] is False  # neutral light
    assert golden_hour(Telemetry(fix=(1, 1)), _fs(0.05, 0.9), w, CandidatesConfig())[0] is False  # too bright


def test_midday_by_the_camera_clock_is_never_golden_hour():
    """#46: midday footage with a yellow jacket and a beige tank read as warm golden light (38 of 40 candidates)."""
    w = Window(0, 4, 2, 1)
    assert golden_hour(Telemetry(), _fs(0.05, 0.4), w, CandidatesConfig(), local_hour=13.8) == (False, "clock", None)
    assert golden_hour(Telemetry(), _fs(0.05, 0.4), w, CandidatesConfig(), local_hour=18.2) == (True, "frames", None)
    tel = Telemetry(fix=(27.7172, 85.3240), utc_mid=SUNSET_KTM_MS / 1000)  # GPS sun wins over the clock
    assert golden_hour(tel, _fs(0, 0.5), w, CandidatesConfig(), local_hour=12.0)[1] == "sun"


def test_moment_times():
    assert moment_times(Window(4, 8, 5.5, 1)) == [4.6, 7.4]
    assert moment_times(Window(0, 2, 1, 1)) == [1.7]


@needs_ffmpeg
def test_active_yaw_follows_motion(tmp_path: Path):
    clip = moving_box_clip(tmp_path / "box.mp4")
    assert active_yaw(clip, 1.0, 1.5) == -22.5  # box near yaw -15..-7.5
    assert active_yaw(clip, 3.0, 3.5) == 22.5  # box near yaw +15..+22


def _project(tmp_path: Path, n_sources: int = 1):
    names = [f"VID_20261012_10150{k}_00_007.insv" for k in range(n_sources)]
    project = new_project(tmp_path, *names)
    clip = equirect_clip(tmp_path / "eq.mp4")
    sids = [s.id for s in project.manifest.sources]
    for sid in sids:
        install_proxy(project, sid, clip)
    return project, sids


@needs_ffmpeg
def test_candidates_travel_without_telemetry(tmp_path: Path):
    project, (sid,) = _project(tmp_path)
    result = run_candidates(project, Config())
    (src,) = result.sources
    assert (src.content_type, src.weights) == ("travel", {"scene": 0.4286, "look": 0.5714})
    (c,) = result.candidates
    assert (c.rank, c.source, c.in_s, c.out_s, c.peak_s) == (1, sid, 4.0, 8.0, 5.5)
    assert c.id == f"{sid}-0005500"
    assert set(c.signals) == {"scene", "look"} and c.signals["look"] > 0.9
    assert (c.golden_hour, c.golden_basis) == (False, "frames")
    assert [k.kind for k in c.keyframes] == ["direction"] * 4 + ["moment"] * 2
    assert [k.yaw for k in c.keyframes[:4]] == [0, 90, 180, -90]
    assert [k.t for k in c.keyframes[4:]] == [4.6, 7.4]
    for k in c.keyframes:
        info = probe_file(project.root / k.path)
        assert (info.width, info.height) == (640, 360)
    assert load_candidates(project) == result
    assert (project.root / "analysis" / sid / "signals.json").exists()
    assert (project.root / "analysis" / sid / "scores.json").exists()
    assert result.fingerprint == candidates_fingerprint(project, Config())
    assert current_candidates(project, Config()) == result
    (project.root / c.keyframes[0].path).unlink()  # a referenced keyframe went missing: not current
    assert current_candidates(project, Config()) is None


@needs_ffmpeg
def test_candidates_from_an_older_version_are_stale(tmp_path: Path, monkeypatch):
    import editz.candidates as cand

    project, _ = _project(tmp_path)
    run_candidates(project, Config())
    assert current_candidates(project, Config()) is not None
    monkeypatch.setattr(cand, "CANDIDATES_VERSION", cand.CANDIDATES_VERSION + 1)
    assert current_candidates(project, Config()) is None  # a peak-picking change must recompute on resume


@needs_ffmpeg
def test_candidates_action_with_gps_sun(tmp_path: Path):
    project, (sid,) = _project(tmp_path)
    write_telemetry(project, sid, gps_epoch_ms=SUNSET_KTM_MS)  # gyro burst at 9-10 s, GPS on UTC
    result = run_candidates(project, Config())
    src = result.sources[0]
    assert src.content_type == "action"
    # UTC GPS can't be placed on the video timeline: speed is dropped and the action weights rescaled
    assert src.weights == pytest.approx({"gyro": 0.4667, "scene": 0.2667, "look": 0.2667})
    assert any("UTC" in n for n in src.notes)
    c = result.candidates[0]
    assert set(c.signals) == {"gyro", "scene", "look"}
    assert c.out_s >= 9.5  # the gyro burst pulls the window towards 9-10 s
    assert (c.golden_hour, c.golden_basis) == (True, "sun")
    assert c.sun_elevation == pytest.approx(1.0, abs=0.3)


@needs_ffmpeg
def test_candidates_use_camera_clock_gps_speed(tmp_path: Path):
    project, (sid,) = _project(tmp_path)
    write_telemetry(project, sid, burst=None, speed_mps=1.0)  # GPS on the camera clock: aligned
    result = run_candidates(project, Config())
    assert result.sources[0].weights == {"gyro": 0.15, "speed": 0.15, "scene": 0.3, "look": 0.4}
    assert set(result.candidates[0].signals) == {"gyro", "speed", "scene", "look"}


@needs_ffmpeg
def test_candidates_ranked_across_sources_and_capped(tmp_path: Path):
    project, sids = _project(tmp_path, n_sources=2)
    result = run_candidates(project, Config())
    assert [(c.rank, c.source) for c in result.candidates] == [(1, sids[0]), (2, sids[1])]
    capped = run_candidates(project, Config(candidates=CandidatesConfig(top_n=1)))
    assert len(capped.candidates) == 1
    assert (project.root / result.candidates[1].keyframes[0].path).exists()  # previous generation kept for readers
    run_candidates(project, Config(candidates=CandidatesConfig(top_n=2)))
    assert not (project.root / result.candidates[1].keyframes[0].path).exists()  # two generations back: removed


def test_candidates_need_proxies(tmp_path: Path):
    project = new_project(tmp_path)
    with pytest.raises(CandidatesError, match="editz proxy"):
        run_candidates(project, Config())
    with pytest.raises(CandidatesError, match="editz candidates trip"):
        load_candidates(project)


@needs_ffmpeg
def test_failed_regeneration_keeps_the_previous_result(tmp_path: Path):
    """Reviewer regression B3b: a forced rebuild that fails part-way leaves the old result intact."""
    project, _ = _project(tmp_path)
    old = run_candidates(project, Config())
    old_paths = [project.root / k.path for c in old.candidates for k in c.keyframes]
    assert old_paths and all(p.is_file() for p in old_paths)
    with pytest.raises(FFmpegError):
        run_candidates(project, Config(), run=lambda cmd, timeout: (1, "", "injected render failure"))
    assert all(p.is_file() for p in old_paths)
    assert load_candidates(project) == old
    assert [p.name for p in (project.root / "candidates").iterdir() if p.name.startswith("gen-")] == ["gen-1"]


@needs_ffmpeg
def test_failed_commit_keeps_the_previous_result(tmp_path: Path, monkeypatch):
    """Reviewer regression B3c: even a failure at the very last step (the manifest write) leaves the old
    candidates.json live with every keyframe it references."""
    project, _ = _project(tmp_path)
    old = run_candidates(project, Config())
    real = generations.write_json

    def fail_manifest(path, data):
        if path.name == "current.json":
            raise OSError("injected manifest failure")
        return real(path, data)

    monkeypatch.setattr(generations, "write_json", fail_manifest)
    with pytest.raises(OSError, match="injected"):
        run_candidates(project, Config(candidates=CandidatesConfig(top_n=1)))
    monkeypatch.undo()
    assert load_candidates(project) == old
    assert all((project.root / k.path).is_file() for c in old.candidates for k in c.keyframes)


@needs_ffmpeg
def test_signals_cached_per_source(tmp_path: Path):
    project, (sid,) = _project(tmp_path)
    run_candidates(project, Config())
    cache = project.root / "analysis" / sid / "signals.json"
    before = cache.stat().st_mtime_ns
    run_candidates(project, Config(candidates=CandidatesConfig(top_n=1)))  # scoring config only: cache reused
    assert cache.stat().st_mtime_ns == before
    write_telemetry(project, sid)  # new telemetry: recomputed
    run_candidates(project, Config())
    assert cache.stat().st_mtime_ns != before


@needs_ffmpeg
def test_project_behind_a_symlink(tmp_path: Path):
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")  # like /tmp -> /private/tmp on macOS
    _project(tmp_path / "link")
    project = load_project(tmp_path / "link" / "projects", "trip")  # by name, as the CLI does: root not resolved
    result = run_candidates(project, Config())
    k = result.candidates[0].keyframes[0]
    assert k.path.startswith("candidates/gen-1/keyframes/") and (project.root / k.path).is_file()


def test_one_nan_second_does_not_zero_a_source():
    from editz.candidates import _signals_for
    from editz.scoring import combine, effective_weights, pick_windows, robust_scale, smooth
    cfg = CandidatesConfig()
    gyro = np.array([0.2, 0.3, np.nan, 1.5, 1.8, 1.4, 0.3, 0.2, np.inf, 0.1])
    tel = Telemetry(gyro_rms=gyro, notes=[])
    fs = FrameSeries(scene=np.zeros(10), look=np.full(10, 0.5), warmth=np.zeros(10), luma=np.full(10, 0.4))
    scale = max(cfg.gyro_floor, robust_scale([tel.gyro_rms]))
    assert np.isfinite(scale)
    notes: list[str] = []
    sig = _signals_for(tel, fs, scale, cfg, notes)
    assert all(np.isfinite(v).all() for v in sig.values()) and any("gyro" in n and "non-finite" in n for n in notes)
    raw = combine(sig, effective_weights(cfg.travel, set(sig)))
    windows = pick_windows(smooth(raw, 3), 10.0, 2.0, 8.0, 0.7)
    assert windows and 3 <= windows[0].peak_s <= 6


def test_candidates_fingerprint_includes_signal_versions(tmp_path: Path, monkeypatch):
    import editz.candidates as cand
    import editz.signals as sig
    project = new_project(tmp_path)
    before = candidates_fingerprint(project, Config())
    monkeypatch.setattr(cand, "SIGNALS_VERSION", cand.SIGNALS_VERSION + 1)
    assert candidates_fingerprint(project, Config()) != before
    monkeypatch.undo()
    monkeypatch.setattr(sig, "STATS_VERSION", sig.STATS_VERSION + 1)
    assert candidates_fingerprint(project, Config()) != before
