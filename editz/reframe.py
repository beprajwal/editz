"""editz reframe: each clip's stitched equirect frames -> a 9:16 flat clip, steered frame by frame.

One ffmpeg run per clip: the stitched frames (numbered symlinks to the JPGs, read by the image2 demuxer at
exactly the source frame rate; or the imported clip.mp4, trimmed by frame number) -> sendcmd -> v360 (flat,
reset_rot=1) -> limited-range yuv420p -> H.264. The camera path becomes one pose per source frame
(editz.camera), the first in v360's options and the rest as sendcmd commands timed half a frame early, so
frame k of the output always shows pose k. Output frame count == input frame count (checked).

Outputs are published as a generation: reels/<n>/reframe/current.json -> gen-<k>/{<clip>.mp4, <clip>.cmd,
meta.json}. A clip whose fingerprint (stitched entry stamp, frames, camera path, [reframe] settings) is unchanged
is hard-linked from the live generation instead of being rendered again.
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
from editz.aspects import DEFAULT_ASPECT
from editz.camera import poses_for, sendcmd_script, v360_filter
from editz.config import Config, ReframeConfig
from editz.edit import CameraPath
from editz.fsutil import read_json, write_json
from editz.mediainfo import MediaError, count_frames
from editz.project import Project
from editz.rate import fps_str
from editz.raster import BytesRunner, RasterError, chain, ffmpeg_argv, filter_path, render_to, run_bytes
from editz.reel import ClipInput, load_reel, reel_dir, resolve_reel

REFRAME_VERSION = 1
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


def frame_times(inp: ClipInput) -> list[float]:
    """Source seconds of each frame of the clip."""
    return [(inp.f0 + k) / float(inp.rate) for k in range(inp.frames)]


def fingerprint(inp: ClipInput, path: CameraPath, cfg: ReframeConfig, size: tuple[int, int]) -> str:
    payload = {"v": REFRAME_VERSION, "key": inp.key, "stamp": inp.stamp, "frames": [inp.f0, inp.f1], "rate": fps_str(inp.rate),
               "path": path.model_dump(mode="json"), "cfg": cfg.model_dump(mode="json"), "size": list(size)}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]


def reframe_cmd(inp: ClipInput, first_pose, cfg: ReframeConfig, size: tuple[int, int], out: Path,
                script: Path | None, links: Path | None) -> list[str]:
    if inp.kind == "video":
        source = ["-i", str(inp.video)]
        pre = [f"trim=start_frame={inp.video_offset}:end_frame={inp.video_offset + inp.frames}",
               f"setpts=N/({fps_str(inp.rate)}*TB)"]
    else:
        ext = inp.files[0].suffix.lower()
        source = ["-framerate", fps_str(inp.rate), "-i", str(links / f"%06d{ext}")]
        pre = []
    vf = chain(*pre, f"sendcmd=f={filter_path(script)}" if script else "",
               v360_filter(first_pose, *size, cfg.interp), "scale=out_range=tv", "format=yuv420p")
    return ffmpeg_argv(*source, "-vf", vf, "-frames:v", str(inp.frames), "-an", "-c:v", "libx264",
                       "-preset", cfg.preset, "-crf", str(cfg.crf), "-pix_fmt", "yuv420p", "-color_range", "tv",
                       "-f", "mp4", str(out))


def render_clip(inp: ClipInput, path: CameraPath, cfg: ReframeConfig, size: tuple[int, int], out: Path,
                run: BytesRunner = run_bytes, count: Callable[[Path], int] | None = None) -> int:
    """Render one clip at `size` to `out` (atomically); returns the number of sendcmd lines."""
    poses = poses_for(path, frame_times(inp), float(inp.rate), cfg.angle_step)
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
            render_to(out, lambda t: reframe_cmd(inp, poses[0], cfg, size, t, script, links), run, timeout=TIMEOUT)
        except RasterError as e:
            raise ReframeError(f"reframe of clip {inp.clip.id} failed: {e}") from e
    out.with_suffix(".cmd").write_text(script_text)
    try:
        n = (count or (lambda p: count_frames(p, run)))(out)
    except MediaError as e:
        raise ReframeError(str(e)) from e
    if n != inp.frames:
        raise ReframeError(f"reframe of clip {inp.clip.id}: {n} frames out for {inp.frames} in")
    return len(script_text.splitlines())


def reframe_base(project: Project, reel: int) -> Path:
    return reel_dir(project, reel) / "reframe"


def load_reframed(project: Project, reel: int) -> tuple[Path, dict]:
    """(live generation folder, its meta.json)."""
    gen = generations.current(reframe_base(project, reel))
    if gen is None or not (gen / "meta.json").is_file():
        raise ReframeError(f"reel {reel} has no reframed clips; run `editz reframe {project.name} --reel {reel}`")
    return gen, read_json(gen / "meta.json")


def _link(src: Path, dst: Path) -> None:
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def run_reframe(project: Project, reel: int, cfg: Config, force: bool = False, run: BytesRunner = run_bytes,
                count: Callable[[Path], int] | None = None) -> list[ReframedClip]:
    plan, camera = load_reel(project, reel)
    inputs = resolve_reel(project, plan, camera)
    base = reframe_base(project, reel)
    live = generations.current(base)
    old = read_json(live / "meta.json")["clips"] if live and (live / "meta.json").is_file() else {}
    size = cfg.output.size(DEFAULT_ASPECT)
    prints = {i.clip.id: fingerprint(i, camera.clips[i.clip.id], cfg.reframe, size) for i in inputs}

    def reusable(cid: str) -> bool:
        o = old.get(cid)
        return not force and o is not None and o["fingerprint"] == prints[cid] and (live / o["file"]).is_file()

    if old and set(old) == set(prints) and all(reusable(c) for c in prints):
        return [ReframedClip(c, live / old[c]["file"], old[c]["frames"], old[c]["fps"], prints[c],
                             old[c]["commands"], True) for c in prints]
    gen = generations.new(base)
    try:
        done, meta = [], {}
        for inp in inputs:
            cid = inp.clip.id
            out = gen / f"{cid}.mp4"
            if reusable(cid):
                _link(live / old[cid]["file"], out)
                _link(live / f"{cid}.cmd", out.with_suffix(".cmd"))
                commands, reused = old[cid]["commands"], True
            else:
                commands, reused = render_clip(inp, camera.clips[cid], cfg.reframe, size, out, run, count), False
            meta[cid] = {"file": out.name, "frames": inp.frames, "fps": inp.fps, "fingerprint": prints[cid],
                         "key": inp.key, "frame_range": [inp.f0, inp.f1], "commands": commands}
            done.append(ReframedClip(cid, out, inp.frames, inp.fps, prints[cid], commands, reused))
        write_json(gen / "meta.json", {"version": REFRAME_VERSION, "reel": reel, "width": size[0],
                                       "height": size[1], "clips": meta})
        generations.commit(base, gen)
    except BaseException:
        generations.discard(gen)
        raise
    return done
