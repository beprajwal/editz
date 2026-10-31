"""editz reframe: each clip's stitched equirect frames -> a flat clip per output format, steered frame by frame.

One ffmpeg run per clip: the stitched frames (numbered symlinks to the JPGs, read by the image2 demuxer at
exactly the source frame rate; or the imported clip.mp4, trimmed by frame number) -> sendcmd -> v360 (flat,
reset_rot=1) -> limited-range yuv420p -> H.264. The camera path becomes one pose per source frame
(editz.camera), the first in v360's options and the rest as sendcmd commands timed half a frame early, so
frame k of the output always shows pose k. Output frame count == input frame count (checked).

Outputs are published as a generation per format (Plan 5): reels/<n>/reframe/ for 9:16 (where it always was)
and reels/<n>/reframe-<slug>/ for another format (reframe-16x9/), each current.json -> gen-<k>/{<clip>.mp4,
<clip>.cmd, meta.json}. A format's frame size is its [output.sizes] entry; it follows the camera path through
editz.camera.lens (its `overrides` keyframes when it has some), and frames whose horizontal field hit the cap are
counted in meta.json. A clip whose fingerprint (stitched entry stamp, frames, the format's camera path, size,
[reframe] settings) is unchanged is hard-linked from the live generation instead of being rendered again, so
adding or changing one format never touches another's clips.
"""
import hashlib
import json
import os
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from editz import generations
from editz.aspects import DEFAULT_ASPECT, slug
from editz.camera import (apply_planet, capped_frames, has_planet, path_for, planet_filter, poses_for,
                          sendcmd_script, v360_filter)
from editz.config import Config, ReframeConfig
from editz.edit import CameraPath, EditError, load_plan
from editz.fsutil import read_json, write_json
from editz.mediainfo import MediaError, count_frames
from editz.project import Project
from editz.rate import fps_str
from editz.raster import BytesRunner, RasterError, chain, ffmpeg_argv, filter_path, render_to, run_bytes
from editz.reel import ClipInput, load_reel, plan_path, reel_dir, resolve_reel
from editz.effects import apply_push
from editz.transitions import Sweep, apply_sweep, resolve, sweeps

REFRAME_VERSION = 2  # Plan 5: per-format generations, size in the fingerprint
TIMEOUT = 6 * 3600


class ReframeError(Exception):
    pass


@dataclass(frozen=True)
class ReframedClip:
    id: str
    file: Path
    frames: int
    fps: float
    fingerprint: str
    commands: int  # sendcmd lines (0 = a fixed view)
    reused: bool
    aspect: str = DEFAULT_ASPECT
    capped: int = 0  # frames whose horizontal field of view hit camera.MAX_H_FOV


def frame_times(inp: ClipInput) -> list[float]:
    """Source seconds of each frame of the clip."""
    return [(inp.f0 + k) / float(inp.rate) for k in range(inp.frames)]


def fingerprint(inp: ClipInput, path: CameraPath, cfg: ReframeConfig, size: tuple[int, int],
                sweep: Sweep | None = None, push: float = 0.0) -> str:
    """`path` is the format's own (camera.path_for): other formats' overrides are not part of its identity."""
    dumped = path.model_dump(mode="json", exclude={"overrides"})
    for k in dumped["keyframes"]:  # flat keyframes keep the fingerprints they had before projections (#89)
        if k.get("projection") == "flat":
            del k["projection"]
    payload = {"v": REFRAME_VERSION, "key": inp.key, "stamp": inp.stamp, "frames": [inp.f0, inp.f1], "rate": fps_str(inp.rate),
               "path": dumped, "cfg": cfg.model_dump(mode="json"), "size": list(size)}
    if getattr(inp.clip, "planet", None) is not None:  # a little-planet intro (#89)
        payload["planet"] = inp.clip.planet.model_dump(mode="json")
    if sweep is not None:  # a whip transition (#37) at its head or tail
        payload["sweep"] = sweep.as_dict()
    if push:  # a push-in effect (#38)
        payload["push_in"] = push
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]


def reframe_cmd(inp: ClipInput, first_pose, cfg: ReframeConfig, size: tuple[int, int], out: Path,
                script: Path | None, links: Path | None, planet: bool = False) -> list[str]:
    if inp.kind == "video":
        source = ["-i", str(inp.video)]
        pre = [f"trim=start_frame={inp.video_offset}:end_frame={inp.video_offset + inp.frames}",
               f"setpts=N/({fps_str(inp.rate)}*TB)"]
    else:
        ext = inp.files[0].suffix.lower()
        source = ["-framerate", fps_str(inp.rate), "-i", str(links / f"%06d{ext}")]
        pre = []
    view = planet_filter if planet else v360_filter
    vf = chain(*pre, f"sendcmd=f={filter_path(script)}" if script else "",
               view(first_pose, *size, cfg.interp), "scale=out_range=tv", "format=yuv420p")
    return ffmpeg_argv(*source, "-vf", vf, "-frames:v", str(inp.frames), "-an", "-c:v", "libx264",
                       "-preset", cfg.preset, "-crf", str(cfg.crf), "-pix_fmt", "yuv420p", "-color_range", "tv",
                       "-f", "mp4", str(out))


