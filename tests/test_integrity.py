"""Cache/import integrity, safe ids and review regressions (several ported from the independent adversarial review)."""
import json
import os
import re
import signal
import sys
import threading
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

import editz.config as config_mod
from editz.cli import app
from editz.config import SdkConfig
from editz.doctor import SHIM_VERSION_SCRIPT, run_checks
from editz.ffprobe import VideoInfo
from editz.fsutil import read_json, write_json
from editz.import_stitched import import_stitched
from editz.probe import ProbeFile, SourceProbe
from editz.proc import run_capture
from editz.project import ProjectError, Source, add_sources, create_project, source_dir
from editz.stitch import (
    SHIM_VERSION, StitchError, StitchJob, cached_result, frame_files, frame_range, resolve_job, run_stitch_jobs,
)
from editz.telemetry import SCHEMAS, _up_to_date, extract_one, run_telemetry

runner = CliRunner()
INFO = VideoInfo(codec="h264", width=3840, height=1920, fps=30, duration_s=2, nb_frames=60)


@pytest.fixture
def project_job(tmp_path):
    source = tmp_path / "source.insv"
    source.write_bytes(b"source")
    project, _ = create_project(tmp_path / "projects", "review", [source])
    probe = ProbeFile(sources={"source": SourceProbe(id="source", kind="video", ok=True, fps=30, duration_ms=10_000,
                                                     frame_count=300, inputs=["source.insv"])})
    write_json(project.probe_path, probe.model_dump(mode="json"))
    return project, StitchJob(source="source", in_s=1, out_s=3), probe


def _mp4(tmp_path: Path, content: bytes = b"mp4", name: str = "studio.mp4") -> Path:
    p = tmp_path / name
    p.write_bytes(content)
    return p


# ---- import validation (adversarial review C1-C4) ----

def test_import_rejects_wrong_job_duration(project_job, tmp_path):
    project, job, _ = project_job
    short = VideoInfo(codec="h264", width=3840, height=1920, fps=30, duration_s=0.5, nb_frames=15)
    with pytest.raises(StitchError, match="lasts 0.5 s"):
        import_stitched(project, [_mp4(tmp_path)], jobs=[job], probe=lambda _: short)
    assert not project.stitched_dir.exists() or not list(project.stitched_dir.iterdir())


def test_import_rejects_wrong_fps_and_tiny_size(project_job, tmp_path):
    project, job, _ = project_job
    slow = VideoInfo(codec="h264", width=3840, height=1920, fps=24, duration_s=2.5, nb_frames=60)
    with pytest.raises(StitchError, match="fps"):
        import_stitched(project, [_mp4(tmp_path)], jobs=[job], probe=lambda _: slow)
    tiny = VideoInfo(codec="h264", width=640, height=320, fps=30, duration_s=2)
    with pytest.raises(StitchError, match="at least"):
        import_stitched(project, [_mp4(tmp_path)], jobs=[job], probe=lambda _: tiny)


def test_missing_import_is_not_a_cache_hit(project_job, tmp_path):
    project, job, probe = project_job
    import_stitched(project, [_mp4(tmp_path)], jobs=[job], probe=lambda _: INFO)
    _, _, key = resolve_job(project, probe, job)
    assert cached_result(project, key)["kind"] == "video"
    (project.stitched_dir / key / "clip.mp4").unlink()
    assert cached_result(project, key) is None


def test_deleted_frames_are_not_a_cache_hit(project_job):
    project, job, probe = project_job
    _, _, key = resolve_job(project, probe, job)
    frames = project.stitched_dir / key / "frames"
    frames.mkdir(parents=True)
    names = [f"f{i}.jpg" for i in range(3)]
    for n in names:
        (frames / n).write_bytes(b"j")
    write_json(project.stitched_dir / key / "result.json", {"ok": True, "kind": "frames", "frames": 3, "files": names})
    assert cached_result(project, key) is not None
    (frames / "f1.jpg").unlink()
    assert cached_result(project, key) is None
    (frames / "f1.jpg").write_bytes(b"")
    assert cached_result(project, key) is None


def test_force_failed_copy_preserves_previous_cache(project_job, tmp_path):
    project, job, probe = project_job
    video = _mp4(tmp_path, b"original-export")
    import_stitched(project, [video], jobs=[job], probe=lambda _: INFO)
    _, _, key = resolve_job(project, probe, job)

    def fail_copy(src, dst):
        raise OSError("disk full during copy")

    with pytest.raises(OSError):
        import_stitched(project, [video], jobs=[job], force=True, probe=lambda _: INFO, copy=fail_copy)
    assert (project.stitched_dir / key / "clip.mp4").read_bytes() == b"original-export"
    assert [p.name for p in project.stitched_dir.iterdir()] == [key]  # no staging leftovers
    import_stitched(project, [_mp4(tmp_path, b"new-export")], jobs=[job], force=True, probe=lambda _: INFO)
    assert (project.stitched_dir / key / "clip.mp4").read_bytes() == b"new-export"
    assert [p.name for p in project.stitched_dir.iterdir()] == [key]


