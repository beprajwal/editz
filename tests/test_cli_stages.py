import json
from pathlib import Path

from typer.testing import CliRunner

import editz.cli as cli
import editz.config as config_mod
from editz.cli import app
from editz.probe import ProbeFile, SourceProbe
from editz.status import read_status

runner = CliRunner()
SID = "VID_20261012_101500_007"


def _new(tmp_path: Path):
    card = tmp_path / "card"
    card.mkdir()
    (card / "VID_20261012_101500_00_007.insv").write_bytes(b"x")
    assert runner.invoke(app, ["new", "trip", str(card)]).exit_code == 0
    return config_mod.REPO_ROOT / "projects" / "trip"


def _probe_file(ok=True):
    return ProbeFile(sources={SID: SourceProbe(id=SID, kind="video", ok=ok, error=None if ok else "E_OPEN_FILE: x",
                                               width=7680, height=3840, fps=30.0, duration_ms=10000,
                                               frame_count=300)})


def test_probe_prints_and_records_ok(tmp_path: Path, monkeypatch):
    root = _new(tmp_path)
    monkeypatch.setattr(cli, "run_probe", lambda project, cfg, force, overrides=None: (_probe_file(), [SID]))
    result = runner.invoke(app, ["probe", "trip"])
    assert result.exit_code == 0, result.output
    assert f"* {SID}: video 7680x3840 30 fps 10 s (300 frames)" in result.output
    assert read_status(root, "probe").status == "ok"


def test_probe_prints_the_stream_size_of_a_prestitched_file(tmp_path: Path, monkeypatch):
    """#45: the SDK reports its logical 1920x1920 for an X5 EAC .insv; the picture is the 3264x2176 stream."""
    _new(tmp_path)
    eac = _probe_file()
    eac.sources[SID] = eac.sources[SID].model_copy(update={"width": 1920, "height": 1920, "layout": "eac",
                                                           "stream_width": 3264, "stream_height": 2176})
    monkeypatch.setattr(cli, "run_probe", lambda project, cfg, force, overrides=None: (eac, [SID]))
    result = runner.invoke(app, ["probe", "trip"])
    assert f"* {SID}: video 3264x2176 (SDK 1920x1920) 30 fps 10 s (300 frames, layout eac)" in result.output


def test_probe_up_to_date_is_skipped(tmp_path: Path, monkeypatch):
    root = _new(tmp_path)
    monkeypatch.setattr(cli, "run_probe", lambda project, cfg, force, overrides=None: (_probe_file(), []))
    assert runner.invoke(app, ["probe", "trip"]).exit_code == 0
    assert read_status(root, "probe").status == "skipped"


def test_probe_failure_exits_1_and_records_failed(tmp_path: Path, monkeypatch):
    root = _new(tmp_path)
    monkeypatch.setattr(cli, "run_probe", lambda project, cfg, force, overrides=None: (_probe_file(ok=False), [SID]))
    result = runner.invoke(app, ["probe", "trip"])
    assert result.exit_code == 1
    assert "E_OPEN_FILE: x" in result.output
    assert read_status(root, "probe").status == "failed"


def test_telemetry_prints_counts(tmp_path: Path, monkeypatch):
    _new(tmp_path)
    summary = {"source": SID, "camera_type": "Insta360 X5", "firmware": "v1", "counts": {"gyro": 5, "gps": 0,
               "exposure": 1, "timelapse": 0}}
    monkeypatch.setattr(cli, "run_telemetry", lambda project, cfg, force, overrides=None: [summary])
    result = runner.invoke(app, ["telemetry", "trip"])
    assert result.exit_code == 0, result.output
    assert f"{SID}: Insta360 X5 fw v1: gyro 5, gps 0, exposure 1" in result.output


def test_stitch_frames_reads_job_file(tmp_path: Path, monkeypatch):
    _new(tmp_path)
    job = tmp_path / "job.json"
    job.write_text(json.dumps({"source": SID, "in_s": 1, "out_s": 2}))
    seen = {}

    def fake(project, cfg, jobs, force, on_progress):
        seen["jobs"] = jobs
        on_progress("k1", 100)
        return [{"key": "k1", "frames": 30, "source": SID, "features": {"denoise": "failed"}}]

    monkeypatch.setattr(cli, "run_stitch_jobs", fake)
    result = runner.invoke(app, ["stitch-frames", "trip", "--job", str(job)])
    assert result.exit_code == 0, result.output
    assert seen["jobs"][0].in_s == 1
    assert f"k1: stitched 30 frame(s) of {SID}  (features failed: denoise)" in result.output


def test_stitch_frames_bad_job_file(tmp_path: Path):
    _new(tmp_path)
    job = tmp_path / "job.json"
    job.write_text('{"source": "x", "in_s": 2, "out_s": 1}')
    result = runner.invoke(app, ["stitch-frames", "trip", "--job", str(job)])
    assert result.exit_code == 1
    assert "invalid job file" in result.output


def test_import_stitched_cli(tmp_path: Path, monkeypatch):
    import functools

    from editz.ffprobe import VideoInfo
    from editz.import_stitched import import_stitched

    root = _new(tmp_path)
    mp4 = tmp_path / "s.mp4"
    mp4.write_bytes(b"mp4")
    fake_probe = lambda p: VideoInfo(codec="h264", width=3840, height=1920)  # noqa: E731
    monkeypatch.setattr(cli, "import_stitched", functools.partial(import_stitched, probe=fake_probe))
    result = runner.invoke(app, ["import-stitched", "trip", str(mp4)])
    assert result.exit_code == 0, result.output
    assert (root / "stitched" / "imported" / "s.mp4").is_file()
    assert "3840x1920, h264" in result.output


def test_telemetry_failure_prints_done_and_exits_1(tmp_path: Path, monkeypatch):
    from editz.telemetry import TelemetryError

    root = _new(tmp_path)
    ok = {"source": SID, "camera_type": "Insta360 X5", "firmware": "v1", "warnings": ["gyro: shim reported 5 rows, "
          "parquet has 2"], "counts": {"gyro": 2, "gps": 0, "exposure": 0, "timelapse": 0}}

    def fake(project, cfg, force):
        raise TelemetryError("other: E_PARSE_METADATA: bad", [ok])

    monkeypatch.setattr(cli, "run_telemetry", fake)
    result = runner.invoke(app, ["telemetry", "trip"])
    assert result.exit_code == 1
    assert f"{SID}: Insta360 X5 fw v1: gyro 2" in result.output and "E_PARSE_METADATA: bad" in result.output
    assert "shim reported 5 rows" in result.output
    assert read_status(root, "telemetry").status == "failed"
