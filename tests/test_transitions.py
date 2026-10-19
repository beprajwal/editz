"""Transitions (#37): centred on the cut, frame counts exact, whip sweeps the 360 view."""
import json
import subprocess
from pathlib import Path

import numpy as np
import pytest
from media import SID, needs_ffmpeg
from test_compose import cfg_for, reel

from editz.camera import Pose
from editz.compose import run_compose
from editz.edit import ReelPlan, Transition
from editz.mediainfo import count_frames
from editz.reframe import run_reframe
from editz.transitions import Resolved, Sweep, apply_sweep, join_graph, length, sweep_total


def tr(**kw) -> Transition:
    return Transition.model_validate_json(json.dumps(kw))


def test_lengths_snap_to_beats_and_stay_even():
    assert length(tr(type="dissolve"), 120.0, 30, 100) == 8  # half a beat at 120 BPM = 0.25 s = 7.5 -> 8
    assert length(tr(type="whip"), 120.0, 30, 100) == 4
    assert length(tr(type="slide", beats=1.0), 101.0, 30, 100) == 18  # 17.8 -> 18
    assert length(tr(type="zoom", frames=7), None, 30, 100) == 6
    assert length(tr(type="blur", beats=2.0), 60.0, 30, 100) == 30  # capped at MAX_FRAMES
    assert length(tr(type="dissolve", frames=20), 120.0, 30, 9) == 8  # at most the shorter clip
    with pytest.raises(ValueError):
        tr(type="dissolve", frames=4, beats=0.5)


def _plan(clips) -> dict:
    return {"version": 1, "clips": clips, "music": {"track": "x"}}


def test_plan_rules():
    a = {"id": "a", "source": SID, "frames": [0, 10]}
    with pytest.raises(ValueError, match="first clip"):
        ReelPlan.model_validate_json(json.dumps(_plan([{**a, "transition": {"type": "dissolve"}}])))
    b = {"id": "b", "source": "other", "frames": [0, 10], "transition": {"type": "whip"}}
    with pytest.raises(ValueError, match="same source"):
        ReelPlan.model_validate_json(json.dumps(_plan([a, b])))
    with pytest.raises(ValueError, match="left or right"):
        tr(type="whip", direction="up")


def test_join_graph_keeps_the_cut_timeline():
    g = join_graph(3, [0, 60, 150], "30", [Resolved(1, "dissolve", 8, "left"), Resolved(2, "whip", 6, "right")],
                   200, "", 216)
    assert "[c0]tpad=stop_mode=clone:stop=4,settb=1/30[t0]" in g
    assert "xfade=transition=fade:duration=0.266667:offset=1.866667,settb=1/30[j1]" in g  # (60 - 4) / 30
    assert "gblur" in g and "enable='gte(n,87)'" in g and "enable='lt(n,3)'" in g  # clip 1 is 90 frames
    assert "[j1][t2]concat=n=2:v=1:a=0,settb=1/30[j2]" in g and g.endswith("trim=end_frame=200,setpts=N/(30*TB),format=yuv420p[v]")


def test_whip_sweep_stays_off_the_back_of_the_sphere():
    assert sweep_total(0.0, 90.0, "left") == 90.0  # one continuous pan, the short way
    assert sweep_total(0.0, -50.0, "right") == -50.0
    assert sweep_total(0.0, 10.0, "right") == 70.0  # views too close: a fixed pan out and in
    assert sweep_total(0.0, 170.0, "left") == -70.0  # too far: never sweep across the rider behind the camera
    poses = [Pose(10.0, 0.0, 62.0)] * 5
    total = sweep_total(10.0, 80.0, "right")
    a = apply_sweep(poses, Sweep(tail=3, tail_deg=total / 2))
    b = apply_sweep([Pose(80.0, 0.0, 62.0)] * 5, Sweep(head=3, head_deg=-total / 2))
    assert a[:2] == poses[:2] and b[3:] == [Pose(80.0, 0.0, 62.0)] * 2
    assert (a[-1].yaw - b[0].yaw) % 360 == pytest.approx(0, abs=1e-3)  # continuous at the cut
    steps = [abs(((a[k + 1].yaw - a[k].yaw) + 180) % 360 - 180) for k in range(1, 4)]
    assert steps == sorted(steps)  # accelerates into the cut
    assert max(abs(p.yaw - 10.0) for p in a) <= 35.0 + 1e-6


