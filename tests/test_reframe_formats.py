"""Plan 5: reframe in every output format of a plan, each format its own generation."""
import json
import os
import subprocess
from pathlib import Path

import numpy as np
import pytest
from media import SID, needs_ffmpeg
from reelfix import KEY_A, camera_dict, dot_clip, frames_entry, plan_dict, project_with_probe, write_reel

from editz import generations
from editz.camera import frame_point, path_for, poses_for
from editz.config import Config, OutputConfig, ReframeConfig
from editz.edit import CameraPath
from editz.mediainfo import count_frames
from editz.raster import run_bytes
from editz.reframe import ReframeError, load_reframed, reframe_base, run_reframe, run_reframe_all

SIZES = {"9:16": "216x384", "16:9": "384x216", "4:5": "216x270", "1:1": "216x216", "4:3": "288x216"}
CFG = Config(output=OutputConfig(sizes=SIZES), reframe=ReframeConfig(interp="line", preset="ultrafast"))
PAN = [{"t": 0.5, "yaw": -20.0, "pitch": 0.0, "fov": 60.0, "ease": "linear"},
       {"t": 2.4, "yaw": 20.0, "pitch": 0.0, "fov": 60.0}]
CLIPS = [{"id": "a", "source": SID, "frames": [5, 25]}]


def _project(tmp_path: Path, formats: list[str], camera: dict | None = None):
    project = project_with_probe(tmp_path, fps=10.0, duration_s=4.0)
    frames_entry(project, KEY_A, dot_clip(tmp_path / "dot.mp4"), [(0, 40)])
    write_reel(project, plan_dict(CLIPS, formats=formats), camera or camera_dict({"a": PAN}))
    return project


def _size(path: Path) -> tuple[int, int]:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True, check=True).stdout
    w, h = out.strip().split(",")
    return int(w), int(h)


def _dot(path: Path, w: int, h: int) -> list[tuple[float, float]]:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vf", "format=gray", "-f", "rawvideo", "-"],
                         capture_output=True, check=True).stdout
    out = []
    for f in np.frombuffer(raw, np.uint8).reshape(-1, h, w).astype(float):
        yy, xx = np.nonzero(f > 100)
        wts = f[yy, xx]
        out.append(((xx * wts).sum() / wts.sum() + 0.5, (yy * wts).sum() / wts.sum() + 0.5))
    return out


@needs_ffmpeg
def test_every_format_frame_accurate_at_its_size(tmp_path: Path):
    """Golden frame counts and sizes per format; the dot (yaw 0, pitch 0) lands where the format's lens puts it
    on every frame (a one-frame slip would be several pixels off)."""
    project = _project(tmp_path, ["16:9", "4:5", "1:1", "4:3"])
    done = run_reframe_all(project, 1, CFG)
    assert list(done) == ["9:16", "16:9", "4:5", "1:1", "4:3"]
    path = CameraPath.model_validate_json(json.dumps(camera_dict({"a": PAN})["clips"]["a"]))
    poses = poses_for(path, [(5 + k) / 10 for k in range(20)], 10.0)
    for aspect, clips in done.items():
        (clip,) = clips
        w, h = CFG.output.size(aspect)
        assert (clip.aspect, clip.frames, count_frames(clip.file), _size(clip.file)) == (aspect, 20, 20, (w, h))
        assert clip.file.parent.parent == reframe_base(project, 1, aspect)
        expected = [frame_point(p, w, h, 0.0, 0.0) for p in poses]
        assert np.abs(np.array(_dot(clip.file, w, h)) - np.array(expected)).max() < 1.5, aspect
    assert (project.root / "reels/1/reframe").is_dir() and (project.root / "reels/1/reframe-16x9").is_dir()
    assert load_reframed(project, 1, "16:9")[1]["aspect"] == "16:9" and load_reframed(project, 1)[1]["width"] == 216
    assert done["16:9"][0].capped == 20 and done["4:5"][0].capped == 0  # fov 60 at 16:9 would be 123 degrees wide


