from datetime import UTC, datetime
from pathlib import Path

import pytest

from editz.status import StageStatus, outputs_exist, read_status, stage, status_path, write_status

T0 = datetime(2026, 10, 18, 12, 0, tzinfo=UTC)


def fake_clock(*values: float):
    it = iter(values)
    return lambda: next(it)


def test_status_path_project_and_reel(tmp_path: Path):
    assert status_path(tmp_path, "probe") == tmp_path / "status" / "probe.status.json"
    assert status_path(tmp_path, "compose", reel=2) == tmp_path / "status" / "2" / "compose.status.json"


def test_write_read_roundtrip(tmp_path: Path):
    s = StageStatus(stage="probe", status="ok", duration_s=1.5, started_at=T0)
    write_status(tmp_path, s)
    assert read_status(tmp_path, "probe") == s


def test_read_missing_is_none(tmp_path: Path):
    assert read_status(tmp_path, "probe") is None


def test_stage_ok(tmp_path: Path):
    with stage(tmp_path, "probe", clock=fake_clock(10.0, 12.25), now=lambda: T0):
        pass
    s = read_status(tmp_path, "probe")
    assert (s.status, s.error, s.duration_s, s.started_at) == ("ok", None, 2.25, T0)


def test_stage_failed_records_error_and_reraises(tmp_path: Path):
    with pytest.raises(RuntimeError, match="boom"):
        with stage(tmp_path, "telemetry", clock=fake_clock(0.0, 1.0), now=lambda: T0):
            raise RuntimeError("boom")
    s = read_status(tmp_path, "telemetry")
    assert (s.status, s.error) == ("failed", "boom")


def test_stage_interrupt_recorded(tmp_path: Path):
    with pytest.raises(KeyboardInterrupt):
        with stage(tmp_path, "stitch-frames", clock=fake_clock(0.0, 1.0), now=lambda: T0):
            raise KeyboardInterrupt
    assert read_status(tmp_path, "stitch-frames").error == "interrupted"


def test_stage_skipped(tmp_path: Path):
    with stage(tmp_path, "probe", reel=1, clock=fake_clock(0.0, 0.0), now=lambda: T0) as run:
        run.skip("probe.json up to date")
    s = read_status(tmp_path, "probe", reel=1)
    assert (s.status, s.error) == ("skipped", "probe.json up to date")


def test_outputs_exist(tmp_path: Path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_text("")
    assert outputs_exist([a]) is True
    assert outputs_exist([a, b]) is False
    assert outputs_exist([]) is False


def test_stage_clean_exit_is_ok_and_reraised(tmp_path: Path):
    import typer

    with pytest.raises(typer.Exit):
        with stage(tmp_path, "probe", clock=fake_clock(0.0, 1.0), now=lambda: T0):
            raise typer.Exit(0)
    assert read_status(tmp_path, "probe").status == "ok"
    with pytest.raises(SystemExit):
        with stage(tmp_path, "telemetry", clock=fake_clock(0.0, 1.0), now=lambda: T0):
            raise SystemExit(0)
    assert read_status(tmp_path, "telemetry").status == "ok"


def test_stage_nonzero_exit_is_failed(tmp_path: Path):
    import typer

    with pytest.raises(typer.Exit):
        with stage(tmp_path, "probe", clock=fake_clock(0.0, 1.0), now=lambda: T0):
            raise typer.Exit(2)
    s = read_status(tmp_path, "probe")
    assert (s.status, s.error) == ("failed", "exit 2")
