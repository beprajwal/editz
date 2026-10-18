"""Real-container smoke tests. Off by default: EDITZ_CONTAINER_TESTS=1 uv run pytest -m container -v

Photo tests use EDITZ_SAMPLE_INSP (default ~/Movies/editz/samples/IMG_20250709_164528_00_005.insp).
Video tests also need EDITZ_SAMPLE_INSV=/path/to/clip.insv. Only properties that hold for ANY X5 clip are asserted
unconditionally (probe sanity, telemetry rows, frame order/count/2:1/non-black). Exact numbers (611 frames, 25 fps,
24.44 s) belong to one known sample and are asserted only when that file name is used (KNOWN_SAMPLES) or when
EDITZ_SAMPLE_EXPECT='{"frame_count": N, "fps": F, "duration_ms": D}' is given.
"""
import json
import os
import threading
from pathlib import Path

import pyarrow.parquet as pq
import pytest
from typer.testing import CliRunner

import editz.config as config_mod
from editz.cli import app
from editz.fsutil import read_json

runner = CliRunner()
DEFAULT_INSP = Path("~/Movies/editz/samples/IMG_20250709_164528_00_005.insp").expanduser()
INSP = Path(os.environ.get("EDITZ_SAMPLE_INSP", DEFAULT_INSP)).expanduser()
INSV = os.environ.get("EDITZ_SAMPLE_INSV")

pytestmark = [
    pytest.mark.container,
    pytest.mark.skipif(os.environ.get("EDITZ_CONTAINER_TESTS") != "1", reason="set EDITZ_CONTAINER_TESTS=1"),
]


def _invoke(*args: str):
    result = runner.invoke(app, list(args))
    assert result.exit_code == 0, result.output
    return result


def _project_root(name: str) -> Path:
    return config_mod.REPO_ROOT / "projects" / name


@pytest.fixture
def photo_project(tmp_path: Path) -> Path:
    if not INSP.is_file():
        pytest.skip(f"sample photo missing: {INSP}")
    _invoke("new", "photo", str(INSP))
    return _project_root("photo")


def test_photo_probe(photo_project: Path):
    _invoke("probe", "photo")
    (p,) = read_json(photo_project / "probe.json")["sources"].values()
    assert (p["ok"], p["kind"], p["width"], p["height"], p["frame_count"]) == (True, "photo", 11904, 5952, 1)


def test_photo_telemetry(photo_project: Path):
    _invoke("telemetry", "photo")
    (sdir,) = (photo_project / "telemetry").iterdir()
    summary = read_json(sdir / "summary.json")
    assert summary["camera_type"].startswith("Insta360")
    assert set(summary["counts"]) == {"gyro", "gps", "exposure", "timelapse"}
    assert pq.read_table(sdir / "gyro.parquet").num_rows == summary["counts"]["gyro"]
    assert not (sdir / "raw").exists()


def test_photo_template_stitch(photo_project: Path, tmp_path: Path):
    _invoke("probe", "photo")
    (sid,) = read_json(photo_project / "probe.json")["sources"]
    job = tmp_path / "job.json"
    job.write_text(json.dumps({"source": sid, "in_s": 0, "out_s": 1, "params": {
        "stitch_type": "template", "output_width": 1920, "output_height": 960,
        "flowstate": False, "denoise": False, "color": {"warmth": 10}}}))
    _invoke("stitch-frames", "photo", "--job", str(job))
    (result,) = [read_json(p) for p in (photo_project / "stitched").glob("*/result.json")]
    assert result["ok"] is True and result["frames"] == 1
    frame = photo_project / "stitched" / result["key"] / "frames" / result["first"]
    assert frame.stat().st_size > 10_000
    _invoke("stitch-frames", "photo", "--job", str(job))  # second run is a cache hit
    assert read_json(photo_project / "status" / "stitch-frames.status.json")["status"] == "ok"


# ---- real X5 clip: first run of the VideoStitcher path -------------------------------------------------
# Acceptance numbers are for VID_20250416_143628_00_005.insv (one file, two HEVC streams, 25 fps, 24.44 s).