@needs_ffmpeg
def test_legacy_9x16_pixels_are_unchanged(tmp_path: Path):
    """A v1 plan (no formats) renders exactly what the pre-Plan-5 filter rendered (literal filter string from
    main @ 2afb502): decoded frames are identical."""
    still = [{"t": 0.0, "yaw": 10.0, "pitch": -5.0, "fov": 80.0}]
    project = project_with_probe(tmp_path, fps=10.0, duration_s=4.0)
    frames_entry(project, KEY_A, dot_clip(tmp_path / "dot.mp4"), [(0, 40)])
    write_reel(project, plan_dict(CLIPS), camera_dict({"a": still}))
    (clip,) = run_reframe(project, 1, CFG)
    legacy = tmp_path / "legacy.mp4"
    links = tmp_path / "links"
    links.mkdir()
    for k, i in enumerate(range(5, 25)):
        os.symlink(project.root / "stitched" / KEY_A / "frames" / f"{i}.jpg", links / f"{k:06d}.jpg")
    vf = ("v360@cam=e:flat:yaw=10:pitch=-5:roll=0:d_fov=119.4070:w=216:h=384:reset_rot=1:interp=line,"
          "scale=out_range=tv,format=yuv420p")
    subprocess.run(["ffmpeg", "-v", "error", "-framerate", "10", "-i", str(links / "%06d.jpg"), "-vf", vf,
                    "-frames:v", "20", "-an", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "12",
                    "-pix_fmt", "yuv420p", "-color_range", "tv", str(legacy)], check=True)
    decode = lambda p: subprocess.run(["ffmpeg", "-v", "error", "-i", str(p), "-f", "rawvideo", "-"],  # noqa: E731
                                      capture_output=True, check=True).stdout
    assert decode(clip.file) == decode(legacy)


@needs_ffmpeg
def test_formats_have_independent_identities(tmp_path: Path):
    """Adding formats, resizing one or giving one an override re-renders only that format; the others keep their
    generation and files (same inode)."""
    project = _project(tmp_path, [])
    calls = []

    def run(cmd, timeout, stdin=None):
        calls.append(cmd)
        return run_bytes(cmd, timeout, stdin)

    (first,) = run_reframe_all(project, 1, CFG, run=run)["9:16"]
    gen916 = generations.current(reframe_base(project, 1))
    write_reel(project, plan_dict(CLIPS, formats=["16:9", "4:5"]), camera_dict({"a": PAN}))
    calls.clear()
    done = run_reframe_all(project, 1, CFG, run=run)
    assert [c[0].reused for c in done.values()] == [True, False, False]
    assert generations.current(reframe_base(project, 1)) == gen916
    gen45 = generations.current(reframe_base(project, 1, "4:5"))
    ino45 = done["4:5"][0].file.stat().st_ino

    bigger = Config(output=OutputConfig(sizes={**SIZES, "16:9": "416x234"}), reframe=CFG.reframe)
    done = run_reframe_all(project, 1, bigger, run=run)
    assert [c[0].reused for c in done.values()] == [True, False, True]
    assert _size(done["16:9"][0].file) == (416, 234)

    over = camera_dict({"a": PAN})
    over["clips"]["a"]["overrides"] = {"16:9": [{"t": 0.5, "yaw": 5.0, "pitch": 0.0, "fov": 60.0}]}
    write_reel(project, plan_dict(CLIPS, formats=["16:9", "4:5"]), over)
    done = run_reframe_all(project, 1, bigger, run=run)
    assert [c[0].reused for c in done.values()] == [True, False, True]
    assert done["16:9"][0].commands == 0  # the override is a fixed view
    assert generations.current(reframe_base(project, 1)) == gen916 and first.file.is_file()
    assert generations.current(reframe_base(project, 1, "4:5")) == gen45
    assert done["4:5"][0].file.stat().st_ino == ino45
    path = path_for(CameraPath.model_validate_json(json.dumps(over["clips"]["a"])), "16:9")
    expected = frame_point(poses_for(path, [0.5], 10.0)[0], 416, 234, 0.0, 0.0)
    assert np.abs(np.array(_dot(done["16:9"][0].file, 416, 234)[0]) - np.array(expected)).max() < 1.5


@needs_ffmpeg
def test_cap_is_counted_and_unknown_formats_refused(tmp_path: Path):
    zoom = [{"t": 0.5, "yaw": 0.0, "pitch": 0.0, "fov": 40.0, "ease": "linear"},
            {"t": 2.4, "yaw": 0.0, "pitch": 0.0, "fov": 90.0}]  # 16:9 reaches the 120-degree cap at fov ~57
    project = _project(tmp_path, ["16:9", "4:3"], camera_dict({"a": zoom}))
    done = run_reframe_all(project, 1, CFG)
    capped = done["16:9"][0].capped
    assert 0 < capped < 20 and done["9:16"][0].capped == 0 and done["4:3"][0].capped < capped
    assert load_reframed(project, 1, "16:9")[1]["clips"]["a"]["capped_frames"] == capped
    with pytest.raises(ReframeError, match=r"made in 9:16, 16:9, 4:3, not 4:5; add the format to plan.json's \"formats\""):
        run_reframe_all(project, 1, CFG, aspects=["4:5"])
    with pytest.raises(ReframeError, match=r"no reframed clips in 1:1; run `editz reframe trip --reel 1 --aspects 1:1`"):
        load_reframed(project, 1, "1:1")
