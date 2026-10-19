"""Stitch jobs: in/out seconds -> frame ranges -> ins-stitch-frames -> stitched/<key>/ cache."""
import hashlib
import json
import math
import re
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from editz.config import SdkConfig
from editz.fsutil import read_json, write_json
from editz.probe import ProbeFile, SourceProbe, load_probe
from editz.proc import run_streaming
from editz.project import Project, Source, source_dir
from editz.runtime import build_run_cmd
from editz.sdkrun import MODELS_DIR, explain_exit, json_lines, layout_for

CACHE_VERSION = 1
# Mirrors VERSION in container/shims/Makefile (a test keeps them equal). Part of the cache key so a shim
# upgrade never serves frames produced by an older one.
SHIM_VERSION = "0.1.0"

StitchType = Literal["template", "optflow", "dynamicstitch", "aistitch"]
Accessory = Literal[
    "auto", "normal", "invisible_dive_case_air", "invisible_dive_case_water",
    "lens_guard_a", "lens_guard_s", "nd16", "nd32", "nd64",
]
Pm100 = Annotated[int, Field(ge=-100, le=100)]


class ColorParams(BaseModel):
    """MediaSDK base colour, baked in at stitch time (Colorist pass 1)."""

    model_config = ConfigDict(extra="forbid")

    exposure: Pm100 = 0
    highlights: Pm100 = 0
    shadows: Pm100 = 0
    contrast: Pm100 = 0
    brightness: Pm100 = 0
    blackpoint: Pm100 = 0
    saturation: Pm100 = 0
    vibrance: Pm100 = 0
    warmth: Pm100 = 0
    tint: Pm100 = 0
    definition: Annotated[int, Field(ge=0, le=100)] = 0


class CpuFlags(BaseModel):
    """No NVIDIA GPU here: these never change the image, so they are not part of the cache key."""

    model_config = ConfigDict(extra="forbid")

    disable_cuda: bool = True
    soft_encode: bool = True
    soft_decode: bool = True
    accel: Literal["auto", "cpu"] = "cpu"


class StitchParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stitch_type: StitchType = "dynamicstitch"
    image_type: Literal["jpg", "png"] = "jpg"
    output_width: int = Field(3840, gt=0)
    output_height: int = Field(1920, gt=0)
    flowstate: bool = True
    direction_lock: bool = False
    denoise: bool = True
    deflicker: bool = False
    defringe: bool = False
    colorplus: bool = False
    colorplus_strength: float = Field(1.0, ge=0.0, le=1.0)
    cooling_shell: bool = False
    stitch_fusion: bool = False
    accessory: Accessory = "normal"
    color: ColorParams = ColorParams()
    cpu: CpuFlags = CpuFlags()

    @model_validator(mode="after")
    def _check(self) -> "StitchParams":
        if self.output_width != 2 * self.output_height:
            raise ValueError("output must be equirectangular 2:1 (output_width == 2 * output_height)")
        if self.direction_lock and not self.flowstate:
            raise ValueError("direction_lock needs flowstate")
        return self


class StitchJob(BaseModel):
    """One clip range to stitch. Plan 3 builds these from plan.json clips."""

    model_config = ConfigDict(extra="forbid")

    source: str
    in_s: float | None = Field(None, ge=0)
    out_s: float | None = Field(None, gt=0)
    # Alternative to in_s/out_s: explicit [start, end) frame ranges (ascending, disjoint), e.g. [[50, 54], [300, 302]]
    frame_ranges: list[tuple[int, int]] | None = None
    params: StitchParams = StitchParams()

    @model_validator(mode="after")
    def _check(self) -> "StitchJob":
        if self.frame_ranges is not None:
            if self.in_s is not None or self.out_s is not None:
                raise ValueError("give either in_s/out_s or frame_ranges, not both")
            prev_end = 0
            if not self.frame_ranges:
                raise ValueError("frame_ranges is empty")
            for start, end in self.frame_ranges:
                if start < prev_end or end <= start:
                    raise ValueError("frame_ranges must be ascending, disjoint, non-empty [start, end) pairs")
                prev_end = end
            return self
        if self.in_s is None or self.out_s is None:
            raise ValueError("give in_s and out_s, or frame_ranges")
        if self.out_s <= self.in_s:
            raise ValueError("out_s must be greater than in_s")
        return self