def test_import_existing_sdk_entry_requires_force(project_job, tmp_path):
    project, job, probe = project_job
    _, _, key = resolve_job(project, probe, job)
    write_json(project.stitched_dir / key / "result.json", {"ok": True, "key": key, "frames": 60})
    with pytest.raises(StitchError, match="force"):
        import_stitched(project, [_mp4(tmp_path)], jobs=[job], probe=lambda _: INFO)
    mov = _mp4(tmp_path, name="studio.mov")  # a different extension must not bypass the guard
    with pytest.raises(StitchError, match="force"):
        import_stitched(project, [mov], jobs=[job], probe=lambda _: INFO)


def test_import_is_all_or_nothing(project_job, tmp_path):
    project, job, _ = project_job
    good, bad = _mp4(tmp_path), _mp4(tmp_path, name="bad.mp4")
    infos = {good: INFO, bad: VideoInfo(codec="h264", width=1080, height=1920)}
    with pytest.raises(StitchError):
        import_stitched(project, [good, bad], probe=lambda p: infos[p])
    assert not (project.stitched_dir / "imported").exists()
    # a failure while copying the second clip leaves nothing from the first either
    calls = []

    def flaky_copy(src, dst):
        calls.append(src)
        if len(calls) == 2:
            raise OSError("boom")
        Path(dst).write_bytes(b"x")

    with pytest.raises(OSError):
        import_stitched(project, [good, bad], probe=lambda p: INFO, copy=flaky_copy)
    assert not (project.stitched_dir / "imported").exists()
    assert not [p for p in project.stitched_dir.iterdir()]


def test_import_then_stitch_frames_is_cached_imported(tmp_path, monkeypatch):
    card = tmp_path / "card"
    card.mkdir()
    (card / "VID_20261012_101500_00_007.insv").write_bytes(b"0123456789")
    assert runner.invoke(app, ["new", "trip", str(card)]).exit_code == 0
    root = config_mod.REPO_ROOT / "projects" / "trip"
    sid = "VID_20261012_101500_007"
    probe = ProbeFile(sources={sid: SourceProbe(id=sid, kind="video", ok=True, fps=30.0, duration_ms=10000,
                                                frame_count=300, inputs=["VID_20261012_101500_00_007.insv"])})
    write_json(root / "probe.json", probe.model_dump(mode="json"))
    job = tmp_path / "job.json"
    job.write_text(json.dumps({"source": sid, "in_s": 1, "out_s": 3}))
    import functools

    import editz.cli as cli

    monkeypatch.setattr(cli, "import_stitched", functools.partial(import_stitched, probe=lambda p: INFO))
    mp4 = _mp4(tmp_path)
    assert runner.invoke(app, ["import-stitched", "trip", str(mp4), "--job", str(job)]).exit_code == 0
    result = runner.invoke(app, ["stitch-frames", "trip", "--job", str(job)])
    assert result.exit_code == 0, result.output
    assert "cached imported clip.mp4" in result.output


# ---- stitch details ----

def test_frame_files_natural_order_and_extensions(tmp_path):
    for n in ("f10.jpg", "f2.jpg", "f1.JPEG", "f3.png", "notes.txt"):
        (tmp_path / n).write_bytes(b"x")
    assert frame_files(tmp_path, "jpg") == ["f1.JPEG", "f2.jpg", "f10.jpg"]
    assert frame_files(tmp_path, "png") == ["f3.png"]


def test_frame_range_rounds_half_up():
    assert frame_range(0.5, 2.5, 1.0, 10) == (1, 3)  # round() would give (0, 2)


def test_shim_version_matches_makefile():
    makefile = (Path(__file__).resolve().parents[1] / "container" / "shims" / "Makefile").read_text()
    assert re.search(r"^VERSION \?= (\S+)$", makefile, re.M).group(1) == SHIM_VERSION


def test_stale_probe_is_rejected(project_job):
    project, job, probe = project_job
    probe.sources["source"].inputs = ["other.insv"]
    write_json(project.probe_path, probe.model_dump(mode="json"))
    with pytest.raises(StitchError, match="stale.*editz probe"):
        run_stitch_jobs(project, SdkConfig(), [job], stream=lambda c, f: 0)


