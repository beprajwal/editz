from pathlib import Path

import pytest
from media import SID, install_proxy, moving_box_clip, needs_ffmpeg, new_project

from editz.ff import gray_frame
from editz.preview import PreviewError, render_preview
from editz.views import View


def _boxed_project(tmp_path: Path):
    project = new_project(tmp_path)
    install_proxy(project, SID, moving_box_clip(tmp_path / "box.mp4"))
    return project


@needs_ffmpeg
def test_render_preview_seeks_and_turns(tmp_path: Path):
    project = _boxed_project(tmp_path)
    at_start = render_preview(project, SID, 0.0, View(-30, 0, 40, 160, 90))
    assert at_start == project.root / "previews" / SID / f"{SID}_t0.00_y-30_p0_f40_160x90.png"
    assert gray_frame(at_start, 0, 160, 90)[45, 80] > 200  # box at yaw -30 at t=0
    mid = render_preview(project, SID, 2.0, View(0, 0, 40, 160, 90), out=tmp_path / "mid.png")
    assert gray_frame(mid, 0, 160, 90)[45, 80] > 200  # box reaches yaw 0 at t=2
    behind = render_preview(project, SID, 2.0, View(180, 0, 40, 160, 90), out=tmp_path / "behind.png")
    assert gray_frame(behind, 0, 160, 90).max() < 40


@needs_ffmpeg
def test_render_preview_rejects_time_outside_clip(tmp_path: Path):
    project = _boxed_project(tmp_path)
    with pytest.raises(PreviewError, match="outside"):
        render_preview(project, SID, 4.5, View(0, 0, 90, 64, 64))
