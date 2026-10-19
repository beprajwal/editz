"""Synthetic test media, made with ffmpeg and pyarrow, so golden tests run without real X5 footage.

- equirect_clip: 12 s 2:1 "proxy" with three shots and hard cuts at 4 s and 8 s:
  dark static grey (0-4 s), colourful moving testsrc2 (4-8 s), mid grey static (8-12 s).
- moving_box_clip: a white box gliding along the horizon from yaw -30 to +30 degrees.
- dual_fisheye: re-projects an equirect clip into a side-by-side dual-fisheye "LRV" (black outside the circles).
- two_stream_insv: the same two fisheyes as two square video streams in one file, the way a real X5 .insv
  stores its lenses (checked on VID_20250416_143628_00_005.insv: 2 x HEVC 3840x3840 @ 25 fps + AAC).
- click_track: clicks at a known BPM with an accent every 4th beat over a tone bed, and a quiet-to-loud
  jump (a "drop").
- write_telemetry / write_probe: the files Plan 2a's probe/telemetry stages would have written, laid out like
  the real X5 file (one microsecond clock, unit metadata), with pre-roll / late-start / other-camera options.
- new_project / install_proxy: a project with placeholder .insv files, and a clip installed as a proxy.
- cli_new: the same project made through `editz new` (lands under the tests' patched REPO_ROOT).
"""
import math
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from typer.testing import CliRunner

import editz.config as config_mod
from editz.cli import app
from editz.ffprobe import probe_file
from editz.fsutil import write_json
from editz.probe import SourceProbe, load_probe
from editz.project import Project, create_project
from editz.proxy import ProxyMeta, publish_proxy
from editz.telemetry import SCHEMAS, timestamp_units

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not on PATH")

VIDEO = "VID_20261012_101500_00_007.insv"
LRV = "LRV_20261012_101500_01_007.lrv"
SID = "VID_20261012_101500_007"


def new_project(tmp_path: Path, *names: str, lrv: Path | None = None, insv: Path | None = None) -> Project:
    """projects/trip with placeholder .insv files (default: one VIDEO), optionally a real LRV or a real
    (synthetic) two-stream .insv as VIDEO."""
    card = tmp_path / "card"
    card.mkdir(exist_ok=True)
    for name in names or (VIDEO,):
        (card / name).write_bytes(b"x")
    if insv is not None:
        insv.replace(card / VIDEO)
    if lrv is not None:
        lrv.rename(card / LRV)
    project, _ = create_project(tmp_path / "projects", "trip", [card])
    return project


def cli_new(tmp_path: Path) -> Path:
    card = tmp_path / "card"
    card.mkdir()
    (card / VIDEO).write_bytes(b"x")
    result = CliRunner().invoke(app, ["new", "trip", str(card)])
    assert result.exit_code == 0, result.output
    return config_mod.REPO_ROOT / "projects" / "trip"


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y", *args], check=True)


def _x264(path: Path, fps: int) -> list[str]:
    return ["-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast", "-g", str(fps), "-f", "mp4", str(path)]


def equirect_clip(path: Path, width: int = 480, fps: int = 10) -> Path:
    h = width // 2
    _ffmpeg(
        "-f", "lavfi", "-i", f"color=c=0x202020:s={width}x{h}:r={fps}:d=4",
        "-f", "lavfi", "-i", f"testsrc2=s={width}x{h}:r={fps}:d=4",
        "-f", "lavfi", "-i", f"color=c=0x808080:s={width}x{h}:r={fps}:d=4",
        "-filter_complex", "[0][1][2]concat=n=3:v=1:a=0", *_x264(path, fps),
    )
    return path


def moving_box_clip(path: Path, width: int = 960, fps: int = 10, seconds: int = 4,
                    yaw_from: float = -30.0, yaw_to: float = 30.0) -> Path:
    h = width // 2
    box = width // 24
    x0 = (yaw_from / 360 + 0.5) * width - box / 2
    x1 = (yaw_to / 360 + 0.5) * width - box / 2
    x = f"{x0:.2f}+({x1 - x0:.2f})*t/{seconds}"
    _ffmpeg(
        "-f", "lavfi", "-i", f"color=c=0x101010:s={width}x{h}:r={fps}:d={seconds}",
        "-f", "lavfi", "-i", f"color=c=white:s={box}x{box}:r={fps}:d={seconds}",
        "-filter_complex", f"[0][1]overlay=x='{x}':y={h // 2 - box // 2}:eval=frame", *_x264(path, fps),
    )
    return path


