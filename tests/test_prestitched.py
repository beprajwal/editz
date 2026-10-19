import json
import subprocess
from pathlib import Path

import numpy as np
import pytest

from editz.config import SdkConfig
from editz.fsutil import read_json, write_json
from editz.probe import ProbeFile, classify_layout, load_probe, run_probe
from editz.stitch import StitchError, StitchJob, check_not_flat, run_stitch_jobs, stitch_one
from tests.media import SID, VIDEO, eac_clip, equirect_clip, needs_ffmpeg, new_project

W, H = 960, 480


def test_classify_layout():
    assert classify_layout([{"width": 3264, "height": 2176}]) == "eac"
    assert classify_layout([{"width": 3840, "height": 1920}]) == "equirect"
    assert classify_layout([{"width": 3840, "height": 3840}, {"width": 3840, "height": 3840}]) == "raw"
    assert classify_layout([{"width": 3840, "height": 3840}]) == "raw"
    assert classify_layout([]) == "raw"


def _sdk_result(inputs):
    # what MediaSDK said about the real X5 file: its own logical size, not the stream's
    return {"inputs": inputs, "ok": True, "media_type": {"name": "VIDEO_PURE", "value": 20}, "width": 1920,
            "height": 1920, "fps": 10.0, "bitrate": 1, "duration_ms": 12000, "empty": False}


def _capture(cmd, timeout):
    args = cmd[cmd.index("ins-probe") + 1:]
    res = [_sdk_result(a.split(",")) for a in args]
    return 0, json.dumps({"ok": True, "results": res}) + "\n", ""


@pytest.fixture
def eac_project(tmp_path: Path):
    eq = equirect_clip(tmp_path / "eq.mp4", width=W)
    eac = eac_clip(eq, tmp_path / "eac.mp4", face=W // 4)
    project = new_project(tmp_path, insv=eac)
    return project, eq


@needs_ffmpeg
def test_probe_detects_eac_and_override(eac_project):
    project, _ = eac_project
    probe, _ = run_probe(project, SdkConfig(), capture=_capture)
    p = probe.sources[SID]
    assert (p.layout, p.stream_width, p.stream_height, p.width) == ("eac", 720, 480, 1920)
    assert load_probe(project).sources[SID].layout == "eac"
    probe, again = run_probe(project, SdkConfig(), capture=_capture, overrides={SID: "raw"})
    assert again == [SID] and probe.sources[SID].layout == "raw"


def _ref_frame(src: Path, n: int, vf: str, out: Path) -> Path:
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), "-vf",
                    f"select='eq(n\\,{n})',{vf}", "-frames:v", "1", "-fps_mode", "passthrough", str(out)], check=True)
    return out


def _gray(path: Path, w: int, h: int) -> np.ndarray:
    out = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(path), "-frames:v", "1", "-vf",
                          f"scale={w}:{h}:flags=area,format=gray", "-f", "rawvideo", "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(out, dtype=np.uint8).reshape(h, w).astype(np.float32)


def _diff(a: Path, b: Path) -> float:
    return float(np.abs(_gray(a, W, H) - _gray(b, W, H)).mean())


@needs_ffmpeg
def test_stitch_eac_matches_direct_v360(eac_project, tmp_path: Path):
    project, _ = eac_project
    probe, _ = run_probe(project, SdkConfig(), capture=_capture)
    job = StitchJob(source=SID, frame_ranges=[(45, 48), (60, 62)], params={"output_width": W, "output_height": H})
    (r,) = run_stitch_jobs(project, SdkConfig(), [job])
    assert (r["stitcher"], r["layout"], r["kind"], r["frames"]) == ("ffmpeg-v360", "eac", "frames", 5)
    assert r["stabilization"] == {"method": "none", "note": "pre-stitched by camera/app"}
    assert [m["frame"] for m in r["frame_map"]] == [45, 46, 47, 60, 61]
    assert r["notes"]  # FlowState/denoise defaults were ignored, and recorded
    frames = project.root / "stitched" / r["key"] / "frames"
    assert sorted(p.name for p in frames.iterdir()) == sorted(f"{i}.jpg" for i in (45, 46, 47, 60, 61))
    eac = project.host_path(project.source(SID).files[0])
    ref = {n: _ref_frame(eac, n, f"v360=input=eac:output=e:w={W}:h={H}", tmp_path / f"ref{n}.png")
           for n in (45, 47, 50, 60, 61)}
    for n in (45, 47, 60, 61):
        assert _diff(frames / f"{n}.jpg", ref[n]) < 4, n
    assert _diff(frames / "45.jpg", ref[45]) < _diff(frames / "45.jpg", ref[50])  # exact index, not a neighbour
    assert _diff(frames / "60.jpg", ref[60]) < _diff(frames / "60.jpg", ref[50])
    assert _gray(frames / "45.jpg", 64, 32).std() > 5  # not flat
    # cache hit; layout is part of the key
    (again,) = run_stitch_jobs(project, SdkConfig(), [job])
    assert again["cached"]
    run_probe(project, SdkConfig(), capture=_capture, overrides={SID: "equirect"})
    probe2 = load_probe(project)
    assert probe2.sources[SID].layout == "equirect"
    (other,) = run_stitch_jobs(project, SdkConfig(), [job])
    assert other["key"] != r["key"]


@needs_ffmpeg
def test_check_not_flat(tmp_path: Path):
    flat, busy = tmp_path / "flat.jpg", tmp_path / "busy.jpg"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "color=c=0x6090c0:s=320x160",
                    "-frames:v", "1", str(flat)], check=True)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x160",
                    "-frames:v", "1", str(busy)], check=True)
    with pytest.raises(StitchError, match="flat single-colour"):
        check_not_flat(tmp_path, ["flat.jpg"], "k")
    check_not_flat(tmp_path, ["flat.jpg", "busy.jpg"], "k")  # one flat frame in a range is allowed
    check_not_flat(tmp_path, ["busy.jpg"], "k")
