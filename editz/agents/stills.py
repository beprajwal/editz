"""Images the agents look at, rendered by editz (never by the agents): proxy views, stitched views and
overviews, reframed stills and the sampled draft. Everything lands under the folder the caller names."""
import math
from dataclasses import dataclass
from pathlib import Path

from editz.grade import grade_preview, stitched_still
from editz.preview import render_preview
from editz.project import Project
from editz.raster import ffmpeg_argv, run_bytes, run_ff
from editz.stitch import cached_result
from editz.views import View, wrap_yaw

PROXY_SIZE = (640, 360)  # flat proxy stills (Colorist pass 1, Director, must ranges)
OVERVIEW_SIZE = (960, 480)  # equirect overview of a stitched frame (Cameraman)
VIEW_SIZE = (270, 480)  # a 9:16 stitched view (Cameraman's stitched_view)
REFRAMED_SIZE = (540, 960)  # reframed stills (Colorist pass 2, checkpoint 2)


@dataclass(frozen=True)
class StitchedClip:
    """Where a planned clip's stitched pixels are: frames [f0, f1) of its source in stitched/<key>/."""

    key: str
    fps: float
    f0: int
    f1: int

    def frame_at(self, t: float) -> int:
        return min(self.f1 - 1, max(self.f0, math.floor(t * self.fps + 0.5)))


def proxy_still(project: Project, source: str, t: float, yaw: float, pitch: float, out: Path,
                fov: float = 90.0, size: tuple[int, int] = PROXY_SIZE, run=None) -> Path:
    view = View(wrap_yaw(yaw), max(-90.0, min(90.0, pitch)), fov, *size)
    return render_preview(project, source, t, view, out) if run is None else \
        render_preview(project, source, t, view, out, run)


def _stitched_src(project: Project, clip: StitchedClip, t: float) -> tuple[Path, float | None]:
    frame = clip.frame_at(t)
    result = cached_result(project, clip.key) or {}
    if result.get("kind") == "video" or result.get("imported"):
        return stitched_still(project, clip.key, at=(frame - result["frame_range"][0]) / clip.fps)
    return stitched_still(project, clip.key, frame=frame)


def stitched_view(project: Project, clip: StitchedClip, t: float, yaw: float, pitch: float, fov: float,
                  out: Path, size: tuple[int, int] = VIEW_SIZE, run=run_bytes) -> Path:
    src, seek = _stitched_src(project, clip, t)
    grade_preview(src, out, view=(wrap_yaw(yaw), pitch, fov), size=size, seek=seek, run=run)
    return out


def stitched_overview(project: Project, clip: StitchedClip, t: float, out: Path, run=run_bytes) -> Path:
    src, seek = _stitched_src(project, clip, t)
    grade_preview(src, out, size=OVERVIEW_SIZE, seek=seek, run=run)
    return out


def reframed_still(video: Path, t: float, out: Path, run=run_bytes) -> Path:
    grade_preview(video, out, size=REFRAMED_SIZE, seek=max(0.0, t), run=run)
    return out


def sample_video(video: Path, duration_s: float, fps: float, width: int, max_images: int, out_dir: Path,
                 run=run_bytes) -> list[tuple[float, Path]]:
    """Frames at `fps` (lowered so at most max_images come out), scaled to `width`. Returns (reel time, file)."""
    if max_images < 1:
        return []
    rate = min(fps, max_images / max(duration_s, 1e-6))
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("f*.jpg"):
        old.unlink()
    run_ff(ffmpeg_argv("-i", str(video), "-vf", f"fps={rate:.6f},scale={width}:-2", "-q:v", "4",
                       "-frames:v", str(max_images), "-start_number", "0", str(out_dir / "f%04d.jpg")), run)
    files = sorted(out_dir.glob("f*.jpg"))
    return [(round(i / rate, 3), f) for i, f in enumerate(files)]
