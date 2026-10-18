import json
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from editz.config import SdkConfig
from editz.fsutil import read_json
from editz.project import create_project
from editz.telemetry import (
    SCHEMAS, TelemetryError, csv_to_parquet, run_telemetry, summary_path, timestamp_units,
)

VIDEO = "VID_20261012_101500_00_007.insv"
GYRO_CSV = "timestamp,ax,ay,az,gx,gy,gz\n5460211,-0.82,-0.69,0.07,0.017,0.027,-0.129\n5461211,-0.82,-0.68,0.07,0.021,0.022,-0.121\n"


def test_csv_to_parquet_typed(tmp_path: Path):
    (tmp_path / "gyro.csv").write_text(GYRO_CSV)
    assert csv_to_parquet(tmp_path / "gyro.csv", tmp_path / "gyro.parquet", SCHEMAS["gyro"]) == 2
    t = pq.read_table(tmp_path / "gyro.parquet")
    assert t.schema == SCHEMAS["gyro"]
    assert t.column("timestamp").to_pylist() == [5460211, 5461211]


def test_csv_to_parquet_header_only_and_empty_hemisphere(tmp_path: Path):
    (tmp_path / "e.csv").write_text("timestamp,shutter_speed_s\n")
    assert csv_to_parquet(tmp_path / "e.csv", tmp_path / "e.parquet", SCHEMAS["exposure"]) == 0
    assert pq.read_table(tmp_path / "e.parquet").schema == SCHEMAS["exposure"]
    (tmp_path / "g.csv").write_text(
        "timestamp,latitude,north_south,longitude,east_west,altitude\n1,27.7,N,85.3,E,1400.000\n2,0.0,,0.0,,0.000\n"
    )
    csv_to_parquet(tmp_path / "g.csv", tmp_path / "g.parquet", SCHEMAS["gps"])
    assert pq.read_table(tmp_path / "g.parquet").column("north_south").to_pylist() == ["N", ""]


def _project(tmp_path: Path):
    (tmp_path / "card").mkdir()
    (tmp_path / "card" / VIDEO).write_bytes(b"x")
    project, _ = create_project(tmp_path / "projects", "trip", [tmp_path / "card"])
    return project


class FakeTelemetry:
    """Pretends to be the container: writes the CSVs into the host folder behind /project."""

    def __init__(self, project, ok=True):
        self.project, self.ok, self.cmds = project, ok, []

    def __call__(self, cmd, timeout):
        self.cmds.append(cmd)
        out_dir = self.project.root / Path(cmd[-1]).relative_to("/project")
        if not self.ok:
            return 1, json.dumps({"ok": False, "error": "E_PARSE_METADATA", "message": "bad"}) + "\n", ""
        (out_dir / "gyro.csv").write_text(GYRO_CSV)
        (out_dir / "gps.csv").write_text("timestamp,latitude,north_south,longitude,east_west,altitude\n")
        (out_dir / "exposure.csv").write_text("timestamp,shutter_speed_s\n1000,0.001\n")
        (out_dir / "timelapse.csv").write_text("timestamp\n")
        result = {"ok": True, "camera_type": "Insta360 X5", "firmware": "v1.1.22_build1", "serial": "IAHEA",
                  "first_timestamp": 6098934, "counts": {"gyro": 2, "gps": 0, "exposure": 1, "timelapse": 0},
                  "files": {s: f"{s}.csv" for s in ("gyro", "gps", "exposure", "timelapse")}}
        return 0, json.dumps(result) + "\n", ""


def test_run_telemetry_writes_parquet_and_summary(tmp_path: Path):
    project = _project(tmp_path)
    fake = FakeTelemetry(project)
    (summary,) = run_telemetry(project, SdkConfig(), capture=fake)
    sid = "VID_20261012_101500_007"
    assert fake.cmds[0][-3:] == ["ins-telemetry", f"/src/0/{VIDEO}", f"/project/telemetry/{sid}/raw"]
    out = project.telemetry_dir / sid
    assert sorted(p.name for p in out.iterdir()) == [
        "exposure.parquet", "gps.parquet", "gyro.parquet", "summary.json", "timelapse.parquet"]
    assert summary["counts"] == {"gyro": 2, "gps": 0, "exposure": 1, "timelapse": 0}
    assert read_json(summary_path(project, sid))["camera_type"] == "Insta360 X5"