def push_of(clip) -> float:
    return clip.effects.push_in if clip.effects is not None else 0.0


def clip_sweeps(project: Project, plan, camera, inputs: list[ClipInput], aspect: str, cfg: Config) -> dict[str, Sweep]:
    """The whip transitions' camera sweeps (editz.transitions), per clip id; {} without whips."""
    if not any(c.transition is not None and (c.transition.type == "whip" or c.transition.base == "whip")
               for c in plan.clips):
        return {}
    from fractions import Fraction

    from editz.beats import BeatsError, beats_for
    from editz.config import music_root
    from editz.music import MusicError, cache_dir, resolve_plan_track
    from editz.timeline import reel_timeline

    fps = Fraction(plan.fps) if plan.fps != "source" else inputs[0].rate
    timings = reel_timeline([(i.clip, i.rate, i.f0, i.f1) for i in inputs], fps, cfg.compose.base_blend,
                            cfg.compose.slow_blend)
    try:
        bpm = beats_for(resolve_plan_track(music_root(cfg), plan.music.track), cache_dir(music_root(cfg)),
                        backend=cfg.music.beat_backend).bpm
    except (MusicError, BeatsError, OSError):
        bpm = None
    trs = resolve(plan, [t.out_frames for t in timings], bpm, fps)
    first_last = {}
    for inp in inputs:
        poses = poses_for(path_for(camera.clips[inp.clip.id], aspect), frame_times(inp), float(inp.rate),
                          cfg.reframe.angle_step)
        first_last[inp.clip.id] = (poses[0], poses[-1])
    return sweeps(plan, first_last, {i.clip.id: float(i.rate) for i in inputs}, trs, fps)


def clip_poses(inp: ClipInput, path: CameraPath, cfg: ReframeConfig, push: float = 0.0,
               sweep: Sweep | None = None) -> list:
    """One pose per source frame: the camera path, the push-in, a planet intro (#89), then a whip's sweep."""
    times = frame_times(inp)
    poses = apply_push(poses_for(path, times, float(inp.rate), cfg.angle_step), push)
    intro = getattr(inp.clip, "planet", None)
    if intro is not None:
        poses = apply_planet(poses, times, intro.hold_s, intro.unroll_s)
    return apply_sweep(poses, sweep)


def render_clip(inp: ClipInput, path: CameraPath, cfg: ReframeConfig, size: tuple[int, int], out: Path,
                run: BytesRunner = run_bytes, count: Callable[[Path], int] | None = None,
                sweep: Sweep | None = None, push: float = 0.0) -> tuple[int, int]:
    """Render one clip at `size` to `out` (atomically); returns (sendcmd lines, frames capped by the lens)."""
    poses = clip_poses(inp, path, cfg, push, sweep)
    planet = has_planet(poses)
    script_text = sendcmd_script(poses, float(inp.rate), *size)
    with tempfile.TemporaryDirectory(prefix="editz-reframe-") as tmp:
        script = None
        if script_text:
            script = Path(tmp) / "camera.cmd"
            script.write_text(script_text)
        links = None
        if inp.kind == "frames" and len({f.suffix.lower() for f in inp.files}) > 1:
            raise ReframeError(f"clip {inp.clip.id}: the stitched frames mix image types "
                               f"({', '.join(sorted({f.suffix.lower() for f in inp.files}))}); re-stitch the range")
        if inp.kind == "frames":
            links = Path(tmp) / "frames"
            links.mkdir()
            ext = inp.files[0].suffix.lower()
            for k, f in enumerate(inp.files):  # numbered links: image2 reads them at exactly the source rate
                os.symlink(f.resolve(), links / f"{k:06d}{ext}")
        try:
            render_to(out, lambda t: reframe_cmd(inp, poses[0], cfg, size, t, script, links, planet), run,
                      timeout=TIMEOUT)
        except RasterError as e:
            raise ReframeError(f"reframe of clip {inp.clip.id} failed: {e}") from e
    out.with_suffix(".cmd").write_text(script_text)
    try:
        n = (count or (lambda p: count_frames(p, run)))(out)
    except MediaError as e:
        raise ReframeError(str(e)) from e
    if n != inp.frames:
        raise ReframeError(f"reframe of clip {inp.clip.id}: {n} frames out for {inp.frames} in")
    return len(script_text.splitlines()), capped_frames(poses, *size)


def reframe_base(project: Project, reel: int, aspect: str = DEFAULT_ASPECT) -> Path:
    """reels/<n>/reframe (9:16, as before Plan 5) or reels/<n>/reframe-<slug>."""
    name = "reframe" if aspect == DEFAULT_ASPECT else f"reframe-{slug(aspect)}"
    return reel_dir(project, reel) / name