import signal
import statistics
import subprocess
import time

from editz.config import SdkConfig
from editz.ffprobe import probe_file
from editz.proc import run_streaming
from editz.project import load_project
from editz.runtime import build_run_cmd
from editz.sdkrun import json_lines, last_result, layout_for
from editz.stitch import StitchError, StitchJob, StitchParams, run_stitch_jobs

needs_clip = [
    pytest.mark.needs_video,
    pytest.mark.skipif(not INSV, reason="set EDITZ_SAMPLE_INSV to an X5 .insv clip"),
]
FAST = {"stitch_type": "template", "output_width": 1920, "output_height": 960, "flowstate": False,
        "denoise": False}


@pytest.fixture
def video_project() -> tuple[Path, str]:
    _invoke("new", "video", str(Path(INSV).expanduser()))
    root = _project_root("video")
    _invoke("probe", "video")
    (p,) = read_json(root / "probe.json")["sources"].values()
    return root, p["id"]


def _luma_stats(path: Path) -> tuple[float, float]:
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-f", "rawvideo", "-pix_fmt", "gray", "-"],
        capture_output=True, check=True,
    ).stdout
    sample = raw[::97]  # every 97th pixel is plenty for mean/variance
    return statistics.fmean(sample), statistics.pvariance(sample)


def _run_shim(project, source_id: str, job: StitchJob, tmp_path: Path) -> tuple[int, dict | None, list[str]]:
    """Run ins-stitch-frames directly (to check exit code against the final JSON)."""
    from editz.fsutil import write_json
    from editz.stitch import build_shim_job, resolve_job

    probe = __import__("editz.probe", fromlist=["load_probe"]).load_probe(project)
    source, frames, key = resolve_job(project, probe, job)
    layout = layout_for(project, [source])
    out = project.stitched_dir / f"manual-{key}"
    out.mkdir(parents=True, exist_ok=True)
    shim = build_shim_job(job.params, [layout.guest(project.host_path(n)) for n in source.files],
                          layout.project_guest(project, out), frames)
    write_json(out / "shim-job.json", shim.model_dump(mode="json"))
    cmd = build_run_cmd(SdkConfig(), ["ins-stitch-frames", "--job", layout.project_guest(project, out / "shim-job.json")],
                        layout.mounts)
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    return p.returncode, last_result(p.stdout), [str(f) for f in sorted(out.glob("*.jpg"))]


KNOWN_SAMPLES = {  # file name -> exact probe numbers of that one clip (X5, one file with two HEVC streams)
    "VID_20250416_143628_00_005.insv": {"frame_count": 611, "fps": 25.0, "duration_ms": 24440},
}


def _expected() -> dict | None:
    if os.environ.get("EDITZ_SAMPLE_EXPECT"):
        return json.loads(os.environ["EDITZ_SAMPLE_EXPECT"])
    return KNOWN_SAMPLES.get(Path(INSV).name) if INSV else None


@pytest.mark.needs_video
@pytest.mark.skipif(not INSV, reason="set EDITZ_SAMPLE_INSV to an X5 .insv clip")
def test_video_probe_and_telemetry(video_project):
    root, sid = video_project
    (p,) = read_json(root / "probe.json")["sources"].values()
    assert p["kind"] == "video" and p["via"] == "sdk"
    assert p["fps"] > 0 and p["frame_count"] > 0 and p["width"] == 2 * p["height"]
    assert abs(p["frame_count"] - p["fps"] * p["duration_ms"] / 1000) < 1.5
    if (want := _expected()) is not None:
        assert {k: p[k] for k in want} == want
    _invoke("telemetry", "video")
    (sdir,) = (root / "telemetry").iterdir()
    assert read_json(sdir / "summary.json")["counts"]["gyro"] > 0


