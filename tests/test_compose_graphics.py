"""Graphics in compose (#36): overlays drawn only in their window, frame count exact, report for QA."""
import json
import subprocess
from pathlib import Path

import numpy as np
import pytest
from media import needs_ffmpeg
from test_compose import CLIPS, _fonts, cfg_for, reel

from editz.compose import PlanProblem, draft_cmd, run_compose
from editz.mediainfo import count_frames


def _frame(path: Path, t: float, w: int = 216, h: int = 384) -> np.ndarray:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", str(path), "-frames:v", "1",
                          "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(h, w, 3).astype(float)


def _set(project, **over):
    path = project.root / "reels/1/plan.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), **over}))


@needs_ffmpeg
def test_graphic_is_drawn_in_its_window_only(tmp_path: Path):
    _fonts(tmp_path)
    cfg = cfg_for(tmp_path)
    project, _ = reel(tmp_path, CLIPS, cfg)
    plain = run_compose(project, 1, cfg)
    _set(project, fonts={"display": "Test Display", "body": "Test Display"},
         graphics=[{"template": "sticker", "params": {"label": "GO"}, "start_s": 1.0, "end_s": 3.0,
                    "placement": "top-right", "animation": "none", "scale": 2.0}])
    report = run_compose(project, 1, cfg)
    draft = Path(report["draft"])
    assert count_frames(draft) == report["frames"] == plain["frames"]
    item, = report["graphics"]
    assert item["template"] == "sticker" and item["placement"] == "top-right" and item["inside_safe_zone"]
    x0, y0, x1, y1 = item["box"]
    cy, cx = (y0 + y1) // 2, (x0 + x1) // 2
    before, during, after = (_frame(draft, t)[cy, cx] for t in (0.5, 2.0, 4.0))
    ref = _frame(Path(plain["draft"]), 2.0)[cy, cx]
    assert np.abs(during - ref).max() > 40  # the amber badge is there
    assert np.abs(before - _frame(Path(plain["draft"]), 0.5)[cy, cx]).max() < 12
    assert np.abs(after - _frame(Path(plain["draft"]), 4.0)[cy, cx]).max() < 12
    assert report["fingerprint"] != plain["fingerprint"]


@needs_ffmpeg
def test_auto_placement_and_a_bad_graphic(tmp_path: Path):
    _fonts(tmp_path)
    cfg = cfg_for(tmp_path)
    project, _ = reel(tmp_path, CLIPS, cfg, fonts={"display": "Test Display", "body": "Test Display"},
                      graphics=[{"template": "callout", "params": {"value": 0}, "start_s": 0.0, "end_s": 2.0,
                                 "placement": "auto", "animation": "pop",
                                 "keyframes": [{"t": 0.0, "params": {"value": 0}}, {"t": 0.4, "params": {"value": 60}}]}])
    report = run_compose(project, 1, cfg)
    item, = report["graphics"]
    assert item["placement"] in ("top-left", "top", "top-right", "left", "center", "right", "bottom-left", "bottom",
                                 "bottom-right")
    assert item["frames_rendered"] > 1 and count_frames(Path(report["draft"])) == report["frames"]
    _set(project, graphics=[{"template": "callout", "params": {"value": "@speed"}, "start_s": 0.0, "end_s": 1.0}])
    with pytest.raises(PlanProblem, match="needs GPS"):
        run_compose(project, 1, cfg)


def test_draft_cmd_keeps_copy_without_text_or_graphics(tmp_path: Path):
    cfg = cfg_for(tmp_path)
    cmd = draft_cmd("ffmpeg", Path("v.mp4"), Path("m.m4a"), Path("o.mp4"), None, None, cfg)
    assert "copy" in cmd and "-filter_complex" not in cmd
