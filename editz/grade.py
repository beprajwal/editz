"""Apply looks: grade-preview (one still, for the Colorist), looks thumbnails, and grade (video or frames).

A look is always applied the same way: the baked .cube through `lut3d`, then grain and vignette
(looks.finish_filter). grade-preview applies an unsaved look by baking it to a temporary .cube first, so a
preview is pixel-for-pixel what `editz grade` will produce.
"""
import json
import math
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from editz.looks import Finish, base_colour_filter, finish_filter
from editz.project import Project, source_dir
from editz.raster import BytesRunner, chain, ffmpeg_argv, filter_path, render_to, run_bytes
from editz.stitch import ColorParams, cached_result

IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp")
VIDEO_EXTS = (".mp4", ".mov", ".mkv", ".m4v")
GRADE_TIMEOUT = 6 * 3600
BASE_NOTE = ("base colour is an ffmpeg approximation of MediaSDK's params; the exact result exists only after "
             "stitch-frames")
# Thumbnail background when [looks] reference_still is unset: four-colour gradient + a grey ramp strip.
REFERENCE_CARD = (
    "gradients=s=640x300:c0=0x1b2a49:c1=0xf2c38b:c2=0xd1495b:c3=0x00798c:n=4:x0=0:y0=0:x1=640:y1=300:speed=0.00001"
    ",format=rgb24[g];color=s=640x60,format=gray,geq=lum='X/W*255',format=rgb24[r];[g][r]vstack"
)


class GradeError(Exception):
    pass


@dataclass(frozen=True)
class AppliedLook:
    name: str
    cube: Path
    finish: Finish
    seed: int


def flat_view_filter(yaw: float, pitch: float, fov: float, width: int, height: int) -> str:
    """A flat (rectilinear) view of an equirect frame; fov is horizontal. Same string as Plan 2b's View.v360()."""
    v_fov = math.degrees(2 * math.atan(math.tan(math.radians(fov) / 2) * height / width))
    return f"v360=e:flat:yaw={yaw:g}:pitch={pitch:g}:h_fov={fov:g}:v_fov={v_fov:.4f}:w={width}:h={height}"


def cover_filter(width: int, height: int) -> str:
    """Scale to cover width x height, then centre-crop (no letterboxing)."""
    return f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,crop={width}:{height}"


def look_filter(look: AppliedLook | None) -> str:
    if look is None:
        return ""
    return chain(f"lut3d=file={filter_path(look.cube)}", finish_filter(look.finish, look.seed))


def stitched_still(
    project: Project, key: str, frame: int | None = None, at: float | None = None
) -> tuple[Path, float | None]:
    """A still from stitched/<key>/: (image file, None) for a frame sequence (default: its first frame),
    or (clip.mp4, seek seconds) for an imported Studio export."""
    result = cached_result(project, key)
    if result is None:
        raise GradeError(f"no complete stitched entry {key!r} in {project.stitched_dir}")
    entry = source_dir(project.root, "stitched", key)
    if result.get("kind") == "video" or result.get("imported"):
        return entry / result["file"], at or 0.0
    if at is not None:
        raise GradeError(f"stitched/{key} is a frame sequence: pick a source frame with --frame, not --at")
    frame_map = result.get("frame_map") or [{"file": f, "frame": None} for f in result["files"]]
    if frame is None:
        return entry / "frames" / frame_map[0]["file"], None
    for item in frame_map:
        if item["frame"] == frame:
            return entry / "frames" / item["file"], None
    have = [m["frame"] for m in frame_map]
    raise GradeError(f"stitched/{key} has no source frame {frame} (have {have[0]}..{have[-1]})")


def preview_cmd(src: Path, out: Path, filters: str, seek: float | None = None) -> list[str]:
    pre = ["-ss", f"{seek:.3f}"] if seek else []
    return ffmpeg_argv(*pre, "-i", str(src), "-frames:v", "1", "-vf", chain(filters, "format=rgb24"),
                       "-update", "1", str(out))


def grade_preview(
    src: Path,
    out: Path,
    base: ColorParams | None = None,
    look: AppliedLook | None = None,
    view: tuple[float, float, float] | None = None,
    size: tuple[int, int] | None = None,
    seek: float | None = None,
    run: BytesRunner = run_bytes,
) -> dict:
    """Render one still: [flat view or cover-scale] -> approximate base colour -> look. Returns a report."""
    if view is not None:
        w, h = size or (1080, 1920)
        geometry = flat_view_filter(*view, w, h)
    else:
        geometry = cover_filter(*size) if size else ""
    base_f = base_colour_filter(base) if base is not None else ""
    filters = chain(geometry, base_f, look_filter(look))
    render_to(out, lambda tmp: preview_cmd(src, tmp, filters, seek), run)
    report = {"out": str(out), "source": str(src), "filter": filters, "look": look.name if look else None,
              "base_approximation": bool(base_f)}
    if base_f:
        report["note"] = BASE_NOTE
    return report


