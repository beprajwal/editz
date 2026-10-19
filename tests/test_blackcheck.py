"""No black frames (owner's rule): blackdetect + black edge bands, and export refuses a file that has them."""
import subprocess
from pathlib import Path

import pytest
from media import needs_ffmpeg
from test_export import _drafted

from editz import export
from editz.blackcheck import check_video, describe
from editz.export import ExportError, run_export


def _clip(path: Path, vf: str = "") -> Path:
    src = "testsrc2=s=216x384:r=30:d=3"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", src, *(["-vf", vf] if vf else []),
                    "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast", str(path)], check=True)
    return path


@needs_ffmpeg
def test_clean_video_passes(tmp_path: Path):
    r = check_video(_clip(tmp_path / "ok.mp4"), 30.0, (216, 384))
    assert r["ok"] and describe(r) == "no black frames"


@needs_ffmpeg
def test_one_black_frame_is_caught(tmp_path: Path):
    r = check_video(_clip(tmp_path / "b.mp4", "drawbox=c=black:t=fill:enable='eq(n,45)'"), 30.0, (216, 384))
    assert not r["ok"] and len(r["black"]) == 1 and r["black"][0][0] == pytest.approx(1.5, abs=0.05)
    r = check_video(_clip(tmp_path / "s.mp4", "drawbox=c=black:t=fill:enable='lt(n,2)'"), 30.0, (216, 384))
    assert not r["ok"] and r["black"][0][0] == 0.0


@needs_ffmpeg
def test_black_edges_are_caught(tmp_path: Path):
    r = check_video(_clip(tmp_path / "e.mp4", "drawbox=x=0:y=0:w=216:h=30:c=black:t=fill"), 30.0, (216, 384))
    assert not r["ok"] and not r["black"] and r["edges"][0]["side"] == "top"
    assert "black edge" in describe(r)


@needs_ffmpeg
def test_export_fails_on_black_frames(tmp_path: Path, monkeypatch):
    project, cfg = _drafted(tmp_path)
    monkeypatch.setattr(export, "check_video", lambda *a, **k: {"ok": False, "black": [[1.0, 1.04]], "edges": [],
                                                                "edge_hits": 0})
    with pytest.raises(ExportError, match="black frames at 1-1.04s"):
        run_export(project, 1, cfg)