def plan_aspect(project: Project, reel: int) -> str:
    """The format a reel's plan is composed for (9:16 when the plan can't be read)."""
    try:
        return load_plan(plan_path(project, reel)).aspect
    except EditError:
        return DEFAULT_ASPECT


def aspect_flag(aspect: str) -> str:
    return "" if aspect == DEFAULT_ASPECT else f" --aspects {aspect}"


def load_reframed(project: Project, reel: int, aspect: str | None = None) -> tuple[Path, dict]:
    """(live generation folder, its meta.json) of one format (default: the plan's own)."""
    aspect = aspect or plan_aspect(project, reel)
    gen = generations.current(reframe_base(project, reel, aspect))
    if gen is None or not (gen / "meta.json").is_file():
        raise ReframeError(f"reel {reel} has no reframed clips in {aspect}; run `editz reframe {project.name} "
                           f"--reel {reel}{aspect_flag(aspect)}`")
    return gen, read_json(gen / "meta.json")


def check_formats(plan, reel: int, aspects: list[str]) -> None:
    missing = [a for a in aspects if a not in plan.outputs()]
    if missing:
        raise ReframeError(f"reel {reel} is made in {', '.join(plan.outputs())}, not {', '.join(missing)}; add the "
                           "format to plan.json's \"formats\" (or `editz run --aspects`)")


def _link(src: Path, dst: Path) -> None:
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def run_reframe_all(project: Project, reel: int, cfg: Config, aspects: list[str] | None = None, force: bool = False,
                    run: BytesRunner = run_bytes, count: Callable[[Path], int] | None = None
                    ) -> dict[str, list[ReframedClip]]:
    """Every format of the plan (or just `aspects`), each in its own generation."""
    plan, _ = load_reel(project, reel)
    aspects = aspects or plan.outputs()
    check_formats(plan, reel, aspects)
    return {a: run_reframe(project, reel, cfg, force, run, count, aspect=a) for a in aspects}


def run_reframe(project: Project, reel: int, cfg: Config, force: bool = False, run: BytesRunner = run_bytes,
                count: Callable[[Path], int] | None = None, aspect: str | None = None) -> list[ReframedClip]:
    """One format (default: the plan's own)."""
    plan, camera = load_reel(project, reel)
    from editz.assetlib.expand import expand_project
    try:
        plan = expand_project(project, reel, cfg, plan=plan).plan
    except (ValueError, OSError) as e:
        raise ReframeError(f"asset expansion: {e}") from e
    aspect = aspect or plan.aspect
    check_formats(plan, reel, [aspect])
    inputs = resolve_reel(project, plan, camera)
    base = reframe_base(project, reel, aspect)
    live = generations.current(base)
    old = read_json(live / "meta.json")["clips"] if live and (live / "meta.json").is_file() else {}
    size = cfg.output.size(aspect)
    paths = {i.clip.id: path_for(camera.clips[i.clip.id], aspect) for i in inputs}
    swept = clip_sweeps(project, plan, camera, inputs, aspect, cfg)
    prints = {i.clip.id: fingerprint(i, paths[i.clip.id], cfg.reframe, size, swept.get(i.clip.id), push_of(i.clip))
              for i in inputs}

    def reusable(cid: str) -> bool:
        o = old.get(cid)
        return not force and o is not None and o["fingerprint"] == prints[cid] and (live / o["file"]).is_file()

    if old and set(old) == set(prints) and all(reusable(c) for c in prints):
        return [ReframedClip(c, live / old[c]["file"], old[c]["frames"], old[c]["fps"], prints[c],
                             old[c]["commands"], True, aspect, old[c].get("capped_frames", 0)) for c in prints]
    gen = generations.new(base)
    try:
        done, meta = [], {}
        for inp in inputs:
            cid = inp.clip.id
            out = gen / f"{cid}.mp4"
            if reusable(cid):
                _link(live / old[cid]["file"], out)
                _link(live / f"{cid}.cmd", out.with_suffix(".cmd"))
                commands, capped, reused = old[cid]["commands"], old[cid].get("capped_frames", 0), True
            else:
                (commands, capped), reused = render_clip(inp, paths[cid], cfg.reframe, size, out, run, count,
                                                         swept.get(cid), push_of(inp.clip)), False
            meta[cid] = {"file": out.name, "frames": inp.frames, "fps": inp.fps, "fingerprint": prints[cid],
                         "key": inp.key, "frame_range": [inp.f0, inp.f1], "commands": commands,
                         "capped_frames": capped}
            done.append(ReframedClip(cid, out, inp.frames, inp.fps, prints[cid], commands, reused, aspect, capped))
        write_json(gen / "meta.json", {"version": REFRAME_VERSION, "reel": reel, "aspect": aspect, "width": size[0],
                                       "height": size[1], "clips": meta})
        generations.commit(base, gen)
    except BaseException:
        generations.discard(gen)
        raise
    return done
