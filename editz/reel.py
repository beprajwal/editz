"""A reel's folder and inputs: reels/<n>/plan.json + camera.json, and each clip resolved to stitched pixels.

A clip names its source and its range (in/out seconds or [start, end) frames) and, optionally, the
stitched/<key>/ entry holding the frames. Without a key the one entry of that source covering the range is
used; when several do (e.g. stitched with different params) the plan must say which. SDK entries (kind
"frames") are read through result.json's frame_map, so a clip may sit in any one of an entry's ranges but not
across a gap; imported Studio clips (kind "video") hold one contiguous range.
"""
import hashlib
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from editz.edit import CameraFile, CameraPath, ClipPlan, EditError, ReelPlan, load_camera, load_plan
from editz.fsutil import read_json
from editz.probe import ProbeFile, load_probe
from editz.rate import exact_fps
from editz.project import Project, ProjectError, source_dir
from editz.stitch import StitchError, cached_result, require_probe
from editz.timeline import TimelineError, clip_frames


class ReelError(Exception):
    pass


def reel_dir(project: Project, reel: int) -> Path:
    if reel < 1:
        raise ReelError(f"reel numbers start at 1 (got {reel})")
    return project.root / "reels" / str(reel)


def plan_path(project: Project, reel: int) -> Path:
    return reel_dir(project, reel) / "plan.json"


def camera_path(project: Project, reel: int) -> Path:
    return reel_dir(project, reel) / "camera.json"


def load_reel(project: Project, reel: int) -> tuple[ReelPlan, CameraFile]:
    """plan.json and camera.json of a reel, checked against each other."""
    pp, cp = plan_path(project, reel), camera_path(project, reel)
    if not pp.is_file():
        raise ReelError(f"no plan for reel {reel}: {pp} (Plan 3's Director writes it; see `editz schema plan`)")
    if not cp.is_file():
        raise ReelError(f"no camera file for reel {reel}: {cp} (see `editz schema camera`)")
    try:
        plan, camera = load_plan(pp), load_camera(cp)
    except EditError as e:
        raise ReelError(str(e)) from e
    if plan.reel != reel or camera.reel != reel:
        raise ReelError(f"{pp} says reel {plan.reel} and {cp} says reel {camera.reel}, but this is reel {reel}")
    for clip in plan.clips:
        path = camera.clips.get(clip.id)
        if path is None:
            raise ReelError(f"no camera path for clip {clip.id} in {cp}")
        if path.source != clip.source:
            raise ReelError(f"camera path for clip {clip.id} is for source {path.source}, the clip is {clip.source}")
    return plan, camera


@dataclass(frozen=True)
class ClipInput:
    """The stitched pixels of one clip: frames [f0, f1) of its source, from stitched/<key>/."""

    clip: ClipPlan
    key: str
    kind: str  # "frames" (SDK image sequence) or "video" (imported clip.mp4)
    fps: float  # source frame rate
    f0: int
    f1: int
    files: tuple[Path, ...]  # kind "frames": one image per source frame f0..f1-1
    video: Path | None  # kind "video": the clip file
    video_offset: int  # kind "video": index of frame f0 inside the clip file
    stabilization: dict  # how the pixels were stabilised (compared with the camera path's)
    stamp: str  # content stamp of the entry's result.json (changes on every re-stitch / re-import)
    rate_hint: str | None = None  # ffprobe's r_frame_rate of the source, when it was host-probed

    @property
    def frames(self) -> int:
        return self.f1 - self.f0

    @property
    def rate(self) -> Fraction:
        """The exact source frame rate (the probe's float, snapped to 25, 30000/1001, ...)."""
        if self.rate_hint:  # ffprobe's own rational, if it agrees with the float the frame counts came from
            try:
                hint = exact_fps(self.rate_hint)
                if abs(float(hint) - self.fps) <= 1e-3 * self.fps:
                    return hint
            except (ValueError, ZeroDivisionError):
                pass
        return exact_fps(self.fps)


def _covers(result: dict, f0: int, f1: int) -> bool:
    if (result.get("kind") or ("video" if result.get("imported") else "frames")) == "video":
        a, b = result["frame_range"]
        return a <= f0 and f1 <= b
    have = {m["frame"] for m in result.get("frame_map") or []}
    return all(f in have for f in range(f0, f1))