def thumbnail(look: AppliedLook, out: Path, reference: Path | None = None, run: BytesRunner = run_bytes) -> Path:
    """The look on the reference still (or the synthetic card), 320x180."""
    filters = chain(cover_filter(320, 180), look_filter(look), "format=rgb24")
    if reference is None:
        def cmd(tmp: Path) -> list[str]:
            return ffmpeg_argv("-f", "lavfi", "-i", f"{REFERENCE_CARD},{filters}", "-frames:v", "1",
                               "-update", "1", str(tmp))
    else:
        def cmd(tmp: Path) -> list[str]:
            return ffmpeg_argv("-i", str(reference), "-frames:v", "1", "-vf", filters, "-update", "1", str(tmp))
    return render_to(out, cmd, run)


def _natural(name: str) -> list:
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", name.lower())]


def sequence_files(folder: Path) -> list[Path]:
    """Frames of a sequence in order: a stitched/<key>/ entry's recorded order, else natural name order."""
    if (folder / "result.json").is_file() and (folder / "frames").is_dir():
        result = json.loads((folder / "result.json").read_text())
        files = [folder / "frames" / f for f in result.get("files", [])]
    else:
        files = sorted((p for p in folder.iterdir() if p.suffix.lower() in IMAGE_EXTS), key=lambda p: _natural(p.name))
    if not files:
        raise GradeError(f"no image frames in {folder}")
    return files


def grade_cmd(src: Path, out: Path, filters: str, fps: float | None, has_audio_maps: bool) -> list[str]:
    inp = ["-framerate", f"{fps:g}", "-i", str(src)] if fps else ["-i", str(src)]
    if out.suffix.lower() in IMAGE_EXTS:
        return ffmpeg_argv(*inp, "-frames:v", "1", "-vf", chain(filters, "format=rgb24"), "-update", "1", str(out))
    maps = ["-map", "0:v:0", "-map", "0:a?", "-c:a", "copy"] if has_audio_maps else ["-map", "0:v:0"]
    return ffmpeg_argv(*inp, *maps, "-vf", chain(filters, "scale=out_color_matrix=bt709", "format=yuv420p",
                                    "setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709:range=tv"), "-c:v",
                       "libx264", "-preset", "medium", "-crf", "16", "-colorspace", "bt709",
                       "-color_primaries", "bt709", "-color_trc", "bt709", "-movflags", "+faststart", "-f", "mp4" if out.suffix.lower() != ".mov" else "mov",
                       str(out))


def grade(src: Path, out: Path, look: AppliedLook, fps: float = 30.0, run: BytesRunner = run_bytes) -> dict:
    """Apply the look to an image, a video or a folder of frames (-> H.264 at `fps`). Atomic output."""
    filters = look_filter(look)
    if out.suffix.lower() not in IMAGE_EXTS + (".mp4", ".mov"):
        raise GradeError(f"{out}: output must be .mp4, .mov or an image")
    if src.is_dir():
        if out.suffix.lower() in IMAGE_EXTS:
            raise GradeError("a frame folder grades to a video (.mp4/.mov), not an image")
        files = sequence_files(src)
        with tempfile.TemporaryDirectory(prefix="editz-seq-") as tmpdir:
            ext = files[0].suffix.lower()
            for i, f in enumerate(files):
                if f.suffix.lower() != ext:
                    raise GradeError(f"mixed frame types in {src}: {files[0].name} and {f.name}")
                os.symlink(f.resolve(), Path(tmpdir) / f"{i:06d}{ext}")
            pattern = Path(tmpdir) / f"%06d{ext}"
            render_to(out, lambda tmp: grade_cmd(pattern, tmp, filters, fps, False), run, timeout=GRADE_TIMEOUT)
        frames = len(files)
    elif src.suffix.lower() in IMAGE_EXTS + VIDEO_EXTS:
        video_in = src.suffix.lower() in VIDEO_EXTS
        if video_in and out.suffix.lower() in IMAGE_EXTS:
            raise GradeError("grade a video to .mp4/.mov; use grade-preview for a still")
        render_to(out, lambda tmp: grade_cmd(src, tmp, filters, None, video_in), run, timeout=GRADE_TIMEOUT)
        frames = None
    else:
        raise GradeError(f"{src}: not an image, a video or a folder of frames")
    return {"out": str(out), "source": str(src), "look": look.name, "seed": look.seed, "filter": filters,
            "frames": frames}