def _stitch_and_check(root: Path, sid: str, tmp_path: Path, ranges: list[list[int]], params: dict,
                      size: tuple[int, int], label: str) -> dict:
    """Stitch `ranges` through the CLI and assert count/order/2:1/non-black; print wall time and throughput."""
    (p,) = read_json(root / "probe.json")["sources"].values()
    if p["frame_count"] < max(r[1] for r in ranges):
        pytest.skip(f"clip has only {p['frame_count']} frames")
    job = tmp_path / f"job-{label}.json"
    job.write_text(json.dumps({"source": sid, "frame_ranges": ranges, "params": params}))
    t0 = time.monotonic()
    _invoke("stitch-frames", "video", "--job", str(job))
    elapsed = time.monotonic() - t0
    results = [read_json(r) for r in (root / "stitched").glob("*/result.json")]
    (result,) = [r for r in results if r["frame_ranges"] == ranges]
    wanted = [f for s, e in ranges for f in range(s, e)]
    assert result["ok"] is True and result["frames"] == len(wanted)
    assert [m["frame"] for m in result["frame_map"]] == wanted
    assert result["files"] == [m["file"] for m in result["frame_map"]]
    print(f"\n[{label}] {len(wanted)} frames at {size[0]}x{size[1]}: {elapsed:.1f}s wall "
          f"({len(wanted) / elapsed:.2f} fps incl. container start), shim reported {result['seconds']:.1f}s; "
          f"features {result['features']}")
    frames_dir = root / "stitched" / result["key"] / "frames"
    means = []
    for m in result["frame_map"]:
        f = frames_dir / m["file"]
        info = probe_file(f)
        assert (info.width, info.height) == size and info.width == 2 * info.height
        mean, var = _luma_stats(f)
        assert mean > 10 and var > 50, f"{f.name} looks black or flat (mean {mean:.1f}, var {var:.1f})"
        means.append(mean)
    if len(wanted) > 1:
        assert len(set(round(m, 3) for m in means)) > 1  # not N copies of one frame
    return result


@pytest.mark.needs_video
@pytest.mark.skipif(not INSV, reason="set EDITZ_SAMPLE_INSV to an X5 .insv clip")
def test_video_disjoint_ranges_template(video_project, tmp_path):
    root, sid = video_project
    _stitch_and_check(root, sid, tmp_path, [[50, 54], [300, 302]], FAST, (1920, 960), "template")


@pytest.mark.needs_video
@pytest.mark.skipif(not INSV, reason="set EDITZ_SAMPLE_INSV to an X5 .insv clip")
def test_video_default_production_settings(video_project, tmp_path):
    """DYNAMICSTITCH + FlowState + denoise at 3840x1920: the settings the pipeline really uses."""
    root, sid = video_project
    r = _stitch_and_check(root, sid, tmp_path, [[300, 303]], {}, (3840, 1920), "dynamicstitch-flowstate")
    # known-good fixture: both features must really have run, not been skipped, failed or left off
    assert r["features"].get("flowstate") == "on" and r["features"].get("denoise") == "on", r["features"]


@pytest.mark.needs_video
@pytest.mark.skipif(not INSV, reason="set EDITZ_SAMPLE_INSV to an X5 .insv clip")
def test_video_exit_codes_agree_with_final_json(video_project, tmp_path):
    root, sid = video_project
    project = load_project(config_mod.projects_root(config_mod.Config()), "video")
    ok_job = StitchJob(source=sid, frame_ranges=[(10, 12)], params=StitchParams(**FAST))
    code, final, files = _run_shim(project, sid, ok_job, tmp_path)
    assert (code, final["ok"]) == (0, True) and len(files) == 2
    # a malformed job file: exit 2 and E_BAD_JOB
    bad = project.stitched_dir / "bad-job.json"
    bad.write_text("{}")
    layout = layout_for(project, [])
    cmd = build_run_cmd(SdkConfig(), ["ins-stitch-frames", "--job", layout.project_guest(project, bad)], layout.mounts)
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    final = last_result(p.stdout)
    assert p.returncode == 2 and final["ok"] is False and final["error"] == "E_BAD_JOB"


