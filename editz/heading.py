"""Bike-forward heading in stitched space, per moment (issue #65).

Pre-stitched X5 footage is world-stabilised: the picture keeps the horizon and (mostly) the world heading fixed, so
the bike's direction of travel drifts across the 360 frame as the road turns (055: forward at stitched yaw ~0 at
the start, ~20 at 30 s, ~-100 at 120 s, ~-165 at 150 s). A camera path chosen from fixed yaws then lands on the
rider, who sits centimetres behind a tank-mounted camera. This module measures where forward is, every half second.

Two measurements, fused:
- **Gyro.** The camera turns with the bike. Integrating its angular rate about the gravity axis (the accelerometer,
  low-passed) gives the bike's heading change, and the stabiliser turns the picture the other way. Over minutes this
  tracks the picture's drift to within ~40 degrees: the stabiliser does not hold the heading perfectly.
- **The ego template.** Everything that rides along (tank, handlebars, the rider) looks the same in bike
  coordinates. Frames are sampled in stitched space (SAMPLE_FPS, a small equirect), each turned back by the current
  estimate, and their per-pixel median is the template: the ride along stays sharp, the world blurs away. Each frame
  is then matched against the template (circular cross-correlation of a band around the horizon, within
  SEARCH_DEG of the gyro's prediction); the residual, median-smoothed over SMOOTH_S, corrects the gyro. A few
  rounds sharpen the template. Both gyro signs are tried (cameras differ); the better-matching one is kept.
- **Which way is forward.** The template is mirror-symmetric about the bike's axis (tank, bars, the rider's back);
  that gives the axis but not its direction. The camera's front lens faces the road on a vehicle mount and the
  stabiliser starts from the camera's own heading, so forward is the end of the axis nearest stitched yaw 0 over
  the first seconds.

Only pre-stitched sources (eac / equirect) are measured: their stitched space is the file itself, sampled cheaply
with ffmpeg v360. A raw dual-fisheye source has no stitched space until MediaSDK stitches a range, so it gets no
estimate and the Cameraman states forward per clip, as before.

The rider zone (bike coordinates): with the camera on the tank, any view more than RIDER_SIDE_DEG off forward at or
below RIDER_SIDE_PITCH, more than RIDER_BACK_DEG off forward below RIDER_BACK_PITCH, or more than RIDER_KNEE_DEG off
forward below RIDER_KNEE_PITCH is the rider's arms, torso, helmet or knees (measured on the owner's ride: the knees
showed at the edges of every look down over the tank). rider_share() measures how much of a frame looks into it.
"""
import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq

from editz.ff import ffmpeg, iter_raw_frames
from editz.fsutil import read_json, write_json
from editz.probe import load_probe
from editz.project import Project, source_dir
from editz.signals import declared_unit
from editz.timebase import UNITS, origin_seconds, stream_clock, to_seconds
from editz.views import View, flat_to_angles, wrap_yaw

VERSION = 2
SAMPLE_FPS = 2.0
WIDTH, HEIGHT = 256, 128  # sampled equirect: 1.4 degrees per pixel
BAND = (40.0, -45.0)  # pitch range matched against the template (rider, arms, bars, tank; no zenith or nadir)
ROW_POOL = 4  # band rows averaged in fours: less noise, and a lean shifts rows a little
SEARCH_DEG = 60.0  # the template match is searched within this of the gyro's prediction
SMOOTH_S = 1.5  # half-width of the median that smooths the gyro correction
REFINE_DEG = 30.0  # the last pass looks this far from the smoothed estimate
ROUNDS = 5
GRAVITY_S = 2.0  # accelerometer low-pass window for the gravity axis
START_S = 5.0  # forward is the axis end nearest stitched yaw 0 over these first seconds
BASE_UNCERTAINTY = 5.0  # degrees: a steady stretch of road
TURN_LAG_S = 0.4  # in a turn the estimate can trail the bike by about this long: uncertainty += turn rate x lag
MAX_UNCERTAINTY = 25.0
MIN_CONFIDENCE = 0.35  # median template correlation below this: the estimate is not trusted (`ok` false)
RIDER_SIDE_DEG = 45.0  # the arms: from the grips (about 45-55 degrees off forward) back, up to the shoulders
RIDER_SIDE_PITCH = 40.0
RIDER_BACK_DEG = 100.0  # the torso and helmet
RIDER_BACK_PITCH = 75.0
RIDER_KNEE_DEG = 35.0  # the knees and thighs either side of the tank, below the horizon
RIDER_KNEE_PITCH = -35.0
GRID = (9, 16)  # rays per frame for rider_share (columns, rows), for a 9:16 frame; others scale


