import json
import subprocess
from pathlib import Path

import numpy as np
import pytest
from media import SID, needs_ffmpeg
from reelfix import KEY_A, camera_dict, dot_clip, frames_entry, plan_dict, project_with_probe, video_entry, write_reel

from editz import generations
from editz.camera import Pose, frame_point, poses_for
from editz.config import Config, OutputConfig, ReframeConfig
from editz.edit import CameraPath
from editz.raster import run_bytes
from editz.reel import ClipInput
from editz.reframe import ReframeError, frame_times, load_reframed, reframe_cmd, run_reframe

CFG = Config(output=OutputConfig(sizes={"9:16": "216x384"}), reframe=ReframeConfig(interp="line", preset="ultrafast"))
PAN = [{"t": 0.5, "yaw": -20.0, "pitch": 0.0, "fov": 60.0, "ease": "linear"},
       {"t": 2.4, "yaw": 20.0, "pitch": 0.0, "fov": 60.0}]


def _inp(kind: str) -> ClipInput:
    from editz.edit import ClipPlan
    clip = ClipPlan.model_validate_json(json.dumps({"id": "a", "source": SID, "frames": [5, 25]}))
    files = tuple(Path(f"/s/frames/{i}.jpg") for i in range(5, 25))
    return ClipInput(clip, KEY_A, kind, 10.0, 5, 25, files if kind == "frames" else (),
                     Path("/s/clip.mp4") if kind == "video" else None, 3, {}, "0" * 16)


def test_reframe_cmd_shapes():
    pose = Pose(-20, 0, 60, 0)
    cmd = reframe_cmd(_inp("frames"), pose, CFG.reframe, (216, 384), Path("/o/a.mp4"), Path("/t/camera.cmd"),
                      Path("/t/frames"))
    assert cmd[cmd.index("-framerate") + 1] == "10" and cmd[cmd.index("-i") + 1] == "/t/frames/%06d.jpg"
    vf = cmd[cmd.index("-vf") + 1]
    assert vf.startswith("sendcmd=f=/t/camera.cmd,v360@cam=e:flat:yaw=-20:pitch=0:roll=0:")
    assert vf.endswith(":w=216:h=384:reset_rot=1:interp=line,scale=out_range=tv,format=yuv420p")
    assert cmd[cmd.index("-frames:v") + 1] == "20" and "-an" in cmd
    cmd = reframe_cmd(_inp("video"), pose, CFG.reframe, (216, 384), Path("/o/a.mp4"), None, None)
    vf = cmd[cmd.index("-vf") + 1]
    assert vf.startswith("trim=start_frame=3:end_frame=23,setpts=N/(10*TB),v360@cam=") and "sendcmd" not in vf


def _dot_x(path: Path, w: int, h: int) -> list[float]:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vf", "format=gray", "-f", "rawvideo", "-"],
                         capture_output=True, check=True).stdout
    xs = []
    for f in np.frombuffer(raw, np.uint8).reshape(-1, h, w).astype(float):
        yy, xx = np.nonzero(f > 100)
        wts = f[yy, xx]
        xs.append(float((xx * wts).sum() / wts.sum() + 0.5) if len(xx) else float("nan"))
    return xs


def _check_frame_accuracy(project, clip_entry_kind: str):
    plan, camera = json.loads(json.dumps(plan_dict([{"id": "a", "source": SID, "stitched": KEY_A,
                                                     "frames": [5, 25]}]))), camera_dict({"a": PAN})
    write_reel(project, plan, camera)
    (r,) = run_reframe(project, 1, CFG)
    assert (r.frames, r.reused, r.commands) == (20, False, 19)
    path = CameraPath.model_validate_json(json.dumps(camera["clips"]["a"]))
    poses = poses_for(path, [(5 + k) / 10 for k in range(20)], 10.0)
    expected = [frame_point(p, 216, 384, 0.0, 0.0)[0] for p in poses]
    got = _dot_x(r.file, 216, 384)
    assert len(got) == 20
    # a one-frame slip would be ~7.6 px off (the camera turns 2.1 degrees a frame at 3.6 px/degree)
    assert got == pytest.approx(expected, abs=1.5)


