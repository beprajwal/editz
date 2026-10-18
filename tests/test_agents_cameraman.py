import json
from pathlib import Path

import pytest
from agentfix import context, copy_template, director_plan, fake_stitch, fake_track, template
from media import SID, needs_ffmpeg

from editz.agents.cameraman import ClipTrack, run_cameraman
from editz.agents.runner import FakeRunner, FakeStep
from editz.agents.stills import StitchedClip
from editz.edit import ReelPlan
from editz.stitch import StitchJob, StitchParams
from editz.track import stitched_input

pytestmark = needs_ffmpeg


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Path:
    return template(tmp_path_factory.mktemp("template"))


def test_cameraman_builds_stitched_paths(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    plan = ReelPlan.model_validate_json(json.dumps(director_plan(project, cfg)))
    results = fake_stitch(tmp_path)(project, cfg, [StitchJob(source=SID, in_s=c.in_s, out_s=c.out_s,
                                                             params=StitchParams()) for c in plan.clips])
    stitched, tracks = {}, {}
    for c, r in zip(plan.clips, results):
        stitched[c.id] = StitchedClip(r["key"], 10.0, round(c.in_s * 10), round(c.out_s * 10))
        tf, path = fake_track()(project, stitched_input(project, r["key"]), cfg, c.in_s, c.out_s)
        tracks[c.id] = ClipTrack(tf, str(path.relative_to(project.root)))
    late = {"clips": [{"clip": c.id, "keyframes": [{"t": c.in_s + 30, "yaw": 0, "pitch": 0}]} for c in plan.clips]}
    good = {"clips": [{"clip": c.id, "keyframes": [{"t": c.in_s, "yaw": 10, "pitch": 0}], "subjects": [1]}
                      for c in plan.clips]}
    runner = FakeRunner({"cameraman": [lambda call: [FakeStep("submit_result", late), FakeStep("submit_result", good)]]})
    camera = run_cameraman(context(project, cfg, runner), 1, plan, stitched, tracks, {}, [])
    assert "must be at the clip start" in runner.results[0][0].text
    path = camera.clips["a"]
    assert (path.space, path.source, path.measured_on) == ("stitched", SID, stitched["a"].key)
    assert path.stabilization["flowstate"] is True and path.track == tracks["a"].rel and path.subjects == [1]
    overview = [b for b in runner.calls[0].content if hasattr(b, "label")]
    assert len(overview) == 3 and overview[0].path.is_file()
    assert any("scout_hint_PROXY_space" in b for b in runner.calls[0].content if isinstance(b, str))
    assert runner.calls[0].tool_names() == ["stitched_view", "track_query", "submit_result"]


def test_non_increasing_keyframes_are_rejected_in_session(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    plan = ReelPlan.model_validate_json(json.dumps(director_plan(project, cfg)))
    results = fake_stitch(tmp_path)(project, cfg, [StitchJob(source=SID, in_s=c.in_s, out_s=c.out_s,
                                                             params=StitchParams()) for c in plan.clips])
    stitched, tracks = {}, {}
    for c, r in zip(plan.clips, results):
        stitched[c.id] = StitchedClip(r["key"], 10.0, round(c.in_s * 10), round(c.out_s * 10))
        tf, path = fake_track()(project, stitched_input(project, r["key"]), cfg, c.in_s, c.out_s)
        tracks[c.id] = ClipTrack(tf, str(path.relative_to(project.root)))
    c0 = plan.clips[0]
    bad = {"clips": [{"clip": c.id, "keyframes": [{"t": c.in_s, "yaw": 0, "pitch": 0}] if c is not c0 else
                      [{"t": c0.in_s + 0.5, "yaw": 0, "pitch": 0}, {"t": c0.in_s + 0.2, "yaw": 5, "pitch": 0}]}
                     for c in plan.clips]}
    good = {"clips": [{"clip": c.id, "keyframes": [{"t": c.in_s, "yaw": 10, "pitch": 0}]} for c in plan.clips]}
    runner = FakeRunner({"cameraman": [lambda call: [FakeStep("submit_result", bad), FakeStep("submit_result", good)]]})
    camera = run_cameraman(context(project, cfg, runner), 1, plan, stitched, tracks, {}, [])  # no ValidationError
    assert runner.results[0][0].is_error and "increasing" in runner.results[0][0].text
    assert not runner.results[0][1].is_error and set(camera.clips) == {"a", "b", "c"}
