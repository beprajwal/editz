"""editz track: YOLO + ByteTrack on flat views -> subject yaw/pitch over time (agent tool).

COORDINATE CONTRACT (decided for Plans 2b/2d/3). Yaw/pitch measured on a proxy (`space: "proxy"`) are
in the unstabilised camera frame: they are SCOUTING HINTS only (Scout, candidate keyframes, rough
Cameraman intent). Final frames are stitched by MediaSDK with FlowState (horizon levelling, smoothed
heading), so angles do not carry over. Authoritative camera paths are computed by the Cameraman on
low-res samples of the FINAL stitched range: `editz track --stitched <key>` reads a `stitched/<key>/`
entry (frames or an imported clip) and writes `space: "stitched"` plus the stabilisation that produced
those frames. Plan 2d's reframe must only consume `space: "stitched"` angles. Times are always source
seconds.

Each sampled frame is rendered as 4 square flat views (yaw 0/90/180/-90, 100 deg wide, so neighbours
overlap by 10 deg) in one ffmpeg pass. Detections are mapped back to yaw/pitch with the exact v360
projection (views.flat_to_angles); the same object seen in two overlapping views is kept once. The
tracker runs in an equirect "canvas" (0.1 deg per pixel), so one track can cross view borders. The
canvas has a seam where x wraps; a subject crossing it would get a new id, so the seam is put at the
least-populated yaw sector of the first frames' detections (`seam_yaw` in the output; 180 by default).
"""
import bisect
import math
import itertools
import shutil
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Literal, Protocol

import numpy as np
from pydantic import BaseModel, ConfigDict

from editz.config import Config, TrackConfig, models_root
from editz.ff import ffmpeg, iter_raw_frames
from editz.fsutil import read_json, write_json
from editz.probe import load_probe
from editz.project import Project, source_dir
from editz.stitch import StitchError, cached_result, frame_files, require_probe
from editz.proxy import load_meta, proxy_path
from editz.views import View, flat_to_angles, wrap_yaw

VIEW_YAWS = (0.0, 90.0, 180.0, -90.0)
CANVAS_W, CANVAS_H = 3600, 1800  # tracker coordinates: 0.1 degree per pixel
MIN_SAMPLES = 3
SEAM_PROBE_FRAMES = 15  # frames whose detections pick the canvas seam
SEAM_SECTORS = 36  # 10 degrees each
MIN_COS = 0.2  # clamp for the pitch correction of a box width on the canvas

Reader = Callable[[list[str], int], Iterator[bytes]]


class TrackError(Exception):
    pass


class Detector(Protocol):
    names: dict[int, str]

    def __call__(self, images: list[np.ndarray]) -> list[np.ndarray]:
        """Per BGR image: an (N, 6) array of cx, cy, w, h (pixels), conf, class id."""


class Tracker(Protocol):
    def update(self, dets: np.ndarray) -> list[tuple[int, int]]:
        """dets: (N, 6) cx, cy, w, h, conf, class in canvas pixels -> (track id, row index in dets)."""


class TrackSample(BaseModel):
    model_config = ConfigDict(extra="forbid")

    t: float
    yaw: float
    pitch: float
    w_deg: float
    h_deg: float
    conf: float


