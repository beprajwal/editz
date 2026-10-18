"""Per-second signals for candidate scoring.

From telemetry (telemetry/<id>/*.parquet): gyro energy (RMS angular speed, rad/s) and GPS speed peak
(m/s, from consecutive fixes). From the proxy, one ffmpeg pass over the horizon band (pitch +-45, where
the sky and the selfie stick matter least): scdet scene-change score and signalstats exposure/colour,
turned into a 0..1 "look" appeal plus warmth and luma for the golden-hour fallback.
"""
import math
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq

from editz.ff import ffmpeg, run_ffmpeg
from editz.fsutil import read_json, write_json
from editz.proc import run_capture
from editz.sdkrun import CaptureRunner
from editz.telemetry import timestamp_units
from editz.timebase import UNITS, is_epoch, origin_seconds, stream_clock, to_seconds

EARTH_RADIUS_M = 6_371_000.0
MAX_SPEED_MPS = 100.0  # faster than this between two fixes is a GPS glitch
DEG_PER_S_HINT = 35.0  # a p99 angular speed above this (2000 deg/s in rad/s) means the data is in deg/s
STAT_KEYS = {
    "lavfi.scd.score": "score",
    "lavfi.signalstats.YAVG": "yavg",
    "lavfi.signalstats.YLOW": "ylow",
    "lavfi.signalstats.YHIGH": "yhigh",
    "lavfi.signalstats.SATAVG": "sat",
    "lavfi.signalstats.UAVG": "u",
    "lavfi.signalstats.VAVG": "v",
}
STATS_VERSION = 2


def n_seconds(duration_s: float) -> int:
    return max(1, math.ceil(duration_s - 1e-6))


def per_second(t: np.ndarray, values: np.ndarray, n: int, how: str,
               notes: list[str] | None = None, label: str = "signal") -> np.ndarray:
    """Reduce samples into n one-second bins [k, k+1): 'rms', 'max' or 'mean'. Empty bins are 0.

    Non-finite samples (NaN/inf) count as 0 and are reported once in `notes`, so one bad sample can't
    poison a whole second (or, through scaling, a whole source)."""
    t, values = np.asarray(t, dtype=np.float64), np.asarray(values, dtype=np.float64)
    bad = ~(np.isfinite(t) & np.isfinite(values))
    if bad.any():
        if notes is not None:
            notes.append(f"{label}: {int(bad.sum())} non-finite sample(s) ignored")
        t, values = np.where(bad, 0.0, t), np.where(bad, 0.0, values)
    bins = np.floor(t).astype(np.int64)
    keep = (bins >= 0) & (bins < n)
    bins, values = bins[keep], values[keep]
    counts = np.bincount(bins, minlength=n).astype(np.float64)
    out = np.zeros(n)
    if how == "max":
        np.maximum.at(out, bins, values)
        return out
    sums = np.bincount(bins, weights=values ** 2 if how == "rms" else values, minlength=n)
    with np.errstate(invalid="ignore", divide="ignore"):
        mean = np.where(counts > 0, sums / np.maximum(counts, 1), 0.0)
    return np.sqrt(mean) if how == "rms" else mean


@dataclass
class Telemetry:
    gyro_rms: np.ndarray | None = None  # per second of video, rad/s; None if missing or unaligned
    gyro_var: float | None = None  # variance of |angular speed| (rad/s)^2; needs no alignment
    speed: np.ndarray | None = None  # per-second peak, m/s; None if missing or unaligned
    median_speed: float | None = None  # m/s; needs no alignment
    fix: tuple[float, float] | None = None  # first valid (lat, lon), signed degrees
    utc_mid: float | None = None  # Unix time of the middle GPS fix, when GPS timestamps are UTC
    notes: list[str] = field(default_factory=list)  # unit/alignment warnings, shown to the user


def _signed(values: np.ndarray, hemi: list[str], negative: str) -> np.ndarray:
    sign = np.array([-1.0 if h == negative else 1.0 for h in hemi])
    named = np.array([h in ("N", "S", "E", "W") for h in hemi])
    return np.where(named, np.abs(values) * sign, values)