def dual_fisheye(src: Path, dst: Path, fov: float = 193.0, fps: int = 10) -> Path:
    inside = "lte(hypot(mod(X,W/2)-W/4,Y-H/2),H/2)"
    _ffmpeg(
        "-i", str(src),
        "-vf", f"v360=e:dfisheye:h_fov={fov:g}:v_fov={fov:g},format=gbrp,"
               f"geq=r='r(X,Y)*{inside}':g='g(X,Y)*{inside}':b='b(X,Y)*{inside}'",
        *_x264(dst, fps),
    )
    return dst


def two_stream_insv(src: Path, dst: Path, fov: float = 193.0, fps: int = 10) -> Path:
    inside = "lte(hypot(mod(X,W/2)-W/4,Y-H/2),H/2)"
    _ffmpeg(
        "-i", str(src),
        "-filter_complex", f"[0]v360=e:dfisheye:h_fov={fov:g}:v_fov={fov:g},format=gbrp,"
                           f"geq=r='r(X,Y)*{inside}':g='g(X,Y)*{inside}':b='b(X,Y)*{inside}',split[a][b];"
                           "[a]crop=iw/2:ih:0:0,format=yuv420p[front];[b]crop=iw/2:ih:iw/2:0,format=yuv420p[back]",
        "-map", "[front]", "-map", "[back]", "-c:v", "libx264", "-preset", "ultrafast", "-g", str(fps),
        "-f", "mp4", str(dst),
    )
    return dst


def click_track(path: Path, bpm: float = 120.0, seconds: float = 16.0, drop_at: float = 8.0) -> Path:
    beat = 60.0 / bpm
    gain = f"if(lt(t,{drop_at:g}),0.25,0.9)*if(eq(mod(floor(t/{beat:g}),4),0),1,0.45)"
    bed = f"if(lt(t,{drop_at:g}),0.03,0.3)*sin(2*PI*220*t)"  # a sustained tone, so loudness is continuous
    click = f"{gain}*sin(2*PI*1000*t)*exp(-60*mod(t,{beat:g}))+{bed}"
    _ffmpeg("-f", "lavfi", "-i", f"aevalsrc='{click}':s=44100:d={seconds:g}", "-c:a", "libmp3lame", "-b:a", "128k",
            str(path))
    return path


def peaky_track(path: Path, seconds: float = 12.0, rate: int = 44100, bpm: float = 120.0) -> Path:
    """A dense, brickwalled funk-ish bed with strong inter-sample peaks (a tone at fs/4 sampled at 45 degrees, hard
    kicks and clipped noise), as a 44.1 kHz WAV: the worst case for a true-peak ceiling after resampling + AAC."""
    t = np.arange(int(seconds * rate)) / rate
    rng = np.random.default_rng(7)
    isp = np.sin(2 * np.pi * (rate / 4) * t + np.pi / 4)  # samples at +-0.707, the waveform peaks at 1.0
    beat = 60.0 / bpm
    ph = np.mod(t, beat)
    kick = np.sin(2 * np.pi * 55 * ph) * np.exp(-18 * ph)
    hat = rng.standard_normal(t.size) * np.exp(-90 * np.mod(t, beat / 2))
    mix = 0.45 * isp * (0.6 + 0.4 * np.sin(2 * np.pi * 0.5 * t)) + 0.9 * kick + 0.5 * hat
    mix = np.clip(mix / np.max(np.abs(mix)) * 1.3, -0.999, 0.999)  # clipped flat tops: brickwalled master
    stereo = np.stack([mix, np.roll(mix, 3)], axis=1)
    pcm = (stereo * 32767).astype("<i2").tobytes()
    import wave
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return path


def write_probe(project: Project, sid: str = SID, fps: float = 10.0, duration_s: float = 12.0) -> None:
    probe = load_probe(project)
    probe.sources[sid] = SourceProbe(id=sid, kind="video", ok=True, width=7680, height=3840, fps=fps,
                                     duration_ms=round(duration_s * 1000), frame_count=round(fps * duration_s),
                                     inputs=sorted(project.source(sid).files))
    write_json(project.probe_path, probe.model_dump(mode="json"))


def _parquet(table: pa.Table, path: Path, unit: tuple[str, str]) -> None:
    pq.write_table(table.replace_schema_metadata({"timestamp_unit": unit[0], "unit_source": unit[1]}), path)