CLIPS3 = [{"id": "a", "source": SID, "frames": [0, 20]},
          {"id": "b", "source": SID, "frames": [40, 60]},
          {"id": "c", "source": SID, "frames": [80, 100]}]


def _frames(path: Path, w: int = 216, h: int = 384) -> np.ndarray:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(-1, h, w).astype(float)


@needs_ffmpeg
@pytest.mark.parametrize("kind", ["dissolve", "slide", "zoom", "blur"])
def test_xfade_transitions_keep_frame_count_and_cut(tmp_path: Path, kind: str):
    cfg = cfg_for(tmp_path)
    clips = [CLIPS3[0], CLIPS3[1], {**CLIPS3[2], "transition": {"type": kind, "frames": 6}}]  # after a plain cut
    project, _ = reel(tmp_path, clips, cfg)
    report = run_compose(project, 1, cfg)
    assert report["frames"] == 180 and count_frames(Path(report["draft"])) == 180
    assert report["transitions"] == [{"into": 2, "type": kind, "frames": 6, "direction": "left"}]
    assert [c["start_s"] for c in report["clips"]] == [0.0, 2.0, 4.0]  # cuts unchanged, still on the beats


@needs_ffmpeg
def test_dissolve_mixes_only_around_the_cut(tmp_path: Path):
    cfg = cfg_for(tmp_path)
    plain_dir, mix_dir = tmp_path / "plain", tmp_path / "mix"
    plain_dir.mkdir(), mix_dir.mkdir()
    p1, _ = reel(plain_dir, CLIPS3, cfg_for(plain_dir))
    plain = _frames(Path(run_compose(p1, 1, cfg_for(plain_dir))["draft"]))
    clips = [CLIPS3[0], {**CLIPS3[1], "transition": {"type": "dissolve", "frames": 8}}, CLIPS3[2]]
    p2, _ = reel(mix_dir, clips, cfg_for(mix_dir))
    mixed = _frames(Path(run_compose(p2, 1, cfg_for(mix_dir))["draft"]))
    diff = np.abs(plain - mixed).mean(axis=(1, 2))
    assert diff[:54].max() < 2 and diff[66:].max() < 2  # identical away from the cut at frame 60
    assert diff[57:63].max() > diff[:54].max()


@needs_ffmpeg
def test_whip_reframes_a_sweep_and_keeps_frames(tmp_path: Path):
    cfg = cfg_for(tmp_path)
    clips = [CLIPS3[0], {**CLIPS3[1], "transition": {"type": "whip", "frames": 8, "direction": "right"}}]
    project, _ = reel(tmp_path, clips, cfg)
    report = run_compose(project, 1, cfg)
    assert report["frames"] == 120 and count_frames(Path(report["draft"])) == 120
    cmd = next((project.root / "reels/1/reframe").glob("gen-*/a.cmd")).read_text()
    assert "yaw" in cmd  # the fixed view now turns at the clip's end
    # changing the transition makes the reframe stale for compose
    plan = json.loads((project.root / "reels/1/plan.json").read_text())
    plan["clips"][1]["transition"]["direction"] = "left"
    (project.root / "reels/1/plan.json").write_text(json.dumps(plan))
    from editz.compose import ComposeError
    with pytest.raises(ComposeError, match="changed since it was reframed"):
        run_compose(project, 1, cfg)
    run_reframe(project, 1, cfg)
    assert count_frames(Path(run_compose(project, 1, cfg)["draft"])) == 120
