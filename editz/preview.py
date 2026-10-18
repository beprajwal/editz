"""editz preview-view: one flat view of a source's proxy at time t -> PNG (an agent tool; proxy space, a hint)."""
from pathlib import Path

from editz.ff import run_ffmpeg
from editz.proc import run_capture
from editz.project import Project, source_dir
from editz.proxy import load_meta, proxy_path
from editz.sdkrun import CaptureRunner
from editz.views import View, view_cmd


class PreviewError(Exception):
    pass


def default_out(project: Project, source_id: str, t: float, view: View) -> Path:
    name = f"{source_id}_t{t:.2f}_y{view.yaw:g}_p{view.pitch:g}_f{view.fov:g}_{view.width}x{view.height}.png"
    return source_dir(project.root, "previews", source_id) / name


def render_preview(
    project: Project, source_id: str, t: float, view: View, out: Path | None = None, run: CaptureRunner = run_capture
) -> Path:
    meta = load_meta(project, source_id)
    if not 0 <= t < meta.duration_s:
        raise PreviewError(f"t={t:g}s is outside {source_id} (0-{meta.duration_s:g}s)")
    out = out or default_out(project, source_id, t, view)
    out.parent.mkdir(parents=True, exist_ok=True)
    run_ffmpeg(view_cmd(proxy_path(project, source_id), t, view, out), run)
    return out
