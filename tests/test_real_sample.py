"""Opt-in: the analysis stages on a real Insta360 .insv. EDITZ_SAMPLE_INSV=/path/to/VID_..._00_..insv uv run pytest
tests/test_real_sample.py -v (the 2026-10-18 check used VID_20250416_143628_00_005.insv, X5, 24.44 s, no LRV).
"""
import os
from pathlib import Path

import pytest
from media import needs_ffmpeg

from editz.config import Config
from editz.ff import video_streams
from editz.ffprobe import probe_file
from editz.project import create_project
from editz.proxy import proxy_path, run_proxy

INSV = os.environ.get("EDITZ_SAMPLE_INSV")
pytestmark = [pytest.mark.skipif(not INSV, reason="set EDITZ_SAMPLE_INSV"), needs_ffmpeg]


def test_real_insv_proxy(tmp_path: Path):
    src = Path(INSV).expanduser()
    streams = video_streams(src)
    assert len(streams) == 2 and streams[0]["width"] == streams[0]["height"]  # one square stream per lens
    project, _ = create_project(tmp_path / "projects", "real", [src])
    (meta,), _ = run_proxy(project, Config())
    assert (meta.via, meta.layout, meta.width, meta.height) == ("insv", "two_streams", 1920, 960)
    info = probe_file(proxy_path(project, meta.source))
    assert info.duration_s == pytest.approx(probe_file(src).duration_s, abs=0.1)