def test_zero_byte_frame_is_rejected(project_job):
    project, job, _ = project_job

    def stream(cmd, on_line):
        shim = read_json(project.root / Path(cmd[-1]).relative_to("/project"))
        out = project.root / Path(shim["output_dir"]).relative_to("/project")
        for i in range(60):
            (out / f"f{i}.jpg").write_bytes(b"" if i == 5 else b"j")
        on_line(json.dumps({"ok": True, "frames": 60}))
        return 0

    with pytest.raises(StitchError, match="empty frame"):
        run_stitch_jobs(project, SdkConfig(), [job], stream=stream)


# ---- doctor / telemetry / proc ----

def test_doctor_reports_container_failure_not_missing_shim():
    def run(cmd, timeout):
        return (137, "Killed") if SHIM_VERSION_SCRIPT in cmd else (0, "-inputs llvmpipe")

    checks = run_checks(SdkConfig(runtime="container"), which=lambda n: f"/usr/bin/{n}", run=run, system="Darwin",
                        machine="arm64")
    shim = next(c for c in checks if c.name == "shim ins-probe")
    assert shim.ok is False and shim.detail.startswith("exit 137: Killed")


def test_corrupt_summary_is_not_up_to_date(tmp_path):
    project = _make_project(tmp_path, ["VID_20261012_101500_00_007.insv"])
    src = project.manifest.sources[0]
    summary = source_dir(project.root, "telemetry", src.id) / "summary.json"
    summary.parent.mkdir(parents=True)
    summary.write_text("{not json")
    assert _up_to_date(project, src) is False


def test_capture_timeout_survives_pipe_inheriting_grandchild(tmp_path):
    pidfile = tmp_path / "grandchild.pid"
    leader = (
        "import subprocess, sys, time\nfrom pathlib import Path\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "Path(sys.argv[1]).write_text(str(p.pid))\ntime.sleep(60)\n"
    )
    result = []
    worker = threading.Thread(
        target=lambda: result.append(run_capture([sys.executable, "-c", leader, str(pidfile)], timeout=1)),
        daemon=True,
    )
    worker.start()
    deadline = time.monotonic() + 3
    while not pidfile.exists() and time.monotonic() < deadline:
        time.sleep(.02)
    assert pidfile.exists()
    descendant = int(pidfile.read_text())
    try:
        worker.join(25)
        blocked = worker.is_alive()
    finally:
        try:
            os.kill(descendant, signal.SIGKILL)
        except ProcessLookupError:
            pass
        worker.join(3)
    assert not blocked
    assert result[0][0] == 124


# ---- safe source ids (adversarial foundation review) ----

def _make_project(tmp_path, names):
    card = tmp_path / "card"
    card.mkdir(exist_ok=True)
    for name in names:
        (card / name).write_bytes(b"not-media")
    return create_project(tmp_path / "projects", "trip", [card])[0]


class FakeTelemetry:
    def __init__(self, project):
        self.project, self.calls = project, 0

    def __call__(self, cmd, timeout):
        self.calls += 1
        raw = self.project.root / Path(cmd[-1]).relative_to("/project")
        for stream, schema in SCHEMAS.items():
            (raw / f"{stream}.csv").write_text(",".join(schema.names) + "\n")
        result = {"ok": True, "camera_type": "X5", "firmware": "t", "serial": "t", "first_timestamp": 0,
                  "counts": dict.fromkeys(SCHEMAS, 0), "files": {s: f"{s}.csv" for s in SCHEMAS}}
        return 0, json.dumps(result), ""


@pytest.mark.parametrize("name", ["...insv", "..insv", "a b.insv", "-x.insv", "ü.insv"])
def test_derived_ids_are_always_safe(tmp_path, name):
    project = _make_project(tmp_path, [name])
    (s,) = project.manifest.sources
    assert re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", s.id), s.id


def test_reserved_source_id_cannot_delete_project(tmp_path):
    project = _make_project(tmp_path, ["...insv"])
    project.telemetry_dir.mkdir()
    sentinel = project.root / "keep.txt"
    sentinel.write_text("data")
    run_telemetry(project, SdkConfig(), capture=FakeTelemetry(project))
    assert project.manifest_path.exists() and sentinel.exists() and project.sources_dir.exists()


def test_extract_one_refuses_an_unsafe_id_before_touching_disk(tmp_path):
    project = _make_project(tmp_path, ["VID_20261012_101500_00_007.insv"])
    sentinel = project.root / "keep.txt"
    sentinel.write_text("data")
    evil = Source.model_construct(id="..", kind="video", files=["VID_20261012_101500_00_007.insv"], lrv=None,
                                  added_at=project.manifest.created_at, sizes={})

    def no_container(*a):
        pytest.fail("must not reach the container")

    with pytest.raises(ProjectError):
        extract_one(project, evil, SdkConfig(), capture=no_container)
    assert project.manifest_path.exists() and sentinel.exists()


def test_source_id_validation_in_manifest_model():
    from datetime import UTC, datetime

    with pytest.raises(ProjectError):
        Source(id="..", kind="video", files=["a"], added_at=datetime.now(UTC))