@dataclass(frozen=True)
class Heading:
    source: str
    times: list[float]  # source seconds
    forward: list[float]  # stitched yaw of the bike's forward direction at each time
    confidence: list[float]  # template correlation, 0..1
    uncertainty: list[float]  # degrees either side of `forward` the bike may really point (more in fast turns)
    ok: bool
    method: str
    notes: list[str]

    def forward_at(self, t: float | np.ndarray) -> np.ndarray:
        """Forward yaw at source times (interpolated the short way round, wrapped to -180..180)."""
        unwrapped = np.degrees(np.unwrap(np.radians(self.forward)))
        return np.vectorize(wrap_yaw)(np.interp(t, self.times, unwrapped))

    def uncertainty_at(self, t: float | np.ndarray) -> np.ndarray:
        return np.interp(t, self.times, self.uncertainty)

    def as_dict(self) -> dict:
        return {"version": VERSION, "source": self.source, "ok": self.ok, "method": self.method, "notes": self.notes,
                "fps": SAMPLE_FPS, "times": self.times, "forward": self.forward, "confidence": self.confidence,
                "uncertainty": self.uncertainty}

    def summary(self, t0: float, t1: float, step: float = 1.0) -> dict:
        """Forward yaw over a clip, for an agent: a few samples, rounded."""
        n = max(2, int(math.ceil((t1 - t0) / step)) + 1)
        ts = np.linspace(t0, t1, n)
        return {"t": [round(float(t), 2) for t in ts], "forward_yaw": [round(float(y), 1) for y in self.forward_at(ts)]}


def in_rider_zone(rel_yaw: np.ndarray, pitch: np.ndarray) -> np.ndarray:
    """Directions (bike coordinates: yaw relative to forward) that look at the rider of a tank-mounted camera."""
    a = np.abs(rel_yaw)
    return (((a >= RIDER_SIDE_DEG) & (pitch <= RIDER_SIDE_PITCH)) | ((a >= RIDER_BACK_DEG) & (pitch <= RIDER_BACK_PITCH))
            | ((a >= RIDER_KNEE_DEG) & (pitch <= RIDER_KNEE_PITCH)))


def _rays(width: int, height: int) -> list[tuple[float, float]]:
    cols = GRID[0] if width <= height else round(GRID[0] * width / height)
    rows = GRID[1] if width <= height else GRID[0]
    return [((i + 0.5) * width / cols, (j + 0.5) * height / rows) for j in range(rows) for i in range(cols)]


def rider_share(yaw: float, pitch: float, h_fov: float, width: int, height: int, forward: float,
                uncertainty: float = 0.0) -> float:
    """Share of a flat view's frame that looks into the rider zone; with `uncertainty`, the worst of forward and
    forward +- uncertainty."""
    view = View(wrap_yaw(yaw), pitch, h_fov, width, height)
    angles = np.array([flat_to_angles(view, u, v) for u, v in _rays(width, height)])
    shares = []
    for f in {forward, forward - uncertainty, forward + uncertainty}:
        rel = (angles[:, 0] - f + 180) % 360 - 180
        shares.append(float(in_rider_zone(rel, angles[:, 1]).mean()))
    return max(shares)


# --- gyro --------------------------------------------------------------------------------------------------------