@pytest.mark.needs_video
@pytest.mark.skipif(not INSV, reason="set EDITZ_SAMPLE_INSV to an X5 .insv clip")
def test_video_cancel_after_first_progress(video_project):
    """Ctrl-C (SIGINT to ourselves) after the first progress line must stop the guest through the runtime, end with
    E_CANCELLED / cancelled:true and a non-zero exit, and leave no ok result.json. A watchdog re-sends SIGINT so a
    stuck run fails the test instead of hanging it."""
    root, sid = video_project
    project = load_project(config_mod.projects_root(config_mod.Config()), "video")
    lines: list[str] = []
    codes: list[int] = []
    fired = []

    def streaming(cmd, on_line):
        def on(line):
            lines.append(line)
            on_line(line)
            if not fired and any("progress" in o for o in json_lines(line)):
                fired.append(time.monotonic())
                os.kill(os.getpid(), signal.SIGINT)  # the main thread sits in run_streaming's wait()

        codes.append(run_streaming(cmd, on))
        return codes[-1]

    watchdog = threading.Timer(120, lambda: os.kill(os.getpid(), signal.SIGINT))
    watchdog.start()
    job = StitchJob(source=sid, frame_ranges=[(0, 200)], params=StitchParams(**FAST))
    try:
        with pytest.raises(StitchError):
            run_stitch_jobs(project, SdkConfig(), [job], stream=streaming)
    finally:
        watchdog.cancel()
    assert fired, "never saw a progress line"
    final = last_result("\n".join(lines))
    assert final is not None and final["ok"] is False and final["error"] == "E_CANCELLED"
    assert final["cancelled"] is True
    assert codes[0] != 0
    assert not [p for p in project.stitched_dir.glob("*/result.json") if read_json(p).get("ok")]
    assert not [i for i in _container_ids() if i.startswith("editz-")], "the guest container survived the cancel"


# ---- signals reach the guest through the runtime (apple/container 1.5.0 bug #1941) ----

def _container_ids() -> set[str]:
    out = subprocess.check_output(["container", "list", "--format", "json"], text=True, timeout=15)
    return {x["id"] for x in json.loads(out)}


def test_capture_timeout_reaches_guest_and_removes_container():
    from editz.proc import run_capture
    from editz.runtime import container_name

    script = "trap 'echo CANCELLED; exit 0' INT TERM; echo READY; while :; do sleep 1; done"
    cmd = build_run_cmd(SdkConfig(cpus=1, memory="512m"), ["/bin/sh", "-c", script])
    name = container_name(cmd)
    try:
        start = time.monotonic()
        code, out, err = run_capture(cmd, timeout=10)
        assert code == 124, (code, out, err)
        assert "READY" in out, "the guest must become ready before this test is valid"
        assert "CANCELLED" in out, "host timeout returned without delivering the signal to the guest"
        assert time.monotonic() - start < 35
        assert name not in _container_ids(), "the guest container survived the timeout"
    finally:
        subprocess.run(["container", "delete", "--force", name], capture_output=True, timeout=20)


def test_ctrl_c_reaches_guest():
    from editz.runtime import container_name

    script = "trap 'echo GOT_INT; exit 130' INT; echo READY; while :; do sleep 1; done"
    cmd = build_run_cmd(SdkConfig(cpus=1, memory="512m"), ["/bin/sh", "-c", script])
    name = container_name(cmd)
    lines: list[str] = []

    def on(line):
        lines.append(line)
        if line == "READY":
            os.kill(os.getpid(), signal.SIGINT)

    watchdog = threading.Timer(60, lambda: os.kill(os.getpid(), signal.SIGINT))
    watchdog.start()
    try:
        code = run_streaming(cmd, on)
    finally:
        watchdog.cancel()
        subprocess.run(["container", "delete", "--force", name], capture_output=True, timeout=20)
    assert "GOT_INT" in lines  # the in-container process received SIGINT (its own exit code is 130)
    assert code == 130
