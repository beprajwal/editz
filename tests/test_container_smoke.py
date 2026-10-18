"""Real-container smoke tests. Off by default: EDITZ_CONTAINER_TESTS=1 uv run pytest -m container -v

Photo tests use EDITZ_SAMPLE_INSP (default ~/Movies/editz/samples/IMG_20250709_164528_00_005.insp).
Video tests also need EDITZ_SAMPLE_INSV=/path/to/clip.insv.
"""
import json
import os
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


@pytest.mark.needs_video
@pytest.mark.skipif(not INSV, reason="set EDITZ_SAMPLE_INSV to an X5 .insv clip")
def test_video_probe_telemetry_stitch(tmp_path: Path):
    _invoke("new", "video", str(Path(INSV).expanduser()))
    root = _project_root("video")
    _invoke("probe", "video")
    (p,) = read_json(root / "probe.json")["sources"].values()
    assert p["kind"] == "video" and p["fps"] > 0 and p["frame_count"] > 0 and p["via"] == "sdk"
    _invoke("telemetry", "video")
    (sdir,) = (root / "telemetry").iterdir()
    assert read_json(sdir / "summary.json")["counts"]["gyro"] > 0
    job = tmp_path / "job.json"
    job.write_text(json.dumps({"source": p["id"], "in_s": 0, "out_s": 0.5, "params": {
        "stitch_type": "template", "output_width": 1920, "output_height": 960, "flowstate": False,
        "denoise": False}}))
    _invoke("stitch-frames", "video", "--job", str(job))
    (result,) = [read_json(r) for r in (root / "stitched").glob("*/result.json")]
    assert result["ok"] is True
    assert result["frames"] == result["frame_range"][1] - result["frame_range"][0] > 0
