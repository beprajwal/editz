"""editz candidates: rank 2-8 s windows across every source -> candidates/gen-<n>/{candidates.json,keyframes/}.

Per source: per-second signals (signals.py), content type and weights (scoring.py), smoothing and
peak-picking. Then the top [candidates] top_n windows across all sources get a golden-hour flag, the
yaw with the most motion, and 4-6 flat keyframes for Scout:
  k1-k4  "direction": at the peak, yaw 0/90/180/-90, 100 deg wide (4 x 100 > 360: the whole horizon,
         with overlap), so Scout can pick the best yaw without guessing where the action is;
  k5(-k6) "moment": early and late in the window (one, late, for windows under 4 s) at the most-active
         yaw, so Scout sees how the moment develops where it happens.
All yaw/pitch here are proxy-space scouting hints (see the coordinate contract in track.py).

Freshness: candidates.json records a fingerprint of everything it depends on (source ids and files,
proxy fingerprints, telemetry, [candidates] config, schema version). It is reused only when that matches
and every keyframe it references exists. Per-source signals are cached separately in
analysis/<id>/signals.json under their own fingerprint, so adding one clip doesn't re-decode the others.
candidates.json and its keyframes are written into a new generation folder; candidates/current.json is
repointed (the only commit point, generations.py) after everything rendered, so a failed or interrupted
run leaves the previous result live. Always read through load_candidates()/candidates_path().
"""
import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, ValidationError

from editz import generations
from editz.config import CandidatesConfig, Config
from editz.ff import BytesRunner, ffmpeg, gray_frame, run_bytes, run_ffmpeg
from editz.footage import from_filename
from editz.fsutil import read_json, write_json
from editz.proc import run_capture
from editz.project import Project, Source, source_dir
from editz.proxy import ProxyError, load_meta, proxy_path
from editz.scoring import (
    Window, classify, combine, effective_weights, pick_windows, robust_scale, smooth, window_means,
)
from editz.sdkrun import CaptureRunner
from editz import signals as signals_mod
from editz.signals import FrameSeries, Telemetry, frame_series, frame_stats, load_telemetry, n_seconds
from editz.sun import sun_elevation
from editz.views import View, wrap_yaw

CANDIDATES_VERSION = 3
SIGNALS_VERSION = 2
DIRECTION_YAWS = (0.0, 90.0, 180.0, -90.0)
SECTORS = 8  # active-yaw resolution: 45 degrees


class CandidatesError(Exception):
    pass