def _find_entry(project: Project, sid: str, f0: int, f1: int) -> str:
    keys = []
    if project.stitched_dir.is_dir():
        for d in sorted(project.stitched_dir.iterdir()):
            if d.name.startswith(".") or d.name == "imported" or not d.is_dir():
                continue
            try:
                result = cached_result(project, d.name)
            except ProjectError:
                continue
            if result and result.get("source") == sid and _covers(result, f0, f1):
                keys.append(d.name)
    if not keys:
        raise ReelError(f"no stitched entry of {sid} covers frames {f0}-{f1}; run `editz stitch-frames` "
                        "(or `editz import-stitched --job`)")
    if len(keys) > 1:
        raise ReelError(f"several stitched entries of {sid} cover frames {f0}-{f1} ({', '.join(keys)}); "
                        "set the clip's `stitched` key")
    return keys[0]


def _ranges(frames: list[int]) -> str:
    out, start = [], frames[0]
    for a, b in zip(frames, frames[1:] + [None]):
        if b != a + 1:
            out.append(f"{start}-{a}" if a != start else f"{a}")
            start = b
    return ", ".join(out)


def resolve_clip(project: Project, clip: ClipPlan, probe: ProbeFile) -> ClipInput:
    try:
        sp = require_probe(probe, project.source(clip.source))
        f0, f1 = clip_frames(clip, sp.fps, sp.frame_count)
    except (StitchError, ProjectError, TimelineError) as e:
        raise ReelError(f"clip {clip.id}: {e}") from e
    key = clip.stitched or _find_entry(project, clip.source, f0, f1)
    result = cached_result(project, key)
    if result is None:
        raise ReelError(f"clip {clip.id}: stitched/{key} is missing or incomplete; re-run `editz stitch-frames`")
    if result.get("source") != clip.source:
        raise ReelError(f"clip {clip.id}: stitched/{key} is of {result.get('source')}, not {clip.source}")
    entry = source_dir(project.root, "stitched", key)
    stamp = hashlib.sha256((entry / "result.json").read_bytes()).hexdigest()[:16]
    params = read_json(entry / "job.json")["job"].get("params", {}) if (entry / "job.json").is_file() else {}
    common = {"clip": clip, "key": key, "fps": sp.fps, "f0": f0, "f1": f1, "stamp": stamp,
              "rate_hint": getattr(sp, "fps_exact", None)}
    if (result.get("kind") or ("video" if result.get("imported") else "frames")) == "video":
        a, b = result["frame_range"]
        if not (a <= f0 and f1 <= b):
            raise ReelError(f"clip {clip.id}: stitched/{key} covers frames {a}-{b}, not {f0}-{f1}")
        return ClipInput(**common, kind="video", files=(), video=entry / result["file"], video_offset=f0 - a,
                         stabilization={"by": "import-stitched", "flowstate": params.get("flowstate")})
    by_frame = {m["frame"]: m["file"] for m in result.get("frame_map") or []}
    missing = [f for f in range(f0, f1) if f not in by_frame]
    if missing:
        raise ReelError(f"clip {clip.id}: stitched/{key} lacks source frames {_ranges(missing)} "
                        "(a clip must sit inside one of the entry's ranges)")
    files = tuple(entry / "frames" / by_frame[f] for f in range(f0, f1))
    return ClipInput(**common, kind="frames", files=files, video=None, video_offset=0,
                     stabilization=_stab(result, params, {"by": "mediasdk", "stitch_type": params.get("stitch_type"),
                                    "flowstate": params.get("flowstate"),
                                    "direction_lock": params.get("direction_lock")}))


def resolve_reel(project: Project, plan: ReelPlan, camera: CameraFile) -> list[ClipInput]:
    probe = load_probe(project)
    inputs = [resolve_clip(project, c, probe) for c in plan.clips]
    for inp in inputs:
        check_stabilization(inp.clip.id, camera.clips[inp.clip.id], inp)
    return inputs


def check_stabilization(clip_id: str, path: CameraPath, inp: ClipInput) -> None:
    """Angles measured with one stabilisation don't fit pixels made with another (Plan 2b's contract)."""
    if not path.stabilization:
        return
    for name in ("flowstate", "direction_lock"):
        want, have = path.stabilization.get(name), inp.stabilization.get(name)
        if want is not None and have is not None and want != have:
            raise ReelError(f"camera path for clip {clip_id} was measured with {name}={want} but stitched/{inp.key} "
                            f"has {name}={have}: the angles don't carry over; track the stitched range again")


def _stab(result: dict, params: dict, sdk: dict) -> dict:
    """Pixels from MediaSDK carry its FlowState/direction-lock params; pre-stitched ffmpeg frames have none."""
    if result.get("stabilization", {}).get("method") == "none":
        return {"by": result.get("stitcher", "ffmpeg-v360"), "flowstate": False, "direction_lock": False,
                **result["stabilization"]}
    return sdk
