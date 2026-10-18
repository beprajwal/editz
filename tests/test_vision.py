"""Opt-in: the real YOLO + ByteTrack path. EDITZ_VISION_TESTS=1 uv run --extra vision pytest -m vision -v

Needs the `vision` extra and network on first run (ultralytics downloads the weights into models/).
"""
import importlib.util
import os
import subprocess
from pathlib import Path

import pytest
from media import SID, VIDEO, needs_ffmpeg

from editz.config import Config, PathsConfig
from editz.project import create_project
from editz.proxy import ProxyMeta, publish_proxy
from editz.track import proxy_input, run_track

REPO_MODELS = Path(__file__).resolve().parent.parent / "models"

pytestmark = [
    pytest.mark.vision,
    pytest.mark.skipif(os.environ.get("EDITZ_VISION_TESTS") != "1", reason="set EDITZ_VISION_TESTS=1"),
    pytest.mark.skipif(importlib.util.find_spec("ultralytics") is None, reason="needs `uv sync --extra vision`"),
    needs_ffmpeg,
]


def test_yolo_bytetrack_finds_people_in_a_projected_photo(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("YOLO_CONFIG_DIR", str(REPO_MODELS / "ultralytics"))  # before anything imports ultralytics
    bus = Path(importlib.util.find_spec("ultralytics").submodule_search_locations[0]) / "assets" / "bus.jpg"
    card = tmp_path / "card"
    card.mkdir()
    (card / VIDEO).write_bytes(b"x")
    project, _ = create_project(tmp_path / "projects", "trip", [card])
    proxy = tmp_path / "bus360.mp4"
    # ultralytics' bus.jpg (810x1080) projected onto the sphere around yaw 40, 3 s long
    subprocess.run(["ffmpeg", "-v", "error", "-loop", "1", "-i", str(bus), "-t", "3", "-r", "10",
                    "-vf", "v360=flat:e:ih_fov=60:iv_fov=75.2:yaw=-40:w=1920:h=960,format=yuv420p", "-c:v", "libx264",
                    "-preset", "ultrafast", str(proxy)], check=True)
    publish_proxy(project, SID, proxy, ProxyMeta(source=SID, via="lrv", layout="equirect", width=1920, height=960,
                                                 fps=10.0, duration_s=3.0))
    result, _ = run_track(project, proxy_input(project, SID), Config(paths=PathsConfig(models_dir=REPO_MODELS)))
    main = next(t for t in result.tracks if t.id == result.primary)
    assert main.label in {"person", "bus"}
    assert len(main.samples) >= 10
    assert all(abs(s.yaw - 40) < 25 for s in main.samples)