class SubjectTrack(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    label: str
    score: float
    samples: list[TrackSample]


class TrackInput(BaseModel):
    """What `editz track` reads: a proxy or a stitched/<key>/ entry, and in which coordinate space."""

    model_config = ConfigDict(extra="forbid")

    space: Literal["proxy", "stitched"]
    source: str
    ref: str  # "proxy" or the stitched cache key
    args: list[str] = []  # ffmpeg input arguments (a video: the proxy or an imported clip)
    frames: list[tuple[float, str]] = []  # or still frames: (source time, file), from result.json's frame_map
    links_dir: str | None = None  # where frame inputs get their numbered symlinks
    t0: float  # source time of the input's first frame, seconds
    duration_s: float
    stabilization: dict  # how the pixels were made (FlowState etc.), recorded in the output
    fingerprint: str  # proxy fingerprint or stitched key


class TrackFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[2] = 2
    space: Literal["proxy", "stitched"]
    input: str  # "proxy" or the stitched key
    input_fingerprint: str
    stabilization: dict
    source: str
    from_s: float
    to_s: float
    fps: float
    model: str
    views: list[dict]
    notes: list[str] = []  # e.g. a trimmed last sample
    seam_yaw: float = 180.0  # the canvas seam: yaw where the tracker's x wraps (no subject lives there)
    tracks: list[SubjectTrack]
    primary: int | None  # id of the most prominent subject (longest x most confident x biggest)


def views_for(cfg: TrackConfig) -> list[View]:
    return [View(y, 0.0, cfg.view_fov, cfg.view_size, cfg.view_size) for y in VIEW_YAWS]


def proxy_input(project: Project, source_id: str) -> TrackInput:
    project.source(source_id)
    meta = load_meta(project, source_id)
    return TrackInput(
        space="proxy", source=source_id, ref="proxy", args=["-i", str(proxy_path(project, source_id))],
        t0=0.0, duration_s=meta.duration_s, fingerprint=meta.fingerprint,
        stabilization={"by": f"proxy ({meta.via})", "flowstate": False, "note": "camera frame, unstabilised"},
    )


def stitched_input(project: Project, key: str) -> TrackInput:
    """A stitched/<key>/ cache entry (Plan 2a): SDK frames (kind "frames") or an imported clip (kind "video")."""
    entry = source_dir(project.root, "stitched", key)
    result = cached_result(project, key)
    if result is None:
        raise TrackError(f"no usable stitched entry {key}; run `editz stitch-frames` (or import-stitched)")
    sid = result["source"]
    try:
        fps = require_probe(load_probe(project), project.source(sid)).fps
    except StitchError as e:
        raise TrackError(str(e)) from e
    start, end = result["frame_range"]
    job = read_json(entry / "job.json")["job"] if (entry / "job.json").exists() else None
    params = (job or {}).get("params", {})
    common = {"space": "stitched", "source": sid, "ref": key, "fingerprint": key}
    if result.get("kind") == "video":
        return TrackInput(**common, args=["-i", str(entry / result["file"])], t0=start / fps,
                          duration_s=(end - start) / fps,
                          stabilization={"by": "import-stitched (Insta360 Studio export)",
                                         "flowstate": params.get("flowstate")})
    fmap = result.get("frame_map") or [
        {"file": f, "frame": start + i}
        for i, f in enumerate(result.get("files") or frame_files(entry / "frames", params.get("image_type", "jpg")))]
    frames = sorted((m["frame"] / fps, str(entry / "frames" / m["file"])) for m in fmap)
    if not frames:
        raise TrackError(f"stitched entry {key} has no frames (empty frame_map); re-run `editz stitch-frames`")
    return TrackInput(**common, frames=frames, t0=frames[0][0], duration_s=frames[-1][0] - frames[0][0] + 1 / fps,
                      links_dir=str(source_dir(project.root, "tracks", sid) / "inputs" / key),
                      stabilization=_stab(result, params, {"by": "mediasdk", "stitch_type": params.get("stitch_type"),
                                     "flowstate": params.get("flowstate"),
                                     "direction_lock": params.get("direction_lock")}))


def sample_frames(frames: list[tuple[float, str]], from_s: float, to_s: float, fps: float) -> list[tuple[float, str]]:
    """The frame nearest each sample time from_s + k/fps (within half a sample); gaps between ranges are skipped."""
    times = [f[0] for f in frames]
    picked: list[tuple[float, str]] = []
    k = 0
    while (t := from_s + k / fps) < to_s - 1e-9:
        i = bisect.bisect_left(times, t)
        near = min((c for c in (i - 1, i) if 0 <= c < len(frames)), key=lambda c: abs(times[c] - t))
        if abs(times[near] - t) <= 0.5 / fps + 1e-9 and (not picked or picked[-1] != frames[near]):
            picked.append(frames[near])
        k += 1
    return picked


def _graph(n: int, fps: float, views: list[View]) -> str:
    graph = f"[0:v]fps={fps:g},split={n}" + "".join(f"[s{i}]" for i in range(n)) + ";"
    graph += "".join(f"[s{i}]{v.v360()}[o{i}];" for i, v in enumerate(views))
    return graph + "".join(f"[o{i}]" for i in range(n)) + f"hstack=inputs={n},format=bgr24[out]"


def frames_cmd(
    inp: TrackInput, from_s: float, to_s: float, fps: float, views: list[View]
) -> tuple[list[str], list[float], Path | None]:
    """(ffmpeg argv giving the 4 views side by side as raw BGR, the source time of each output frame,
    the per-run folder of numbered symlinks to delete afterwards, if any)."""
    out = ["-filter_complex", _graph(len(views), fps, views), "-map", "[out]", "-f", "rawvideo", "-"]
    if not inp.frames:
        n = max(0, math.floor((to_s - from_s) * fps + 0.5 + 1e-9))  # what fps (round=near) emits; one short at worst
        times = [round(from_s + k / fps, 3) for k in range(n)]
        return ffmpeg("-ss", f"{from_s - inp.t0:.3f}", "-t", f"{to_s - from_s:.3f}", *inp.args, *out), times, None
    picked = sample_frames(inp.frames, from_s, to_s, fps)
    base = Path(inp.links_dir)
    base.mkdir(parents=True, exist_ok=True)
    links = Path(tempfile.mkdtemp(dir=base, prefix="run-"))  # unique per run: concurrent runs can't collide
    ext = Path(picked[0][1]).suffix if picked else ".jpg"
    for i, (_, path) in enumerate(picked):  # numbered symlinks: image2 reads them at exactly `fps`
        (links / f"{i:06d}{ext}").symlink_to(path)
    return ffmpeg("-framerate", f"{fps:g}", "-i", str(links / f"%06d{ext}"), *out), [round(p[0], 3) for p in picked], links


def iter_view_frames(
    inp: TrackInput, from_s: float, to_s: float, fps: float, views: list[View], reader: Reader = iter_raw_frames,
    notes: list[str] | None = None,
) -> Iterator[tuple[float, list[np.ndarray]]]:
    s = views[0].width
    cmd, times, links = frames_cmd(inp, from_s, to_s, fps, views)
    try:
        if not times:
            return
        count = extra = 0
        for chunk in reader(cmd, len(views) * s * s * 3):
            if count >= len(times):
                if not inp.frames and count == len(times):  # one extra at the tail (rounding tie): drop it
                    extra += 1
                    count += 1
                    continue
                raise TrackError(f"ffmpeg produced more frames than the {len(times)} expected for {inp.source}")
            strip = np.frombuffer(chunk, dtype=np.uint8).reshape(s, len(views) * s, 3)
            yield times[count], [strip[:, i * s:(i + 1) * s] for i in range(len(views))]
            count += 1
        if extra:
            if notes is not None:
                notes.append(f"{inp.source}: ffmpeg produced one frame more than expected; the extra tail frame was dropped")
        elif count == len(times) - 1 and not inp.frames:
            # ffmpeg's fps filter may drop the last partial sample at a range end: trim, don't fail
            if notes is not None:
                notes.append(f"{inp.source}: the last sample (t={times[-1]:g} s) was not decoded and is omitted")
        elif count != len(times):
            raise TrackError(f"ffmpeg produced {count} frames but {len(times)} were expected for {inp.source} "
                             f"({from_s:g}-{to_s:g} s); the input may be truncated")
    finally:
        if links is not None:
            shutil.rmtree(links, ignore_errors=True)


def to_angles(view: View, det: np.ndarray) -> tuple[float, float, float, float]:
    """(yaw, pitch) of the box centre and its angular width/height (edge to edge through the centre)."""
    cx, cy, w, h = (float(x) for x in det[:4])
    yaw, pitch = flat_to_angles(view, cx, cy)
    left, right = flat_to_angles(view, cx - w / 2, cy), flat_to_angles(view, cx + w / 2, cy)
    top, bottom = flat_to_angles(view, cx, cy - h / 2), flat_to_angles(view, cx, cy + h / 2)
    w_deg = abs(wrap_yaw(right[0] - left[0])) * math.cos(math.radians(pitch))
    return yaw, pitch, w_deg, abs(top[1] - bottom[1])


def angular_distance(a: dict, b: dict) -> float:
    dyaw = wrap_yaw(a["yaw"] - b["yaw"]) * math.cos(math.radians((a["pitch"] + b["pitch"]) / 2))
    return math.hypot(dyaw, a["pitch"] - b["pitch"])


def touches_border(view: View, det: np.ndarray, margin: float = 1.0) -> bool:
    cx, cy, w, h = (float(x) for x in det[:4])
    return (cx - w / 2 <= margin or cy - h / 2 <= margin
            or cx + w / 2 >= view.width - margin or cy + h / 2 >= view.height - margin)


def merge_views(per_view: list[np.ndarray], views: list[View]) -> list[dict]:
    """All views' detections in yaw/pitch. The same object seen in two overlapping views is kept once:
    preferably where it is not cut by the view border, then the most confident."""
    found = []
    for view, dets in zip(views, per_view):
        for d in dets:
            yaw, pitch, w_deg, h_deg = to_angles(view, d)
            found.append({"yaw": yaw, "pitch": pitch, "w_deg": w_deg, "h_deg": h_deg,
                          "conf": float(d[4]), "cls": int(d[5]), "clipped": touches_border(view, d)})
    kept: list[dict] = []
    for d in sorted(found, key=lambda d: (d["clipped"], -d["conf"])):
        if not any(k["cls"] == d["cls"] and angular_distance(k, d) < 0.5 * max(k["w_deg"], d["w_deg"]) for k in kept):
            kept.append(d)
    return kept


def pick_seam(yaws: list[float]) -> float:
    """The centre of the least-populated 10-degree yaw sector; among equally empty sectors, the one farthest
    from every detection (no detections at all: the old seam at 180)."""
    width = 360.0 / SEAM_SECTORS
    counts = np.zeros(SEAM_SECTORS, dtype=int)
    for y in yaws:
        counts[int(((wrap_yaw(y) + 180.0) % 360.0) // width) % SEAM_SECTORS] += 1
    centres = [-180.0 + (i + 0.5) * width for i in range(SEAM_SECTORS)]

    def clearance(c: float) -> float:
        return min((abs(wrap_yaw(c - y)) for y in yaws), default=abs(c))  # no detections: prefer +-180

    best = min(range(SEAM_SECTORS), key=lambda i: (counts[i], -clearance(centres[i])))
    return centres[best]


def to_canvas(dets: list[dict], seam_yaw: float = 180.0) -> np.ndarray:
    """Tracker coordinates: x wraps at `seam_yaw`; a box's width is its angular width / cos(pitch), as drawn
    on an equirect (clamped near the poles)."""
    rows = [[((d["yaw"] - seam_yaw) % 360.0) / 360 * CANVAS_W, (90 - d["pitch"]) / 180 * CANVAS_H,
             d["w_deg"] / max(math.cos(math.radians(d["pitch"])), MIN_COS) * CANVAS_W / 360,
             d["h_deg"] * CANVAS_H / 180, d["conf"], d["cls"]] for d in dets]
    return np.array(rows, dtype=np.float32).reshape(-1, 6)


def yaw_range(yaws: list[float]) -> tuple[float, float]:
    """(from, to) of the arc covered, circular: 170, -170 means 170 -> 190 across the +-180 seam."""
    rel = [wrap_yaw(y - yaws[0]) for y in yaws]
    return wrap_yaw(yaws[0] + min(rel)), wrap_yaw(yaws[0] + max(rel))


def track_subjects(
    frames: Iterator[tuple[float, list[np.ndarray]]], views: list[View], detector: Detector, tracker: Tracker,
    classes: list[str],
) -> tuple[list[SubjectTrack], float]:
    """(tracks, seam_yaw). The first SEAM_PROBE_FRAMES frames are detected before tracking starts, so the
    canvas seam can be put where no subject is."""
    wanted = list({i for i, name in detector.names.items() if name in classes})

    def detect(images: list[np.ndarray]) -> list[dict]:
        per_view = [d[np.isin(d[:, 5].astype(int), wanted)] if len(d) else d for d in detector(images)]
        return merge_views(per_view, views)

    it = iter(frames)
    head = [(t, detect(images)) for t, images in itertools.islice(it, SEAM_PROBE_FRAMES)]
    seam = pick_seam([d["yaw"] for _, dets in head for d in dets])
    samples: dict[int, list[TrackSample]] = {}
    labels: dict[int, str] = {}

    def follow(t: float, dets: list[dict]) -> None:
        for track_id, idx in tracker.update(to_canvas(dets, seam)):
            d = dets[idx]
            samples.setdefault(track_id, []).append(TrackSample(
                t=t, yaw=round(d["yaw"], 2), pitch=round(d["pitch"], 2), w_deg=round(d["w_deg"], 2),
                h_deg=round(d["h_deg"], 2), conf=round(d["conf"], 3)))
            labels[track_id] = detector.names[d["cls"]]

    for t, dets in head:
        follow(t, dets)
    for t, images in it:
        follow(t, detect(images))
    tracks = []
    for tid, ss in samples.items():
        size = float(np.mean([s.w_deg * s.h_deg for s in ss]))
        score = len(ss) * float(np.mean([s.conf for s in ss])) * math.sqrt(size)
        tracks.append(SubjectTrack(id=tid, label=labels[tid], score=round(score, 3), samples=ss))
    return sorted(tracks, key=lambda tr: -tr.score), seam


def primary_track(tracks: list[SubjectTrack]) -> int | None:
    long_enough = [t for t in tracks if len(t.samples) >= MIN_SAMPLES]
    return max(long_enough, key=lambda t: t.score).id if long_enough else None


def track_path(project: Project, inp: TrackInput, from_s: float, to_s: float) -> Path:
    return source_dir(project.root, "tracks", inp.source) / f"{inp.space}-{inp.ref}_{from_s:.2f}-{to_s:.2f}.json"


def run_track(
    project: Project, inp: TrackInput, cfg: Config, from_s: float | None = None, to_s: float | None = None,
    detector: Detector | None = None, tracker: Tracker | None = None, reader: Reader = iter_raw_frames,
) -> tuple[TrackFile, Path]:
    """Track subjects in [from_s, to_s) source seconds of the input (default: all of it)."""
    end = inp.t0 + inp.duration_s
    a = inp.t0 if from_s is None else from_s
    b = end if to_s is None else min(to_s, end)
    if not inp.t0 <= a < b:
        raise TrackError(f"bad range {a:g}-{b:g}s for {inp.source} {inp.space} ({inp.t0:g}-{end:g}s)")
    tc = cfg.track
    if detector is None or tracker is None:
        from editz.vision import ByteTracker, YoloDetector  # needs the `vision` extra

        detector = detector or YoloDetector(models_root(cfg) / tc.model, tc.conf, tc.view_size)
        tracker = tracker or ByteTracker(tc.fps)
    views = views_for(tc)
    notes: list[str] = []
    tracks, seam = track_subjects(iter_view_frames(inp, a, b, tc.fps, views, reader, notes), views, detector, tracker, tc.classes)
    result = TrackFile(
        space=inp.space, input=inp.ref, input_fingerprint=inp.fingerprint, stabilization=inp.stabilization,
        source=inp.source, from_s=a, to_s=b, fps=tc.fps, model=tc.model,
        views=[{"yaw": v.yaw, "pitch": v.pitch, "fov": v.fov, "size": v.width} for v in views],
        seam_yaw=seam, notes=notes, tracks=tracks, primary=primary_track(tracks),
    )
    path = track_path(project, inp, a, b)
    write_json(path, result.model_dump(mode="json"))
    return result, path


def _stab(result: dict, params: dict, sdk: dict) -> dict:
    """Pixels from MediaSDK carry its FlowState/direction-lock params; pre-stitched ffmpeg frames have none."""
    if result.get("stabilization", {}).get("method") == "none":
        return {"by": result.get("stitcher", "ffmpeg-v360"), "flowstate": False, "direction_lock": False,
                **result["stabilization"]}
    return sdk