JobsAdapter = TypeAdapter(StitchJob | list[StitchJob])


def parse_jobs(text: str) -> list[StitchJob]:
    jobs = JobsAdapter.validate_json(text)
    return jobs if isinstance(jobs, list) else [jobs]


class ShimJob(BaseModel):
    """The JSON ins-stitch-frames reads (container/shims/ins_stitch_frames.cc parse_job)."""

    model_config = ConfigDict(extra="forbid")

    inputs: list[str]
    output_dir: str
    frame_ranges: list[tuple[int, int]]
    image_type: Literal["jpg", "png"]
    output_size: tuple[int, int]
    stitch_type: StitchType
    flowstate: bool
    direction_lock: bool
    denoise: bool
    deflicker: bool
    defringe: bool
    colorplus: bool
    colorplus_strength: float
    cooling_shell: bool
    stitch_fusion: bool
    accessory: Accessory
    color: ColorParams
    cpu: CpuFlags
    model_root_dir: str = MODELS_DIR


class StitchError(Exception):
    pass


def frame_range(in_s: float, out_s: float, fps: float, frame_count: int) -> tuple[int, int]:
    """[start, end) frame indices for in/out seconds, clamped to the clip."""
    start = max(0, math.floor(in_s * fps + 0.5))  # round half up, not banker's rounding
    end = min(frame_count, math.floor(out_s * fps + 0.5))
    if end <= start:
        raise StitchError(f"{in_s}-{out_s}s selects no frames (clip has {frame_count} at {fps} fps)")
    return start, end


Frames = tuple[int, int] | list[tuple[int, int]]  # one [start, end) range, or several


def ranges_of(frames: Frames) -> list[tuple[int, int]]:
    return [frames] if isinstance(frames, tuple) else list(frames)  # type: ignore[list-item]


def frame_indices(frames: Frames) -> list[int]:
    return [f for start, end in ranges_of(frames) for f in range(start, end)]


def stitcher_for(layout: str) -> str:
    return "mediasdk" if layout == "raw" else "ffmpeg-v360"


def cache_key(inputs: list[tuple[str, int]], frames: Frames, params: StitchParams, layout: str = "raw") -> str:
    """hash(source, in, out, stitch + base colour params). Source = file names + sizes, so the key
    survives moving the footage; in/out = the frame range they map to."""
    payload = {
        "v": CACHE_VERSION,
        "shim": SHIM_VERSION,
        "layout": layout,
        "stitcher": stitcher_for(layout),
        "inputs": [list(i) for i in inputs],
        "frames": [list(r) for r in ranges_of(frames)] if not isinstance(frames, tuple) else list(frames),
        "params": params.model_dump(mode="json", exclude={"cpu"}),
    }
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def build_shim_job(params: StitchParams, guest_inputs: list[str], guest_out: str, frames: Frames) -> ShimJob:
    return ShimJob(
        inputs=guest_inputs,
        output_dir=guest_out,
        frame_ranges=ranges_of(frames),
        image_type=params.image_type,
        output_size=(params.output_width, params.output_height),
        **params.model_dump(include={
            "stitch_type", "flowstate", "direction_lock", "denoise", "deflicker", "defringe", "colorplus",
            "colorplus_strength", "cooling_shell", "stitch_fusion", "accessory", "color", "cpu",
        }),
    )


def job_frames(job: StitchJob, probe: SourceProbe) -> Frames:
    if probe.kind == "photo":
        return 0, 1
    if job.frame_ranges is not None:
        if job.frame_ranges[-1][1] > probe.frame_count:
            raise StitchError(f"frame range {list(job.frame_ranges[-1])} is past the clip's {probe.frame_count} frames")
        # one range keeps the tuple form so it shares a cache entry with the equivalent in_s/out_s job
        return job.frame_ranges[0] if len(job.frame_ranges) == 1 else list(job.frame_ranges)
    return frame_range(job.in_s, job.out_s, probe.fps, probe.frame_count)