@pytest.mark.parametrize("bad", ["", ".", "..", "a/b", "../x", "-x", "x" * 129])
def test_source_dir_rejects_unsafe_ids(tmp_path, bad):
    with pytest.raises(ProjectError):
        source_dir(tmp_path, "telemetry", bad)


def test_source_dir_rejects_symlink_escape(tmp_path):
    (tmp_path / "telemetry").mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (tmp_path / "telemetry" / "evil").symlink_to(outside)
    with pytest.raises(ProjectError, match="symlink"):
        source_dir(tmp_path, "telemetry", "evil")
    assert source_dir(tmp_path, "telemetry", "fine") == (tmp_path / "telemetry").resolve() / "fine"


def test_telemetry_regenerates_missing_parquet(tmp_path):
    project = _make_project(tmp_path, ["VID_20261012_101500_00_007.insv"])
    run_telemetry(project, SdkConfig(), capture=FakeTelemetry(project))
    gyro = project.telemetry_dir / project.manifest.sources[0].id / "gyro.parquet"
    gyro.unlink()
    again = FakeTelemetry(project)
    run_telemetry(project, SdkConfig(), capture=again)
    assert again.calls == 1 and gyro.exists()


def test_photo_and_video_with_same_unknown_stem_are_both_kept(tmp_path):
    project = _make_project(tmp_path, ["clip.insv", "clip.insp"])
    assert {(s.kind, s.id) for s in project.manifest.sources} == {("video", "clip"), ("photo", "clip_photo")}


def test_two_names_sanitising_to_the_same_id_both_survive(tmp_path):
    project = _make_project(tmp_path, ["a b.insv", "a_b.insv"])
    assert sorted(s.id for s in project.manifest.sources) == ["a_b", "a_b_2"]
    assert len({s.key for s in project.manifest.sources}) == 2


def test_leaf_symlink_alias_cannot_delete_another_source(tmp_path):
    project = _make_project(tmp_path, ["a.insv", "b.insv"])
    other = project.telemetry_dir / "b"
    other.mkdir(parents=True)
    sentinel = other / "gyro.parquet"
    sentinel.write_bytes(b"belongs to b")
    (project.telemetry_dir / "a").symlink_to(other)
    with pytest.raises(ProjectError, match="symlink"):
        extract_one(project, project.source("a"), SdkConfig(), capture=lambda *_: (1, "", ""))
    assert sentinel.read_bytes() == b"belongs to b"


def test_orphan_lrv_matches_original_key_not_sanitised_id(tmp_path):
    project = _make_project(tmp_path, ["a.b.insv"])
    stray = tmp_path / "card" / "a b.lrv"
    stray.write_bytes(b"proxy of another recording")
    report = add_sources(project, [stray])
    assert project.manifest.sources[0].lrv is None
    assert report.lrv_attached == [] and "no matching .insv" in report.warnings[0]
    same = tmp_path / "card" / "a.b.lrv"
    same.write_bytes(b"its own proxy")
    assert add_sources(project, [same]).lrv_attached == ["a_b"]


def test_add_distinct_recording_with_colliding_id_gets_new_id(tmp_path):
    project = _make_project(tmp_path, ["a.b.insv"])
    (tmp_path / "card" / "a b.insv").write_bytes(b"x")
    report = add_sources(project, [tmp_path / "card" / "a b.insv"])
    assert report.added == ["a_b_2"]
    assert add_sources(project, [tmp_path / "card" / "a b.insv"]).unchanged == ["a_b_2"]


def test_old_manifest_without_keys_still_matches(tmp_path):
    project = _make_project(tmp_path, ["VID_20261012_101500_00_007.insv"])
    data = json.loads(project.manifest_path.read_text())
    for s in data["sources"]:
        del s["key"]
    project.manifest_path.write_text(json.dumps(data))
    from editz.project import load_project

    reloaded = load_project(tmp_path / "projects", "trip")
    lrv = tmp_path / "card" / "LRV_20261012_101500_01_007.lrv"
    lrv.write_bytes(b"x")
    assert add_sources(reloaded, [lrv]).lrv_attached == ["VID_20261012_101500_007"]


def test_legacy_manifest_derives_identity_from_original_filename(tmp_path):
    project = _make_project(tmp_path, ["a.b.insv"])
    project.manifest.sources[0].key = None  # a manifest written before keys existed
    project.save()
    matching = tmp_path / "card" / "a.b.lrv"
    matching.write_bytes(b"correct matching proxy")
    add_sources(project, [matching])
    assert project.manifest.sources[0].lrv == "a.b.lrv"
    stray = tmp_path / "card" / "a b.lrv"
    stray.write_bytes(b"other")
    assert "no matching .insv" in add_sources(project, [stray]).warnings[0]