def write_telemetry(
    project: Project,
    sid: str = SID,
    duration_s: float = 12.0,
    gyro_hz: int = 200,
    burst: tuple[float, float] | None = (9.0, 10.0),
    burst_rad_s: float = 6.0,
    speed_mps: float | None = 1.5,
    gps_epoch_ms: int | None = None,
    latlon: tuple[float, float] = (27.7172, 85.3240),
    origin_us: int = 5_000_000,
    gyro_from_s: float = 0.0,
    gps_from_s: float = 0.0,
    first_timestamp: int | None = None,
    camera: str = "Insta360 X5",
) -> Path:
    """Telemetry as Plan 2a writes it, laid out like the real X5 file: one microsecond camera clock.

    Video t = 0 is `first_timestamp` = origin_us. Gyro (rad/s, noise + an optional burst at video time
    `burst`) and exposure are in microseconds on that clock; gyro starts at video time gyro_from_s
    (negative = pre-roll, as on the real file). GPS (10 Hz, heading north at speed_mps) starts at gps_from_s,
    in camera-clock milliseconds, or in Unix epoch milliseconds when gps_epoch_ms is given (X5 GPS is
    unverified). Unit metadata comes from telemetry.timestamp_units(camera), as Plan 2a records it.
    """
    out = project.telemetry_dir / sid
    out.mkdir(parents=True, exist_ok=True)
    units = timestamp_units(camera)
    rng = np.random.default_rng(7)
    t = np.arange(gyro_from_s, duration_s, 1 / gyro_hz)
    g = rng.normal(0, 0.05, size=(len(t), 3))
    if burst:
        on = (t >= burst[0]) & (t < burst[1])
        g[on] += burst_rad_s * np.sin(2 * math.pi * 3 * t[on])[:, None]
    a = rng.normal(0, 0.02, size=(len(t), 3)) + np.array([0, 0, 1.0])
    ts = np.round(origin_us + t * 1e6).astype(np.int64)
    _parquet(pa.table({"timestamp": ts, "ax": a[:, 0], "ay": a[:, 1], "az": a[:, 2],
                       "gx": g[:, 0], "gy": g[:, 1], "gz": g[:, 2]}, schema=SCHEMAS["gyro"]),
             out / "gyro.parquet", units["gyro"])
    n_gps = 0
    if speed_mps is None:
        gps = SCHEMAS["gps"].empty_table()
    else:
        tg = np.arange(gps_from_s, duration_s, 0.1)
        n_gps = len(tg)
        lat = latlon[0] + speed_mps * tg / 111_320.0
        base = gps_epoch_ms if gps_epoch_ms else origin_us / 1000
        gts = np.round(base + tg * 1000).astype(np.int64)
        gps = pa.table({"timestamp": gts, "latitude": lat, "north_south": ["N"] * n_gps,
                        "longitude": np.full(n_gps, latlon[1]), "east_west": ["E"] * n_gps,
                        "altitude": np.full(n_gps, 1400.0)}, schema=SCHEMAS["gps"])
    _parquet(gps, out / "gps.parquet", units["gps"])
    te = np.arange(0, duration_s, 0.04)  # 25 Hz, like the real file
    _parquet(pa.table({"timestamp": np.round(origin_us + te * 1e6).astype(np.int64),
                       "shutter_speed_s": np.full(len(te), 1 / 500)}, schema=SCHEMAS["exposure"]),
             out / "exposure.parquet", units["exposure"])
    _parquet(SCHEMAS["timelapse"].empty_table(), out / "timelapse.parquet", units["timelapse"])
    write_json(out / "summary.json", {
        "source": sid, "inputs": sorted(project.source(sid).files), "warnings": [],
        "camera_type": camera, "firmware": "test", "serial": "TEST",
        "first_timestamp": origin_us if first_timestamp is None else first_timestamp,
        "first_timestamp_unit": units["first_timestamp"][0], "first_timestamp_unit_source": units["first_timestamp"][1],
        "counts": {"gyro": len(t), "gps": n_gps, "exposure": len(te), "timelapse": 0},
        "files": {s: f"{s}.parquet" for s in SCHEMAS},
    })
    return out


def install_proxy(project: Project, sid: str, clip: Path) -> None:
    """Use an equirect clip as the source's proxy, as if `editz proxy` had made it from an LRV."""
    info = probe_file(clip)
    publish_proxy(project, sid, clip, ProxyMeta(source=sid, via="lrv", layout="equirect", width=info.width,
                                                height=info.height, fps=info.fps, duration_s=round(info.duration_s, 3)))


def eac_clip(src: Path, dst: Path, fps: int = 10, face: int = 240) -> Path:
    """An equirect clip re-projected into a camera-stitched 3x2 equi-angular cubemap (like a real X5 .insv:
    ONE video stream, 3:2)."""
    _ffmpeg("-i", str(src), "-vf", f"v360=input=e:output=eac:w={3 * face}:h={2 * face}", *_x264(dst, fps))
    return dst