def require_probe(probe: ProbeFile, source: Source) -> SourceProbe:
    p = probe.sources.get(source.id)
    if p is None or not p.ok:
        raise StitchError(f"{source.id} has no usable probe; run `editz probe` first")
    if p.inputs != sorted(source.files):
        raise StitchError(f"{source.id}: probe.json is stale (its files changed); re-run `editz probe`")
    return p


def resolve_job(project: Project, probe: ProbeFile, job: StitchJob) -> tuple[Source, Frames, str]:
    """(source, frame range, cache key) for a job."""
    source = project.source(job.source)
    p = require_probe(probe, source)
    frames = job_frames(job, p)
    inputs = [(name, project.host_path(name).stat().st_size) for name in source.files]
    return source, frames, cache_key(inputs, frames, job.params, p.layout)


def cached_result(project: Project, key: str) -> dict | None:
    path = source_dir(project.root, "stitched", key) / "result.json"
    if not path.exists():
        return None
    try:
        result = read_json(path)
    except (OSError, ValueError):
        return None
    if not isinstance(result, dict) or not result.get("ok") or not _artifacts_present(project, key, result):
        return None  # incomplete or corrupt entry: a miss, so the stage redoes it
    return result


def _nonempty(path) -> bool:
    return path.is_file() and path.stat().st_size > 0


def _artifacts_present(project: Project, key: str, result: dict) -> bool:
    entry = source_dir(project.root, "stitched", key)
    kind = result.get("kind") or ("video" if result.get("imported") else "frames")
    if kind == "video":
        return bool(result.get("file")) and _nonempty(entry / result["file"])
    frames_dir = entry / "frames"
    files = result.get("files")
    if files is None:  # entries written before `files` was recorded: count image files instead
        files = [f.name for f in frames_dir.iterdir()] if frames_dir.is_dir() else []
        return len(files) >= result.get("frames", 1) and all(_nonempty(frames_dir / f) for f in files)
    return len(files) == result.get("frames") and all(_nonempty(frames_dir / f) for f in files)


def map_frames(files: list[str], indices: list[int], key: str) -> tuple[list[str], list[dict], str]:
    """Pair output files with source frame indices. If every file stem is an integer, the names must be exactly
    the requested frames (checked); otherwise files are paired in natural order with the ascending frame list."""
    stems = [Path(f).stem for f in files]
    if all(s.isdigit() for s in stems):
        by_frame = {int(s): f for s, f in zip(stems, files)}
        if sorted(by_frame) != sorted(indices) or len(by_frame) != len(files):
            raise StitchError(f"stitch {key}: output file names {sorted(by_frame)[:6]}... are not the requested "
                              f"frames {indices[:6]}...")
        ordered = [by_frame[i] for i in sorted(by_frame)]
        return ordered, [{"file": by_frame[i], "frame": i} for i in sorted(by_frame)], "by-name"
    return files, [{"file": f, "frame": i} for f, i in zip(files, sorted(indices))], "positional"


_EXTS = {"jpg": (".jpg", ".jpeg"), "png": (".png",)}


def _natural(name: str) -> list:
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", name.lower())]


def frame_files(frames_dir, image_type: str) -> list[str]:
    """Image files in the SDK's output folder, in natural numeric order (frame_2 before frame_10)."""
    exts = _EXTS[image_type]
    return sorted((p.name for p in frames_dir.iterdir() if p.suffix.lower() in exts), key=_natural)


Streamer = Callable[[list[str], Callable[[str], None]], int]


