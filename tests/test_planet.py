"""Little planet / stereographic projection in reframe (#89)."""
import json
import subprocess
from pathlib import Path

import pytest
from media import needs_ffmpeg

from editz.camera import (PLANET_D_FOV, PLANET_MIX, Pose, apply_planet, d_fov, planet_filter, planet_pose,
                          poses_for, sendcmd_script)
from editz.config import ReframeConfig
from editz.edit import CameraPath, ClipPlan, Keyframe, PlanetIntro, ReelPlan
from editz.reel import ClipInput
from editz.reframe import clip_poses, fingerprint, render_clip


def path(*kfs):
    return CameraPath(space="stitched", source="s", keyframes=list(kfs), smoothing_s=0)


def test_planet_keyframes_give_a_smooth_weight():
    p = path(Keyframe(t=0, yaw=0, pitch=0, projection="planet"), Keyframe(t=1, yaw=0, pitch=0))
    w = [x.planet for x in poses_for(p, [i / 10 for i in range(11)])]
    assert w[0] == 1.0 and w[-1] == 0.0 and all(a >= b for a, b in zip(w, w[1:]))
    assert all(x.planet == 0 for x in poses_for(path(Keyframe(t=0, yaw=0, pitch=0)), [0, .5]))


def test_intro_holds_then_unrolls_and_keeps_higher_weights():
    poses = [Pose(0, 0, 62) for _ in range(30)]
    times = [10 + i / 10 for i in range(30)]
    out = apply_planet(poses, times, hold_s=0.5, unroll_s=1.0)
    assert [p.planet for p in out[:6]] == [1.0] * 6 and out[15].planet == 0.0 and 0 < out[10].planet < 1


def test_planet_pose_endpoints():
    w, h = 1080, 1920
    pitch, fov, roll, mix = planet_pose(Pose(10, -5, 62, 4, 1.0), w, h)
    assert (pitch, fov, roll, mix) == (-90.0, PLANET_D_FOV, 0.0, 1.0)
    pitch, fov, roll, mix = planet_pose(Pose(10, -5, 62, 4, PLANET_MIX), w, h)
    assert pitch == -5 and roll == 4 and mix == 1.0 and fov > d_fov(62, w, h)  # same centre scale as flat
    assert planet_pose(Pose(10, -5, 62, 4, 0.0), w, h)[3] == 0.0


def test_sendcmd_drives_both_branches_only_with_a_planet():
    flat = [Pose(0, 0, 62), Pose(1, 0, 62)]
    assert "planet" not in sendcmd_script(flat, 30, 540, 960)
    planet = [Pose(0, 0, 62, 0, 1.0), Pose(1, 0, 62, 0, 0.5), Pose(2, 0, 62, 0, 0.0)]
    script = sendcmd_script(planet, 30, 540, 960)
    assert "v360@planet pitch" in script and "blend@mix all_opacity 0" in script and "v360@planet yaw 2" in script
    assert planet_filter(planet[0], 540, 960, "cubic").startswith("split[pl_a][pl_b];[pl_a]v360@planet=e:sg:")


def inp(clip, video=Path("x.mp4"), frames=30):
    return ClipInput(clip, "k", "video", 30.0, 0, frames, (), video, 0, {}, "stamp", "30/1")


def test_flat_fingerprints_are_unchanged_and_intro_is_in_them():
    plain = ClipPlan(id="a", source="s", in_s=0, out_s=1)
    p = path(Keyframe(t=0, yaw=0, pitch=0))
    before = fingerprint(inp(plain), p, ReframeConfig(), (540, 960))
    # the same path written with an explicit flat projection keeps its identity
    explicit = path(Keyframe(t=0, yaw=0, pitch=0, projection="flat"))
    assert fingerprint(inp(plain), explicit, ReframeConfig(), (540, 960)) == before
    planet = plain.model_copy(update={"planet": PlanetIntro()})
    assert fingerprint(inp(planet), p, ReframeConfig(), (540, 960)) != before


def test_plan_digest_ignores_absent_planet():
    from editz.assetlib.plan import render_plan_data
    plan = ReelPlan.model_validate_json(json.dumps({"version": 1, "clips": [{"id": "a", "source": "s", "in_s": 0,
                                                                           "out_s": 1}], "music": {"track": "t"}}))
    assert "planet" not in render_plan_data(plan)["clips"][0]


@needs_ffmpeg
def test_planet_intro_renders_every_frame(tmp_path):
    video = tmp_path / "eq.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=512x256:rate=30:duration=1",
                    "-pix_fmt", "yuv420p", str(video)], check=True)
    clip = ClipPlan(id="a", source="s", in_s=0, out_s=1, planet=PlanetIntro(hold_s=0.2, unroll_s=0.5))
    out = tmp_path / "a.mp4"
    commands, _ = render_clip(inp(clip, video), path(Keyframe(t=0, yaw=0, pitch=0)), ReframeConfig(), (90, 160), out)
    assert out.is_file() and commands > 0
    assert "v360@planet" in out.with_suffix(".cmd").read_text()
    assert [p.planet for p in clip_poses(inp(clip, video), path(Keyframe(t=0, yaw=0, pitch=0)),
                                         ReframeConfig())][-1] == 0.0