def haversine_m(lat1, lon1, lat2, lon2) -> np.ndarray:
    p1, p2 = np.radians(lat1), np.radians(lat2)
    dp, dl = p2 - p1, np.radians(np.asarray(lon2) - np.asarray(lon1))
    a = np.sin(dp / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_M * np.arcsin(np.sqrt(np.clip(a, 0, 1)))


def declared_unit(path: Path, stream: str, camera_type: str) -> tuple[str, bool]:
    """(unit, verified) from the parquet's metadata; files without it get the camera's table."""
    meta = pq.read_schema(path).metadata or {}
    unit, source = meta.get(b"timestamp_unit"), meta.get(b"unit_source")
    if unit and source:
        return unit.decode(), source.decode().startswith("verified")
    unit, source = timestamp_units(camera_type)[stream]
    return unit, source.startswith("verified")


def _declared(path: Path, stream: str, camera: str) -> tuple[str, str, bool]:
    unit, verified = declared_unit(path, stream, camera)
    return unit, stream, verified


def _speeds(lat: np.ndarray, lon: np.ndarray, t: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(midpoint times, m/s) between consecutive fixes; glitches dropped."""
    dist = haversine_m(lat[:-1], lon[:-1], lat[1:], lon[1:])
    dt = np.diff(t)
    with np.errstate(divide="ignore", invalid="ignore"):
        v = np.where(dt > 0, dist / np.where(dt > 0, dt, 1), np.nan)
    ok = np.isfinite(v) & (v < MAX_SPEED_MPS)
    return ((t[:-1] + t[1:]) / 2)[ok], v[ok]


def load_telemetry(tel_dir: Path, duration_s: float) -> Telemetry:
    """Read Plan 2a's telemetry/<id>/ folder. Missing, unknown-unit or unaligned parts stay None, with a note."""
    out = Telemetry()
    summary_file = tel_dir / "summary.json"
    if not summary_file.exists():
        return out
    summary = read_json(summary_file)
    camera = summary.get("camera_type", "")
    first = summary.get("first_timestamp")
    first_unit = summary.get("first_timestamp_unit") or timestamp_units(camera)["first_timestamp"][0]
    n = n_seconds(duration_s)
    gyro_s = None
    origin, note = None, None
    gyro_path = tel_dir / "gyro.parquet"
    gyro = pq.read_table(gyro_path).to_pydict() if gyro_path.exists() else None
    if gyro and len(gyro["timestamp"]) >= 2:
        ts = np.array(gyro["timestamp"])
        clock = stream_clock(ts, *_declared(gyro_path, "gyro", camera))
        out.notes += [clock.warning] if clock.warning else []
        if clock.unit:
            gyro_s = ts * UNITS[clock.unit]
            w = np.sqrt(np.array(gyro["gx"]) ** 2 + np.array(gyro["gy"]) ** 2 + np.array(gyro["gz"]) ** 2)
            if np.percentile(w, 99) > DEG_PER_S_HINT:
                w = np.radians(w)
                out.notes.append("gyro: values look like deg/s; converted to rad/s")
            origin, note = origin_seconds(first, first_unit, gyro_s)
            if origin is not None:
                t = to_seconds(ts, clock.unit, origin)
                inside = (t >= 0) & (t < duration_s)
                out.gyro_rms = per_second(t, w, n, "rms", out.notes, "gyro")
                wf = np.where(np.isfinite(w), w, 0.0)
                out.gyro_var = float(np.var(wf[inside])) if inside.any() else float(np.var(wf))
            else:
                out.gyro_var = float(np.var(np.where(np.isfinite(w), w, 0.0)))
    if gyro_s is None:
        origin, note = origin_seconds(first, first_unit, None)
    out.notes += [note] if note else []
    gps_path = tel_dir / "gps.parquet"
    gps = pq.read_table(gps_path).to_pydict() if gps_path.exists() else None
    if gps and gps["timestamp"]:
        lat = _signed(np.array(gps["latitude"]), gps["north_south"], "S")
        lon = _signed(np.array(gps["longitude"]), gps["east_west"], "W")
        ts = np.array(gps["timestamp"], dtype=np.float64)
        valid = (lat != 0) | (lon != 0)
        lat, lon, ts = lat[valid], lon[valid], ts[valid]
        if len(ts):
            out.fix = (float(lat[0]), float(lon[0]))
            clock = stream_clock(ts, *_declared(gps_path, "gps", camera))
            out.notes += [clock.warning] if clock.warning else []
            if clock.unit:
                secs = ts * UNITS[clock.unit]
                if len(ts) >= 2:
                    mid, v = _speeds(lat, lon, secs)
                    out.median_speed = float(np.median(v)) if len(v) else None
                if is_epoch(secs):
                    out.utc_mid = float(np.median(secs))
                    out.notes.append("gps: timestamps are UTC, not the camera clock; speed peaks not placed in time")
                elif origin is not None and len(ts) >= 2 and len(v):
                    out.speed = per_second(mid - origin, v, n, "max", out.notes, "gps speed")
    return out


def frame_stats_cmd(proxy: Path, fps: float) -> list[str]:
    vf = f"fps={fps:g},crop=iw:ih/2:0:ih/4,scale=256:64,scdet=t=0,signalstats,metadata=print:file=-"
    return ffmpeg("-i", str(proxy), "-vf", vf, "-an", "-f", "null", "-")


def parse_metadata(text: str) -> list[dict]:
    """Parse `metadata=print` output: a `frame:N pts:P pts_time:T` line, then key=value lines."""
    frames: list[dict] = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("frame:"):
            t = float(line.rsplit("pts_time:", 1)[1])
            frames.append({"t": t})
        elif "=" in line and frames:
            key, value = line.split("=", 1)
            if key in STAT_KEYS:
                x = float(value)
                if math.isfinite(x):
                    frames[-1][STAT_KEYS[key]] = x
                else:
                    frames[-1]["nonfinite"] = True  # rejected: the stat stays missing (0) for this frame
    return frames


def frame_stats(proxy: Path, fps: float, cache: Path, run: CaptureRunner = run_capture) -> list[dict]:
    """Per-frame stats of the proxy, cached next to the analysis (keyed by proxy size, mtime and fps)."""
    st = proxy.stat()
    key = {"v": STATS_VERSION, "size": st.st_size, "mtime_ns": st.st_mtime_ns, "fps": fps}
    if cache.exists():
        cached = read_json(cache)
        if cached.get("key") == key:
            return cached["frames"]
    frames = parse_metadata(run_ffmpeg(frame_stats_cmd(proxy, fps), run))
    write_json(cache, {"key": key, "frames": frames})
    return frames


def appeal(yavg: float, ylow: float, yhigh: float, sat: float) -> float:
    """0..1: well exposed (mean luma near 45%), contrasty (10-90% spread) and colourful."""
    exposure = max(0.0, 1 - abs(yavg / 255 - 0.45) / 0.45)
    contrast = min(1.0, (yhigh - ylow) / 255 / 0.6)
    colour = min(1.0, sat / 64)
    return 0.4 * exposure + 0.3 * contrast + 0.3 * colour


@dataclass
class FrameSeries:
    scene: np.ndarray  # per-second peak scdet score / scene_full, clipped to 1
    look: np.ndarray  # per-second mean appeal, 0..1
    warmth: np.ndarray  # per-second mean (V - U) / 255; > 0 is warm (orange), < 0 cool (blue)
    luma: np.ndarray  # per-second mean luma, 0..1
    notes: list[str] = field(default_factory=list)  # e.g. non-finite frame statistics that were ignored


def frame_series(frames: list[dict], n: int, scene_full: float) -> FrameSeries:
    t = np.array([f["t"] for f in frames])
    notes: list[str] = []
    bad = sum(1 for f in frames if f.get("nonfinite"))
    if bad:
        notes.append(f"frame statistics: {bad} frame(s) had non-finite values, ignored")
    get = lambda k: np.array([f.get(k, 0.0) for f in frames])  # noqa: E731
    looks = np.array([appeal(f.get("yavg", 0), f.get("ylow", 0), f.get("yhigh", 0), f.get("sat", 0)) for f in frames])
    return FrameSeries(
        scene=np.minimum(1.0, per_second(t, get("score"), n, "max", notes, "scene") / scene_full),
        look=per_second(t, looks, n, "mean", notes, "look"),
        warmth=per_second(t, (get("v") - get("u")) / 255, n, "mean", notes, "warmth"),
        luma=per_second(t, get("yavg") / 255, n, "mean", notes, "luma"),
        notes=notes,
    )