def stitch_one(
    project: Project,
    cfg: SdkConfig,
    job: StitchJob,
    probe: ProbeFile,
    force: bool = False,
    stream: Streamer = run_streaming,
    on_progress: Callable[[str, int], None] = lambda key, pct: None,
) -> dict:
    """Stitch one job into stitched/<key>/frames/ unless a good result is cached. Returns result.json."""
    source, frames, key = resolve_job(project, probe, job)
    if not force and (hit := cached_result(project, key)) is not None:
        return {**hit, "cached": True}
    cache_dir = source_dir(project.root, "stitched", key)
    shutil.rmtree(cache_dir, ignore_errors=True)
    frames_dir = cache_dir / "frames"
    frames_dir.mkdir(parents=True)
    sp = probe.sources[source.id]
    if sp.layout != "raw" and sp.kind == "video":
        return _stitch_prestitched(project, job, source, sp, frames, key, cache_dir, stream, on_progress)
    layout = layout_for(project, [source])
    shim_job = build_shim_job(
        job.params,
        [layout.guest(project.host_path(n)) for n in source.files],
        layout.project_guest(project, frames_dir),
        frames,
    )
    write_json(cache_dir / "job.json", {"job": job.model_dump(mode="json"), "frames": list(frames), "key": key})
    write_json(cache_dir / "shim-job.json", shim_job.model_dump(mode="json"))

    final: dict = {}

    def on_line(line: str) -> None:
        for obj in json_lines(line):
            if "progress" in obj:
                on_progress(key, int(obj["progress"]))
            if "ok" in obj:
                final.clear()
                final.update(obj)

    args = ["ins-stitch-frames", "--job", layout.project_guest(project, cache_dir / "shim-job.json")]
    code = stream(build_run_cmd(cfg, args, layout.mounts), on_line)
    if code != 0 or not final.get("ok"):
        detail = f"{final.get('error')}: {final.get('message')}" if final else explain_exit(code)
        raise StitchError(f"stitch {key} ({job.source} {job.in_s}-{job.out_s}s) failed: {detail}")
    files = frame_files(frames_dir, job.params.image_type)
    indices = frame_indices(frames)
    expected = len(indices)
    if len(files) != expected:
        raise StitchError(f"stitch {key}: expected {expected} frames, found {len(files)} in {frames_dir}")
    empty = [f for f in files if (frames_dir / f).stat().st_size == 0]
    if empty:
        raise StitchError(f"stitch {key}: {len(empty)} empty frame file(s), first {empty[0]} in {frames_dir}")
    check_not_flat(frames_dir, files, key)
    files, frame_map, mapping = map_frames(files, indices, key)
    ranges = ranges_of(frames)
    result = {
        "stitcher": "mediasdk",
        "ok": True,
        "kind": "frames",
        "key": key,
        "source": job.source,
        "frame_range": [ranges[0][0], ranges[-1][1]],
        "frame_ranges": [list(r) for r in ranges],
        "frames": expected,
        "files": files,  # in frame order
        "frame_map": frame_map,  # [{"file": ..., "frame": source frame index}, ...]
        "mapping": mapping,  # "by-name": the SDK names files by frame index; "positional": names gave no hint
        "first": files[0],
        "last": files[-1],
        "features": final.get("features", {}),
        "seconds": final.get("seconds"),
    }
    write_json(cache_dir / "result.json", result)
    return result


FLAT_STD = 2.0  # luma std (0-255) of a 64x32 thumbnail below which a frame is "one colour"
FLAT_SAMPLES = 5


def check_not_flat(frames_dir: Path, files: list[str], key: str, run=None) -> None:
    """Fail loudly when the stitcher wrote constant-colour frames (e.g. MediaSDK that couldn't decode its input
    still writes valid 3840x1920 JPEGs). Judged on up to FLAT_SAMPLES frames spread over the range: only when
    ALL of them are flat (a single black frame in a fade is legitimate). Undecodable files are not judged."""
    import numpy as np  # local: keep the stitch import light
    from editz.ff import FFmpegError, ffmpeg, run_bytes

    picks = sorted({files[round(i * (len(files) - 1) / max(1, FLAT_SAMPLES - 1))] for i in range(FLAT_SAMPLES)}) \
        if files else []
    stds = []
    for f in picks:
        try:
            cmd = ffmpeg("-i", str(frames_dir / f), "-frames:v", "1",
                         "-vf", "scale=64:32:flags=area,format=gray", "-f", "rawvideo", "-")
            code, out, _ = (run or run_bytes)(cmd, 120)
            if code != 0 or len(out) < 64 * 32:
                return  # cannot judge (not decodable here): the other checks stand
            stds.append(float(np.frombuffer(out[:2048], dtype=np.uint8).astype(np.float32).std()))
        except (FFmpegError, ValueError):
            return
    if stds and max(stds) < FLAT_STD:
        raise StitchError(
            f"stitch {key}: the output frames are flat single-colour images (luma std {max(stds):.2f}), so the "
            f"stitcher produced no picture; the input is probably not raw dual-fisheye (check the SDK log, or "
            f"set [sources.<id>] layout = \"eac\" / \"equirect\" if the camera/app already stitched it)")


