"""editz telemetry: ins-telemetry in the container -> telemetry/<id>/{gyro,gps,exposure,timelapse}.parquet.

Timestamps are stored exactly as InsMetaDataSDK reports them; unit normalisation is Plan 2b's job
(candidates). Units have only been checked for gyro, exposure and the origin timestamp on one X5 sample; its GPS and
timelapse streams were empty, so those units are unverified.
"""
import shutil
from pathlib import Path

import pyarrow as pa
import pyarrow.csv as pacsv
import pyarrow.parquet as pq

from editz.config import SdkConfig
from editz.fsutil import read_json, write_json
from editz.proc import run_capture
from editz.project import Project, Source, source_dir
from editz.runtime import build_run_cmd
from editz.sdkrun import SHIM_TIMEOUT, CaptureRunner, explain_exit, last_result, layout_for

SCHEMAS: dict[str, pa.Schema] = {
    "gyro": pa.schema([("timestamp", pa.int64())] + [(c, pa.float64()) for c in ("ax", "ay", "az", "gx", "gy", "gz")]),
    "gps": pa.schema([
        ("timestamp", pa.int64()), ("latitude", pa.float64()), ("north_south", pa.string()),
        ("longitude", pa.float64()), ("east_west", pa.string()), ("altitude", pa.float64()),
    ]),
    "exposure": pa.schema([("timestamp", pa.int64()), ("shutter_speed_s", pa.float64())]),
    "timelapse": pa.schema([("timestamp", pa.int64())]),
}


# Timestamp units, recorded with their provenance in each parquet's metadata (`timestamp_unit`,
# `unit_source`) and in summary.json (`first_timestamp_unit[_source]`). Values are stored as the SDK reports
# them; readers convert (editz/timebase.py).
# DOCUMENTED: InsMetaDataSDK 2.0.2 headers. exposure/timelapse "in milliseconds"; gps contradictory (field
#   `timestampMs`, comment "in seconds"); gyro not stated; GetFirstTimeStamp "used for GyroData", "return ms".
# VERIFIED: what a real file showed, overriding the headers. Insta360 X5, fw v0.8.50_build1
#   (VID_20250416_143628_00_005.insv, 24.44 s): gyro 1 kHz from 1823976 to 26547507, exposure 25 Hz from
#   1833394, first_timestamp 2033409: one microsecond clock, with 0.209 s of gyro pre-roll.
DOCUMENTED_UNITS = {"gyro": "undocumented", "gps": "ms|s", "exposure": "ms", "timelapse": "ms", "first_timestamp": "ms"}
VERIFIED_UNITS = {"Insta360 X5": {"gyro": "us", "exposure": "us", "first_timestamp": "us"}}
DOCUMENTED_SOURCE = "InsMetaDataSDK 2.0.2 headers"
VERIFIED_SOURCE = "verified on an Insta360 X5 file (fw v0.8.50_build1)"


def timestamp_units(camera_type: str) -> dict[str, tuple[str, str]]:
    """stream (and "first_timestamp") -> (unit, provenance) for a camera."""
    verified = VERIFIED_UNITS.get(camera_type, {})
    return {k: (verified[k], VERIFIED_SOURCE) if k in verified else (v, DOCUMENTED_SOURCE)
            for k, v in DOCUMENTED_UNITS.items()}


class TelemetryError(Exception):
    """Raised with every per-source failure; `done` holds the summaries of sources that did succeed."""

    def __init__(self, message: str, done: list[dict] | None = None) -> None:
        super().__init__(message)
        self.done = done or []


def csv_to_parquet(
    csv_path: Path, parquet_path: Path, schema: pa.Schema, unit: tuple[str, str] = ("undocumented", "unknown")
) -> int:
    """Convert one shim CSV with a fixed schema (header-only CSVs give empty, typed tables). Returns rows."""
    table = pacsv.read_csv(
        csv_path,
        convert_options=pacsv.ConvertOptions(
            column_types={f.name: f.type for f in schema},
            strings_can_be_null=False,
            quoted_strings_can_be_null=False,
        ),
    ).select(schema.names)
    metadata = {"timestamp_unit": unit[0], "unit_source": unit[1]}
    pq.write_table(table.cast(schema).replace_schema_metadata(metadata), parquet_path)
    return table.num_rows


def summary_path(project: Project, source_id: str) -> Path:
    return source_dir(project.root, "telemetry", source_id) / "summary.json"


def extract_one(project: Project, source: Source, cfg: SdkConfig, capture: CaptureRunner = run_capture) -> dict:
    out_dir = source_dir(project.root, "telemetry", source.id)  # validated: rmtree below can't leave telemetry/
    raw = out_dir / "raw"
    shutil.rmtree(out_dir, ignore_errors=True)
    raw.mkdir(parents=True)
    layout = layout_for(project, [source])
    # Metadata lives in the first stream (_00_) of a recording.
    args = ["ins-telemetry", layout.guest(project.host_path(source.files[0])), layout.project_guest(project, raw)]
    code, out, err = capture(build_run_cmd(cfg, args, layout.mounts), SHIM_TIMEOUT)
    result = last_result(out)
    if result is None:
        raise TelemetryError(f"{source.id}: ins-telemetry gave no result ({explain_exit(code)}): {err.strip()[-400:]}")
    if not result["ok"]:
        raise TelemetryError(f"{source.id}: {result.get('error')}: {result.get('message')}")
    rows = {}
    units = timestamp_units(result["camera_type"])
    for stream, schema in SCHEMAS.items():
        rows[stream] = csv_to_parquet(raw / result["files"][stream], out_dir / f"{stream}.parquet", schema,
                                      units[stream])
    shutil.rmtree(raw)
    warnings = [
        f"{stream}: shim reported {result['counts'][stream]} rows, parquet has {n}"
        for stream, n in rows.items()
        if stream in result.get("counts", {}) and result["counts"][stream] != n
    ]
    summary = {
        "source": source.id,
        "inputs": sorted(source.files),
        "warnings": warnings,
        "camera_type": result["camera_type"],
        "firmware": result["firmware"],
        "serial": result["serial"],
        "first_timestamp": result["first_timestamp"],
        "first_timestamp_unit": units["first_timestamp"][0],
        "first_timestamp_unit_source": units["first_timestamp"][1],
        "counts": rows,
        "files": {stream: f"{stream}.parquet" for stream in SCHEMAS},
    }
    write_json(summary_path(project, source.id), summary)
    return summary


def _up_to_date(project: Project, source: Source) -> bool:
    path = summary_path(project, source.id)
    if not path.exists():
        return False
    try:
        summary = read_json(path)
    except (OSError, ValueError):  # unreadable or corrupt: redo it
        return False
    if not isinstance(summary, dict) or summary.get("inputs") != sorted(source.files):
        return False
    return all((path.parent / f"{stream}.parquet").is_file() for stream in SCHEMAS)  # a deleted parquet = redo


def run_telemetry(
    project: Project, cfg: SdkConfig, force: bool = False, capture: CaptureRunner = run_capture
) -> list[dict]:
    """Extract telemetry for every source without an up-to-date summary.json (all with force).

    A failing source does not stop the others; all failures are reported together in one TelemetryError.
    """
    done: list[dict] = []
    failures: list[str] = []
    for source in project.manifest.sources:
        if not force and _up_to_date(project, source):
            continue
        try:
            done.append(extract_one(project, source, cfg, capture))
        except TelemetryError as e:
            failures.append(str(e))
    if failures:
        raise TelemetryError("; ".join(failures), done)
    return done