def yaw_from_imu(t: np.ndarray, gyro: np.ndarray, accel: np.ndarray) -> np.ndarray:
    """Heading change (degrees, cumulative) from body angular rate (rad/s, N x 3) about the gravity axis."""
    rate = len(t) / max(float(t[-1] - t[0]), 1e-9)
    k = max(1, min(len(t), int(rate * GRAVITY_S)))
    kernel = np.ones(k) / k
    g = np.stack([np.convolve(accel[:, i], kernel, mode="same") for i in range(3)], 1)
    g /= np.maximum(np.linalg.norm(g, axis=1, keepdims=True), 1e-9)
    w = (gyro * g).sum(1)
    dt = np.diff(t, prepend=t[0])
    return np.degrees(np.cumsum(w * dt))


def gyro_heading(tel_dir: Path) -> tuple[np.ndarray, np.ndarray] | None:
    """(video seconds, heading change in degrees) from telemetry/<id>/, or None when it can't be placed in time."""
    summary_file, gyro_path = tel_dir / "summary.json", tel_dir / "gyro.parquet"
    if not summary_file.is_file() or not gyro_path.is_file():
        return None
    summary = read_json(summary_file)
    camera = summary.get("camera_type", "")
    data = pq.read_table(gyro_path).to_pydict()
    if len(data["timestamp"]) < 100:
        return None
    ts = np.array(data["timestamp"])
    unit, verified = declared_unit(gyro_path, "gyro", camera)
    clock = stream_clock(ts, unit, "gyro", verified)
    if clock.unit is None:
        return None
    origin, _ = origin_seconds(summary.get("first_timestamp"), summary.get("first_timestamp_unit") or "us",
                               ts * UNITS[clock.unit])
    if origin is None:
        return None
    t = to_seconds(ts, clock.unit, origin)
    gyro = np.stack([np.array(data[c], dtype=float) for c in ("gx", "gy", "gz")], 1)
    if np.percentile(np.linalg.norm(gyro, axis=1), 99) > 20:  # deg/s, not rad/s
        gyro = np.radians(gyro)
    accel = np.stack([np.array(data[c], dtype=float) for c in ("ax", "ay", "az")], 1)
    return t, yaw_from_imu(t, gyro, accel)


# --- the ego template --------------------------------------------------------------------------------------------

def _row(pitch: float, height: int) -> int:
    return int(round((90 - pitch) / 180 * height))