def prestitched_filter(layout: str, params: StitchParams) -> str:
    w, h = params.output_width, params.output_height
    geo = (f"v360=input=eac:output=e:w={w}:h={h}" if layout == "eac"
           else f"scale={w}:{h}:flags=lanczos")
    if params.color != ColorParams():
        from editz.looks import base_colour_filter
        return f"{geo},{base_colour_filter(params.color)}"
    return geo


def _stitch_prestitched(project, job, source, sp, frames, key, cache_dir, stream, on_progress) -> dict:
    """eac / equirect sources (already stitched by the camera/app): ffmpeg writes the requested frames."""
    src = project.host_path(source.files[0])
    frames_dir = cache_dir / "frames"
    vf = prestitched_filter(sp.layout, job.params)
    ext = job.params.image_type
    write_json(cache_dir / "job.json", {"job": job.model_dump(mode="json"), "frames": list(frames), "key": key,
                                         "layout": sp.layout, "vf": vf})
    ranges = ranges_of(frames)
    total = sum(e - s for s, e in ranges)
    done = 0
    for start, end in ranges:
        tmp = cache_dir / "tmp"
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir()
        # input seek is frame-accurate when transcoding; half a frame early lands exactly on `start`
        ss = max(0.0, (start - 0.5) / sp.fps)
        cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y", "-ss", f"{ss:.4f}", "-i", str(src),
               "-map", "0:v:0", "-frames:v", str(end - start), "-vf", vf, "-fps_mode", "passthrough",
               *(["-q:v", "2"] if ext == "jpg" else []), str(tmp / f"%d.{ext}")]
        code = stream(cmd, lambda line: None)
        got = sorted(tmp.glob(f"*.{ext}"), key=lambda p: int(p.stem))
        if code != 0 or len(got) != end - start:
            raise StitchError(f"stitch {key} ({job.source} frames {start}-{end}): ffmpeg {explain_exit(code)} and wrote "
                              f"{len(got)} of {end - start} frames")
        for i, p in enumerate(got):
            p.replace(frames_dir / f"{start + i}.{ext}")
        shutil.rmtree(tmp, ignore_errors=True)
        done += end - start
        on_progress(key, 100 * done // total)
    files = frame_files(frames_dir, ext)
    indices = frame_indices(frames)
    if len(files) != len(indices) or any((frames_dir / f).stat().st_size == 0 for f in files):
        raise StitchError(f"stitch {key}: expected {len(indices)} non-empty frames, found {len(files)}")
    check_not_flat(frames_dir, files, key)
    files, frame_map, mapping = map_frames(files, indices, key)
    notes = []
    p = job.params
    if p.flowstate or p.denoise or p.direction_lock or p.stitch_type != "dynamicstitch":
        notes.append("MediaSDK stitch params (stitch_type, flowstate, denoise, direction_lock, ...) not applied: "
                     "pre-stitched by camera/app")
    if p.color != ColorParams():
        notes.append("base colour is an ffmpeg approximation of MediaSDK's params")
    result = {
        "ok": True, "kind": "frames", "key": key, "source": job.source, "layout": sp.layout,
        "stitcher": "ffmpeg-v360",
        "stabilization": {"method": "none", "note": "pre-stitched by camera/app"},
        "notes": notes,
        "frame_range": [ranges[0][0], ranges[-1][1]], "frame_ranges": [list(r) for r in ranges],
        "frames": len(indices), "files": files, "frame_map": frame_map, "mapping": mapping,
        "first": files[0], "last": files[-1], "features": {}, "seconds": None,
    }
    write_json(cache_dir / "result.json", result)
    return result


def run_stitch_jobs(
    project: Project,
    cfg: SdkConfig,
    jobs: list[StitchJob],
    force: bool = False,
    stream: Streamer = run_streaming,
    on_progress: Callable[[str, int], None] = lambda key, pct: None,
) -> list[dict]:
    probe = load_probe(project)
    return [stitch_one(project, cfg, j, probe, force, stream, on_progress) for j in jobs]