@needs_ffmpeg
def test_reframe_is_frame_accurate_on_sdk_frames(tmp_path: Path):
    project = project_with_probe(tmp_path, fps=10.0, duration_s=4.0)
    frames_entry(project, KEY_A, dot_clip(tmp_path / "dot.mp4"), [(0, 40)])
    _check_frame_accuracy(project, "frames")


@needs_ffmpeg
def test_reframe_is_frame_accurate_on_an_imported_clip(tmp_path: Path):
    project = project_with_probe(tmp_path, fps=10.0, duration_s=4.0)
    video_entry(project, KEY_A, dot_clip(tmp_path / "dot.mp4"), (2, 30), 10.0)
    _check_frame_accuracy(project, "video")


@needs_ffmpeg
def test_reframe_reuses_unchanged_clips(tmp_path: Path):
    project = project_with_probe(tmp_path, fps=10.0, duration_s=4.0)
    frames_entry(project, KEY_A, dot_clip(tmp_path / "dot.mp4"), [(0, 40)])
    clips = [{"id": "a", "source": SID, "frames": [0, 10]}, {"id": "b", "source": SID, "frames": [20, 30]}]
    write_reel(project, plan_dict(clips), camera_dict({"a": PAN, "b": PAN}))
    calls = []

    def run(cmd, timeout, stdin=None):
        calls.append(cmd[0])
        return run_bytes(cmd, timeout, stdin)

    first = run_reframe(project, 1, CFG, run=run)
    assert [r.reused for r in first] == [False, False]
    gen1 = generations.current(project.root / "reels" / "1" / "reframe")
    calls.clear()
    again = run_reframe(project, 1, CFG, run=run)
    assert [r.reused for r in again] == [True, True] and calls == []  # nothing rendered, no new generation
    assert generations.current(project.root / "reels" / "1" / "reframe") == gen1
    write_reel(project, plan_dict(clips), camera_dict({"a": PAN, "b": [{"t": 2.0, "yaw": 90.0, "pitch": 0.0}]}))
    third = run_reframe(project, 1, CFG, run=run)
    assert [r.reused for r in third] == [True, False] and calls.count("ffmpeg") == 1
    gen, meta = load_reframed(project, 1)
    assert gen.name == "gen-2" and sorted(meta["clips"]) == ["a", "b"] and meta["clips"]["b"]["commands"] == 0
    assert (gen / "a.mp4").stat().st_ino == third[0].file.stat().st_ino


@needs_ffmpeg
def test_failed_reframe_keeps_the_live_generation(tmp_path: Path):
    project = project_with_probe(tmp_path, fps=10.0, duration_s=4.0)
    frames_entry(project, KEY_A, dot_clip(tmp_path / "dot.mp4"), [(0, 40)])
    write_reel(project, plan_dict([{"id": "a", "source": SID, "frames": [0, 10]}]), camera_dict({"a": PAN}))
    run_reframe(project, 1, CFG)
    with pytest.raises(ReframeError, match="9 frames out for 10 in"):
        run_reframe(project, 1, CFG, force=True, count=lambda p: 9)
    gen, meta = load_reframed(project, 1)
    assert gen.name == "gen-1" and not (gen.parent / "gen-2").exists()


def test_load_reframed_needs_a_run(tmp_path: Path):
    project = project_with_probe(tmp_path)
    with pytest.raises(ReframeError, match="editz reframe trip --reel 1"):
        load_reframed(project, 1)


def test_frame_times():
    assert frame_times(_inp("frames"))[:3] == [0.5, 0.6, 0.7]


def test_mixed_image_types_are_refused(tmp_path: Path):
    inp = _inp("frames")
    files = tuple(Path(f"/s/frames/{i}.{'png' if i == 7 else 'jpg'}") for i in range(5, 25))
    inp = ClipInput(inp.clip, inp.key, "frames", 10.0, 5, 25, files, None, 0, {}, "0" * 16)
    path = CameraPath.model_validate_json(json.dumps(camera_dict({"a": PAN})["clips"]["a"]))
    from editz.reframe import render_clip
    with pytest.raises(ReframeError, match=r"mix image types \(\.jpg, \.png\)"):
        render_clip(inp, path, CFG.reframe, (216, 384), tmp_path / "a.mp4")