def test_run_telemetry_skips_done_unless_forced(tmp_path: Path):
    project = _project(tmp_path)
    run_telemetry(project, SdkConfig(), capture=FakeTelemetry(project))
    fake = FakeTelemetry(project)
    assert run_telemetry(project, SdkConfig(), capture=fake) == [] and fake.cmds == []
    assert len(run_telemetry(project, SdkConfig(), force=True, capture=fake)) == 1


def test_run_telemetry_error(tmp_path: Path):
    project = _project(tmp_path)
    with pytest.raises(TelemetryError, match="E_PARSE_METADATA: bad"):
        run_telemetry(project, SdkConfig(), capture=FakeTelemetry(project, ok=False))
    assert not summary_path(project, "VID_20261012_101500_007").exists()


def test_parquet_carries_unit_metadata(tmp_path: Path):
    (tmp_path / "gyro.csv").write_text(GYRO_CSV)
    csv_to_parquet(tmp_path / "gyro.csv", tmp_path / "gyro.parquet", SCHEMAS["gyro"], ("us", "verified"))
    meta = pq.read_schema(tmp_path / "gyro.parquet").metadata
    assert (meta[b"timestamp_unit"], meta[b"unit_source"]) == (b"us", b"verified")


def test_units_known_camera_vs_documented():
    x5 = timestamp_units("Insta360 X5")
    assert x5["gyro"][0] == x5["exposure"][0] == x5["first_timestamp"][0] == "us"
    assert x5["gps"] == ("ms|s", "InsMetaDataSDK 2.0.2 headers")  # no GPS on the verified file
    other = timestamp_units("Insta360 X4")
    assert (other["gyro"][0], other["exposure"][0], other["first_timestamp"][0]) == ("undocumented", "ms", "ms")


def test_count_mismatch_is_a_warning(tmp_path: Path):
    project = _project(tmp_path)

    class Lying(FakeTelemetry):
        def __call__(self, cmd, timeout):
            code, out, err = super().__call__(cmd, timeout)
            return code, out.replace('"gyro": 2', '"gyro": 5'), err

    (summary,) = run_telemetry(project, SdkConfig(), capture=Lying(project))
    assert summary["warnings"] == ["gyro: shim reported 5 rows, parquet has 2"]


def test_failures_are_collected_and_others_continue(tmp_path: Path):
    (tmp_path / "card").mkdir()
    for n in (VIDEO, "VID_20261013_080000_00_001.insv", "VID_20261014_080000_00_002.insv"):
        (tmp_path / "card" / n).write_bytes(b"x")
    project, _ = create_project(tmp_path / "projects", "trip", [tmp_path / "card"])

    class Flaky(FakeTelemetry):
        def __call__(self, cmd, timeout):
            if "VID_20261013_080000_001" in cmd[-1]:
                return 1, json.dumps({"ok": False, "error": "E_PARSE_METADATA", "message": "bad"}) + "\n", ""
            return super().__call__(cmd, timeout)

    with pytest.raises(TelemetryError, match="E_PARSE_METADATA: bad") as e:
        run_telemetry(project, SdkConfig(), capture=Flaky(project))
    assert [s["source"] for s in e.value.done] == ["VID_20261012_101500_007", "VID_20261014_080000_002"]


def test_telemetry_reruns_when_recording_gained_streams(tmp_path: Path):
    from editz.project import add_sources

    project = _project(tmp_path)
    run_telemetry(project, SdkConfig(), capture=FakeTelemetry(project))
    (tmp_path / "card" / "VID_20261012_101500_10_007.insv").write_bytes(b"x")
    assert add_sources(project, [tmp_path / "card"]).extended
    fake = FakeTelemetry(project)
    (summary,) = run_telemetry(project, SdkConfig(), capture=fake)
    assert summary["inputs"] == [VIDEO, "VID_20261012_101500_10_007.insv"]
    assert run_telemetry(project, SdkConfig(), capture=fake) == []


def test_summary_records_first_timestamp_unit(tmp_path: Path):
    project = _project(tmp_path)
    run_telemetry(project, SdkConfig(), capture=FakeTelemetry(project))  # camera_type "Insta360 X5"
    summary = read_json(summary_path(project, "VID_20261012_101500_007"))
    assert summary["first_timestamp_unit"] == "us" and "verified" in summary["first_timestamp_unit_source"]
    meta = pq.read_schema(project.telemetry_dir / "VID_20261012_101500_007" / "gyro.parquet").metadata
    assert meta[b"timestamp_unit"] == b"us"