def _band(frames: np.ndarray) -> np.ndarray:
    """n x rows x W x 3 band around the horizon, rows pooled, each row zero-mean (lighting changes cancel)."""
    n, h, w, _ = frames.shape
    b = frames[:, _row(BAND[0], h):_row(BAND[1], h)].astype(np.float32)
    rows = b.shape[1] // ROW_POOL * ROW_POOL
    b = b[:, :rows].reshape(n, rows // ROW_POOL, ROW_POOL, w, 3).mean(2)
    return b - b.mean(2, keepdims=True)


def _roll(x: np.ndarray, deg: float, axis: int) -> np.ndarray:
    return np.roll(x, -int(round(deg * x.shape[axis] / 360)), axis=axis)


def _wrap(a: np.ndarray) -> np.ndarray:
    return (np.asarray(a) + 180) % 360 - 180


def _median_smooth(values: np.ndarray, good: np.ndarray, half: int, fallback: np.ndarray) -> np.ndarray:
    out = np.empty_like(values)
    for i in range(len(values)):
        sl = slice(max(0, i - half), i + half + 1)
        v = values[sl][good[sl]]
        out[i] = np.median(v) if len(v) else fallback[i]
    return out


def track(frames: np.ndarray, prediction: np.ndarray, fps: float = SAMPLE_FPS
          ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Correct a predicted template shift per frame. Returns (shift degrees, confidence, template image)."""
    n, _, w, _ = frames.shape
    band = _band(frames)
    spectra = np.fft.rfft(band, axis=2)
    norms = np.linalg.norm(band.reshape(n, -1), axis=1)
    shifts = _wrap(np.arange(w) * 360 / w)
    half = max(1, int(round(SMOOTH_S * fps)))
    offset = np.zeros(n)
    conf = np.zeros(n)
    for _ in range(ROUNDS):
        est = prediction + offset
        aligned = np.stack([_roll(band[i], est[i], 1) for i in range(n)])
        template = np.median(aligned, 0)
        # what rides along rigidly (tank, bars, legs) varies least once aligned; the world and a rider who turns
        # round vary a lot: weight the template by that, so a twisting torso can't pull the match
        spread = np.median(np.abs(aligned - template), 0)
        template = template / (spread + np.median(spread))
        spec_t = np.fft.rfft(template, axis=1)
        corr = np.fft.irfft((spectra * spec_t.conj()[None]).sum((1, 3)), n=w, axis=1)
        corr /= (norms * np.linalg.norm(template) + 1e-9)[:, None]
        near = np.abs(_wrap(shifts[None, :] - est[:, None])) <= SEARCH_DEG
        best = np.argmax(np.where(near, corr, -np.inf), axis=1)
        conf = corr[np.arange(n), best]
        residual = _wrap(shifts[best] - prediction)
        good = conf >= np.percentile(conf, 20)
        offset = _median_smooth(residual, good, half, offset)
    # last pass: each frame's own best match near the smoothed estimate (fast turns move faster than the
    # smoothing), with a 3-sample median against single-frame glitches
    est = prediction + offset
    near = np.abs(_wrap(shifts[None, :] - est[:, None])) <= REFINE_DEG
    best = np.argmax(np.where(near, corr, -np.inf), axis=1)
    conf = corr[np.arange(n), best]
    fine = _wrap(shifts[best] - est)
    est = est + _median_smooth(fine, np.ones(n, bool), 1, fine)
    image = np.median(np.stack([_roll(frames[i], est[i], 1) for i in range(n)]), 0)
    return est, conf, image


def symmetry_axis(image: np.ndarray) -> float:
    """The yaw (mod 180) of the meridian the template's lower half is most mirror-symmetric about."""
    h, w = image.shape[:2]
    low = image[_row(-15, h):_row(-85, h)].astype(np.float32).mean(2)
    low = low - low.mean(1, keepdims=True)
    spec = np.fft.rfft(low, axis=1)
    conv = np.fft.irfft((spec * spec).sum(0), n=w)  # peaks at twice the axis column
    k = int(np.argmax(conv))
    return float(wrap_yaw(k / 2 * 360 / w - 180 + 360 / w / 2))


def uncertainty(forward: np.ndarray, conf: np.ndarray, fps: float = SAMPLE_FPS) -> np.ndarray:
    """Degrees either side of each estimate: BASE_UNCERTAINTY, more while the heading turns fast or the match is
    weak."""
    unwrapped = np.degrees(np.unwrap(np.radians(forward)))
    rate = np.abs(np.gradient(unwrapped)) * fps if len(forward) > 1 else np.zeros(len(forward))
    rate = np.maximum.reduce([rate, np.roll(rate, 1), np.roll(rate, -1)])  # a turn's neighbours are unsure too
    u = BASE_UNCERTAINTY + rate * TURN_LAG_S + np.where(conf < MIN_CONFIDENCE, 10.0, 0.0)
    return np.minimum(u, MAX_UNCERTAINTY)


def estimate(frames: np.ndarray, times: np.ndarray, gyro: tuple[np.ndarray, np.ndarray] | None,
             fps: float = SAMPLE_FPS) -> tuple[np.ndarray, np.ndarray, str, list[str]]:
    """Forward yaw per sampled frame. Returns (forward, confidence, method, notes)."""
    notes: list[str] = []
    if gyro is not None:
        base = np.interp(times, *gyro)
        tries = [(track(frames, s * (base - base[0]), fps), s) for s in (-1.0, 1.0)]
        (est, conf, image), sign = max(tries, key=lambda x: float(np.median(x[0][1])))
        method = "gyro+template"
        if sign > 0:
            notes.append("gyro yaw sign is inverted for this camera")
    else:
        est, conf, image = track(frames, np.zeros(len(times)), fps)
        method = "template"
        notes.append("no usable gyro: the template alone tracks the heading (less reliable)")
    axis = symmetry_axis(image)
    start = times < times[0] + START_S
    ends = [axis, wrap_yaw(axis + 180)]
    forward_at_start = [np.degrees(np.angle(np.exp(1j * np.radians(e + est[start])).mean())) for e in ends]
    end = ends[int(np.argmin([abs(wrap_yaw(f)) for f in forward_at_start]))]
    return _wrap(end + est), conf, method, notes


# --- sampling and caching ----------------------------------------------------------------------------------------

def sample_cmd(src: Path, layout: str, fps: float = SAMPLE_FPS, hwaccel: bool = True) -> list[str]:
    geo = (f"v360=input=eac:output=e:w={WIDTH}:h={HEIGHT}" if layout == "eac"
           else f"scale={WIDTH}:{HEIGHT}:flags=area")
    return ffmpeg(*(["-hwaccel", "auto"] if hwaccel else []), "-i", str(src), "-map", "0:v:0", "-an",
                  "-vf", f"fps={fps:g},{geo},format=rgb24", "-f", "rawvideo", "-")


def sample_frames(src: Path, layout: str, fps: float = SAMPLE_FPS) -> np.ndarray:
    size = WIDTH * HEIGHT * 3
    chunks = list(iter_raw_frames(sample_cmd(src, layout, fps), size))
    if not chunks:  # the hardware decoder may refuse a stream: once more in software
        chunks = list(iter_raw_frames(sample_cmd(src, layout, fps, hwaccel=False), size))
    return np.frombuffer(b"".join(chunks), np.uint8).reshape(-1, HEIGHT, WIDTH, 3)


def heading_path(project: Project, source_id: str) -> Path:
    return source_dir(project.root, "heading", source_id) / "heading.json"


def _key(project: Project, source_id: str) -> dict:
    src = project.source(source_id)
    files = [project.host_path(n) for n in src.files]
    stats = [[p.name, p.stat().st_size, p.stat().st_mtime_ns] for p in files if p.exists()]  # JSON-shaped
    tel = source_dir(project.root, "telemetry", source_id) / "summary.json"
    return {"v": VERSION, "files": stats, "telemetry": tel.stat().st_mtime_ns if tel.exists() else None,
            "fps": SAMPLE_FPS, "size": [WIDTH, HEIGHT]}


def load_heading(project: Project, source_id: str) -> Heading | None:
    """The cached heading of a source when it is current, else None."""
    path = heading_path(project, source_id)
    if not path.is_file():
        return None
    data = read_json(path)
    if data.get("key") != _key(project, source_id):
        return None
    return Heading(source_id, data["times"], data["forward"], data["confidence"], data["uncertainty"], data["ok"],
                   data["method"], data["notes"])


def vehicle_mounted(project: Project, source_id: str) -> bool:
    """The source's heading was measured and the ego template held: the camera rides on a vehicle."""
    h = load_heading(project, source_id)
    return h is not None and h.ok


def measure(project: Project, source_id: str, force: bool = False) -> Heading | None:
    """Measure (or load) a source's bike-forward heading. None: the source has no stitched space to sample."""
    if not force and (cached := load_heading(project, source_id)) is not None:
        return cached
    sp = load_probe(project).sources.get(source_id)
    if sp is None or sp.kind != "video" or sp.layout not in ("eac", "equirect"):
        return None
    src = project.source(source_id)
    frames = sample_frames(project.host_path(src.files[0]), sp.layout)
    if len(frames) < 4:
        return None
    times = np.arange(len(frames)) / SAMPLE_FPS
    gyro = gyro_heading(source_dir(project.root, "telemetry", source_id))
    forward, conf, method, notes = estimate(frames, times, gyro)
    median = float(np.median(conf))
    ok = median >= MIN_CONFIDENCE
    if not ok:
        notes.append(f"template match is weak (median {median:.2f} < {MIN_CONFIDENCE}): not a vehicle mount?")
    unsure = uncertainty(forward, conf)
    heading = Heading(source_id, [round(float(t), 3) for t in times], [round(float(y), 2) for y in forward],
                      [round(float(c), 3) for c in conf], [round(float(u), 1) for u in unsure], ok, method, notes)
    write_json(heading_path(project, source_id), {**heading.as_dict(), "key": _key(project, source_id)})
    return heading