class Keyframe(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str  # relative to the project folder
    t: float
    yaw: float
    pitch: float
    fov: float  # horizontal, degrees
    kind: Literal["direction", "moment"]


class Candidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    rank: int
    source: str
    in_s: float
    out_s: float
    peak_s: float
    score: float
    content_type: Literal["travel", "action"]
    signals: dict[str, float]  # window means of the 0..1 signals used
    golden_hour: bool
    golden_basis: Literal["sun", "clock", "frames"]
    sun_elevation: float | None = None
    active_yaw: float
    keyframes: list[Keyframe]


class SourceAnalysis(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    content_type: Literal["travel", "action"]
    reason: str
    duration_s: float
    weights: dict[str, float]
    windows: int
    notes: list[str] = []  # telemetry unit/alignment warnings


class CandidatesFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[2] = 2
    fingerprint: str = ""  # candidates_fingerprint() of the inputs this was computed from
    sources: list[SourceAnalysis] = []
    candidates: list[Candidate] = []


def candidates_dir(project: Project) -> Path:
    return project.root / "candidates"


def candidates_path(project: Project) -> Path:
    """The live candidates.json (raises CandidatesError if nothing was committed yet)."""
    gen = generations.current(candidates_dir(project))
    if gen is None or not (gen / "candidates.json").is_file():
        raise CandidatesError(f"no candidates yet; run `editz candidates {project.name}`")
    return gen / "candidates.json"


def load_candidates(project: Project) -> CandidatesFile:
    path = candidates_path(project)
    try:
        return CandidatesFile.model_validate(read_json(path))
    except (ValueError, ValidationError) as e:
        raise CandidatesError(f"{path} is unreadable or from an older editz ({e}); re-run `editz candidates`") from e


def _digest(payload) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _stat(path: Path) -> list | None:
    return [path.name, path.stat().st_size, path.stat().st_mtime_ns] if path.exists() else None


def telemetry_fingerprint(project: Project, source_id: str) -> str | None:
    tel = source_dir(project.root, "telemetry", source_id)
    if not (tel / "summary.json").exists():
        return None
    return _digest([_stat(tel / name) for name in sorted(os.listdir(tel)) if not name.startswith(".")])


def _proxy_fingerprint(project: Project, source_id: str) -> str | None:
    try:
        meta = load_meta(project, source_id)
    except (ProxyError, ValueError):
        return None
    return _digest([meta.fingerprint, _stat(proxy_path(project, source_id))])


def _videos(project: Project) -> list[Source]:
    return [s for s in project.manifest.sources if s.kind == "video"]


def candidates_fingerprint(project: Project, cfg: Config) -> str:
    """Everything candidates.json depends on. Missing proxies/telemetry count as None (and so as a change)."""
    return _digest({
        "v": CANDIDATES_VERSION, "signals_v": SIGNALS_VERSION, "stats_v": signals_mod.STATS_VERSION,
        "config": cfg.candidates.model_dump(mode="json"),
        "sources": [{"id": s.id, "files": s.files, "lrv": s.lrv, "proxy": _proxy_fingerprint(project, s.id),
                     "telemetry": telemetry_fingerprint(project, s.id)} for s in _videos(project)],
    })


def current_candidates(project: Project, cfg: Config) -> CandidatesFile | None:
    """The existing candidates.json if it is up to date and every keyframe it references exists, else None."""
    try:
        result = load_candidates(project)
    except CandidatesError:
        return None
    if result.fingerprint != candidates_fingerprint(project, cfg):
        return None
    for c in result.candidates:
        for k in c.keyframes:
            path = project.root / k.path
            if not path.is_file() or path.stat().st_size == 0:
                return None
    return result


MIDDAY = (10.5, 14.5)  # local hours: the sun is well up (20+ degrees below ~55 degrees latitude); never golden


def golden_hour(tel: Telemetry, fs: FrameSeries, w: Window, cfg: CandidatesConfig,
                local_hour: float | None = None) -> tuple[bool, str, float | None]:
    """Sun elevation at the GPS fix when GPS gives UTC time; else not golden when the camera's local clock says
    midday (warm subjects in hard noon light are not golden hour, #46); else warm light at moderate exposure.

    UTC GPS timestamps can't be placed on the video timeline (see timebase.py), so the sun is taken at the
    clip's middle fix; it moves ~0.25 degrees a minute, so this is fine for clips up to tens of minutes.
    """
    if tel.fix is not None and tel.utc_mid is not None:
        elev = sun_elevation(tel.fix[0], tel.fix[1], datetime.fromtimestamp(tel.utc_mid, UTC))
        return cfg.golden_sun_min <= elev <= cfg.golden_sun_max, "sun", round(elev, 2)
    if local_hour is not None and MIDDAY[0] <= local_hour <= MIDDAY[1]:
        return False, "clock", None
    means = window_means({"warmth": fs.warmth, "luma": fs.luma}, w)
    golden = means["warmth"] >= cfg.golden_warmth and 0.15 <= means["luma"] <= 0.65
    return golden, "frames", None


def active_yaw(proxy: Path, t0: float, t1: float, frames: BytesRunner = run_bytes) -> float:
    """Centre of the 45-degree sector with the most change between t0 and t1 (most detail if static)."""
    a = gray_frame(proxy, t0, 256, 128, frames)[32:96]
    b = gray_frame(proxy, t1, 256, 128, frames)[32:96]
    per_sector = lambda m: m.reshape(m.shape[0], SECTORS, -1).sum(axis=(0, 2))  # noqa: E731
    motion = per_sector(np.abs(a - b))
    if motion.max() < a.size / SECTORS:  # less than 1 grey level per pixel: nothing moves
        motion = a.reshape(a.shape[0], SECTORS, -1).std(axis=(0, 2))
    k = int(np.argmax(motion))
    return wrap_yaw((k + 0.5) * 360 / SECTORS - 180)


def moment_times(w: Window) -> list[float]:
    length = w.out_s - w.in_s
    if length >= 4:
        return [round(w.in_s + 0.15 * length, 3), round(w.out_s - 0.15 * length, 3)]
    return [round(w.out_s - 0.15 * length, 3)]


def render_keyframes(
    project: Project, gen: Path, proxy: Path, cand_id: str, w: Window, yaw: float, cfg: CandidatesConfig,
    run: CaptureRunner = run_capture,
) -> list[Keyframe]:
    """Render into <gen>/keyframes/<cand_id>/; paths are recorded relative to the project folder."""
    out_dir = source_dir(gen, "keyframes", cand_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    size = (cfg.keyframe_width, cfg.keyframe_height)
    # gen is project.root/candidates/gen-<n> (source_dir resolves symlinks, so don't derive paths from out_dir)
    rel = lambda name: str((gen / "keyframes" / cand_id / name).relative_to(project.root))  # noqa: E731
    views = [View(y, 0.0, cfg.keyframe_fov, *size) for y in DIRECTION_YAWS]
    graph = f"[0:v]split={len(views)}" + "".join(f"[s{i}]" for i in range(len(views))) + ";"
    graph += ";".join(f"[s{i}]{v.v360()}[o{i}]" for i, v in enumerate(views))
    outputs: list[str] = []
    keyframes: list[Keyframe] = []
    for i, v in enumerate(views):
        name = f"k{i + 1}.jpg"
        outputs += ["-map", f"[o{i}]", "-frames:v", "1", "-q:v", "3", str(out_dir / name)]
        keyframes.append(Keyframe(path=rel(name), t=w.peak_s, yaw=v.yaw, pitch=0.0, fov=v.fov, kind="direction"))
    run_ffmpeg(ffmpeg("-ss", f"{w.peak_s:.3f}", "-i", str(proxy), "-filter_complex", graph, *outputs), run)
    for t in moment_times(w):
        name = f"k{len(keyframes) + 1}.jpg"
        view = View(yaw, 0.0, cfg.keyframe_fov, *size)
        run_ffmpeg(ffmpeg("-ss", f"{t:.3f}", "-i", str(proxy), "-frames:v", "1", "-q:v", "3", "-vf", view.v360(),
                          str(out_dir / name)), run)
        keyframes.append(Keyframe(path=rel(name), t=t, yaw=yaw, pitch=0.0, fov=view.fov, kind="moment"))
    return keyframes


def _finite(x: np.ndarray, label: str, notes: list[str] | None) -> np.ndarray:
    """Non-finite values count as 0, with a per-source note."""
    x = np.asarray(x, dtype=np.float64)
    bad = ~np.isfinite(x)
    if bad.any():
        if notes is not None:
            notes.append(f"{label}: {int(bad.sum())} non-finite second(s) treated as 0")
        x = np.where(bad, 0.0, x)
    return x


def _signals_for(tel: Telemetry, fs: FrameSeries, gyro_scale: float, cfg: CandidatesConfig,
                 notes: list[str] | None = None) -> dict[str, np.ndarray]:
    out = {"scene": np.clip(_finite(fs.scene, "scene", notes), 0, 1), "look": np.clip(_finite(fs.look, "look", notes), 0, 1)}
    if tel.gyro_rms is not None:
        out["gyro"] = np.minimum(1.0, _finite(tel.gyro_rms, "gyro", notes) / gyro_scale)
    if tel.speed is not None:
        out["speed"] = np.minimum(1.0, _finite(tel.speed, "speed", notes) / cfg.speed_full_mps)
    return out


def _arr(x) -> list | None:
    return None if x is None else np.asarray(x, dtype=np.float64).tolist()


def source_signals(
    project: Project, source: Source, duration_s: float, cfg: CandidatesConfig, run: CaptureRunner = run_capture
) -> tuple[Telemetry, FrameSeries]:
    """Per-source signals, cached in analysis/<id>/signals.json under their own fingerprint."""
    out = source_dir(project.root, "analysis", source.id)
    key = _digest({"v": SIGNALS_VERSION, "proxy": _proxy_fingerprint(project, source.id),
                   "telemetry": telemetry_fingerprint(project, source.id), "duration_s": duration_s,
                   "analysis_fps": cfg.analysis_fps, "scene_full": cfg.scene_full})
    cache = out / "signals.json"
    if cache.exists():
        data = read_json(cache)
        if data.get("key") == key:
            tel = data["telemetry"]
            opt = lambda v: None if v is None else np.array(v)  # noqa: E731
            return (Telemetry(gyro_rms=opt(tel["gyro_rms"]), gyro_var=tel["gyro_var"], speed=opt(tel["speed"]),
                              median_speed=tel["median_speed"], fix=tuple(tel["fix"]) if tel["fix"] else None,
                              utc_mid=tel["utc_mid"], notes=tel["notes"]),
                    FrameSeries(**{k: np.array(v) for k, v in data["frames"].items()}, notes=data.get("frame_notes", [])))
    tel = load_telemetry(source_dir(project.root, "telemetry", source.id), duration_s)
    stats = frame_stats(proxy_path(project, source.id), cfg.analysis_fps, out / "frames.json", run)
    fs = frame_series(stats, n_seconds(duration_s), cfg.scene_full)
    write_json(cache, {
        "key": key,
        "telemetry": {"gyro_rms": _arr(tel.gyro_rms), "gyro_var": tel.gyro_var, "speed": _arr(tel.speed),
                      "median_speed": tel.median_speed, "fix": list(tel.fix) if tel.fix else None,
                      "utc_mid": tel.utc_mid, "notes": tel.notes},
        "frames": {k: _arr(getattr(fs, k)) for k in ("scene", "look", "warmth", "luma")},
        "frame_notes": fs.notes,
    })
    return tel, fs


def publish_candidates(project: Project, result: CandidatesFile) -> Path:
    """Commit a CandidatesFile whose keyframes already exist (e.g. hand-edited, or in tests) as a new generation."""
    _validate(project, result)
    base = candidates_dir(project)
    gen = generations.new(base)
    try:
        write_json(gen / "candidates.json", result.model_dump(mode="json"))
        generations.commit(base, gen)
    except BaseException:
        generations.discard(gen)
        raise
    return gen / "candidates.json"


def _validate(project: Project, result: CandidatesFile) -> None:
    for c in result.candidates:
        for k in c.keyframes:
            path = project.root / k.path
            if not path.is_file() or path.stat().st_size == 0:
                raise CandidatesError(f"keyframe {k.path} was not rendered")


def run_candidates(
    project: Project, cfg: Config, run: CaptureRunner = run_capture, frames: BytesRunner = run_bytes
) -> CandidatesFile:
    c = cfg.candidates
    videos = _videos(project)
    if not videos:
        raise CandidatesError("no video sources in the project")
    fingerprint = candidates_fingerprint(project, cfg)
    loaded = []
    for source in videos:
        try:
            meta = load_meta(project, source.id)
        except ProxyError as e:
            raise CandidatesError(str(e)) from e
        tel, fs = source_signals(project, source, meta.duration_s, c, run)
        loaded.append((source, meta, tel, fs))
    gyro_scale = max(c.gyro_floor, robust_scale([tel.gyro_rms for _, _, tel, _ in loaded]))
    durations = {source.id: meta.duration_s for source, meta, _, _ in loaded}

    analyses: list[SourceAnalysis] = []
    pool: list[tuple[str, Window, str, dict[str, float], Telemetry, FrameSeries]] = []
    for source, meta, tel, fs in loaded:
        tel.notes = [*tel.notes, *fs.notes]
        signals = _signals_for(tel, fs, gyro_scale, c, tel.notes)
        kind, reason = classify(tel, c)
        weights = effective_weights(getattr(c, kind), set(signals))
        raw = combine(signals, weights)
        smoothed = smooth(raw, c.smooth_s)
        windows = pick_windows(smoothed, meta.duration_s, c.min_len_s, c.max_len_s, c.window_frac)
        write_json(source_dir(project.root, "analysis", source.id) / "scores.json", {
            "weights": weights, "content_type": kind,
            **{k: np.round(v, 4).tolist() for k, v in signals.items()},
            "score": np.round(raw, 4).tolist(), "smoothed": np.round(smoothed, 4).tolist(),
        })
        analyses.append(SourceAnalysis(id=source.id, content_type=kind, reason=reason, duration_s=meta.duration_s,
                                       weights={k: round(v, 4) for k, v in weights.items()}, windows=len(windows),
                                       notes=tel.notes))
        pool += [(source.id, w, kind, window_means(signals, w), tel, fs) for w in windows]

    pool.sort(key=lambda p: (-p[1].score, p[0], p[1].in_s))
    clock = {source.id: from_filename(source.files[0]) for source, _, _, _ in loaded}  # local capture time
    base = candidates_dir(project)
    gen = generations.new(base)
    try:
        candidates: list[Candidate] = []
        for rank, (sid, w, kind, means, tel, fs) in enumerate(pool[: c.top_n], start=1):
            cand_id = f"{sid}-{round(w.peak_s * 1000):07d}"  # one peak per second bin: unique per source
            proxy = proxy_path(project, sid)
            yaw = active_yaw(proxy, max(0.0, w.peak_s - 0.25), min(durations[sid] - 0.05, w.peak_s + 0.25), frames)
            start = clock.get(sid)
            hour = None if start is None else start.hour + start.minute / 60 + (start.second + w.peak_s) / 3600
            golden, basis, elev = golden_hour(tel, fs, w, c, hour)
            candidates.append(Candidate(
                id=cand_id, rank=rank, source=sid, in_s=w.in_s, out_s=w.out_s, peak_s=w.peak_s, score=w.score,
                content_type=kind, signals=means, golden_hour=golden, golden_basis=basis, sun_elevation=elev,
                active_yaw=yaw, keyframes=render_keyframes(project, gen, proxy, cand_id, w, yaw, c, run),
            ))
        result = CandidatesFile(fingerprint=fingerprint, sources=analyses, candidates=candidates)
        _validate(project, result)
        write_json(gen / "candidates.json", result.model_dump(mode="json"))
        generations.commit(base, gen)
    except BaseException:
        generations.discard(gen)
        raise
    return result
