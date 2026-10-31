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
    assert runner.calls[0].tool_names() == ["stitched_view", "track_query", "check_camera", "submit_result"]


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


def _bike_heading(project, source: str, forward: float) -> None:
    """A measured, current heading for `source`: the bike points at stitched yaw `forward` throughout."""
    from editz.fsutil import write_json
    from editz.heading import Heading, _key, heading_path
    h = Heading(source, [0.0, 1000.0], [forward, forward], [0.9, 0.9], [5.0, 5.0], True, "gyro+template", [])
    write_json(heading_path(project, source), {**h.as_dict(), "key": _key(project, source)})


def test_rider_rule_and_bike_relative_yaws(tmp_path: Path, built: Path):
    """Issue #65: a view of the rider is refused; yaw_ref "bike" yaws are baked to follow the measured forward."""
    project, cfg = copy_template(built, tmp_path)
    plan = ReelPlan.model_validate_json(json.dumps(director_plan(project, cfg)))
    results = fake_stitch(tmp_path)(project, cfg, [StitchJob(source=SID, in_s=c.in_s, out_s=c.out_s,
                                                             params=StitchParams()) for c in plan.clips])
    stitched = {c.id: StitchedClip(r["key"], 10.0, round(c.in_s * 10), round(c.out_s * 10))
                for c, r in zip(plan.clips, results)}
    _bike_heading(project, SID, 90.0)
    back = {"clips": [{"clip": c.id, "keyframes": [{"t": c.in_s, "yaw": -90, "pitch": 0}]} for c in plan.clips]}
    road = {"clips": [{"clip": c.id, "yaw_ref": "bike", "keyframes": [{"t": c.in_s, "yaw": 10, "pitch": -20}]}
                      for c in plan.clips]}
    runner = FakeRunner({"cameraman": [lambda call: [FakeStep("submit_result", back), FakeStep("submit_result", road)]]})
    camera = run_cameraman(context(project, cfg, runner), 1, plan, stitched, {}, {}, [])
    first = runner.results[0][0]
    assert first.is_error and "the rider" in first.text and "clip a" in first.text
    assert not runner.results[0][1].is_error
    assert all(abs(k.yaw - 100) < 0.5 for k in camera.clips["a"].keyframes)
    task_text = "".join(b for b in runner.calls[0].content if isinstance(b, str))
    assert "bike_forward_stitched" in task_text and "centimetres from the rider" in task_text


def test_bike_yaw_ref_needs_a_measured_heading(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    plan = ReelPlan.model_validate_json(json.dumps(director_plan(project, cfg)))
    results = fake_stitch(tmp_path)(project, cfg, [StitchJob(source=SID, in_s=c.in_s, out_s=c.out_s,
                                                             params=StitchParams()) for c in plan.clips])
    stitched = {c.id: StitchedClip(r["key"], 10.0, round(c.in_s * 10), round(c.out_s * 10))
                for c, r in zip(plan.clips, results)}
    bike = {"clips": [{"clip": c.id, "yaw_ref": "bike", "keyframes": [{"t": c.in_s, "yaw": 0, "pitch": 0}]}
                      for c in plan.clips]}
    plain = {"clips": [{"clip": c.id, "keyframes": [{"t": c.in_s, "yaw": 0, "pitch": 0}]} for c in plan.clips]}
    runner = FakeRunner({"cameraman": [lambda call: [FakeStep("submit_result", bike), FakeStep("submit_result", plain)]]})
    run_cameraman(context(project, cfg, runner), 1, plan, stitched, {}, {}, [])
    assert runner.results[0][0].is_error and "needs a measured bike forward" in runner.results[0][0].text


def test_qa_reports_a_saved_path_that_shows_the_rider(tmp_path: Path, built: Path):
    """The same rule re-checked by QA on camera.json (a hand-edited or older path) as a major brief issue."""
    from editz.agents.qa import rider_issues
    from editz.edit import save_model
    from editz.reel import camera_path

    project, cfg = copy_template(built, tmp_path)
    plan = ReelPlan.model_validate_json(json.dumps(director_plan(project, cfg)))
    results = fake_stitch(tmp_path)(project, cfg, [StitchJob(source=SID, in_s=c.in_s, out_s=c.out_s,
                                                             params=StitchParams()) for c in plan.clips])
    stitched = {c.id: StitchedClip(r["key"], 10.0, round(c.in_s * 10), round(c.out_s * 10))
                for c, r in zip(plan.clips, results)}
    _bike_heading(project, SID, 0.0)
    road = {"clips": [{"clip": c.id, "keyframes": [{"t": c.in_s, "yaw": 0, "pitch": -20}]} for c in plan.clips]}
    ctx = context(project, cfg, FakeRunner({"cameraman": [lambda call: [FakeStep("submit_result", road)]]}))
    save_model(camera_path(project, 1), run_cameraman(ctx, 1, plan, stitched, {}, {}, []))
    assert rider_issues(ctx, 1, plan) == []
    _bike_heading(project, SID, 180.0)  # the same path, now looking back at the rider
    issues = rider_issues(ctx, 1, plan)
    assert {i.clip for i in issues} == {"a", "b", "c"}
    assert all(i.stage == "cameraman" and i.severity == "major" and i.brief for i in issues)


def test_check_camera_dry_runs_without_using_an_attempt(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    plan = ReelPlan.model_validate_json(json.dumps(director_plan(project, cfg)))
    results = fake_stitch(tmp_path)(project, cfg, [StitchJob(source=SID, in_s=c.in_s, out_s=c.out_s,
                                                             params=StitchParams()) for c in plan.clips])
    stitched = {c.id: StitchedClip(r["key"], 10.0, round(c.in_s * 10), round(c.out_s * 10))
                for c, r in zip(plan.clips, results)}
    _bike_heading(project, SID, 90.0)
    back = {"clips": [{"clip": c.id, "keyframes": [{"t": c.in_s, "yaw": -90, "pitch": 0}]} for c in plan.clips]}
    road = {"clips": [{"clip": c.id, "yaw_ref": "bike", "keyframes": [{"t": c.in_s, "yaw": 0, "pitch": -20}]}
                      for c in plan.clips]}
    runner = FakeRunner({"cameraman": [lambda call: [FakeStep("check_camera", back), FakeStep("check_camera", road),
                                                     FakeStep("submit_result", road)]]})
    run_cameraman(context(project, cfg, runner), 1, plan, stitched, {}, {}, [])
    first, second, final = runner.results[0]
    assert json.loads(first.text)["ok"] is False and "the rider" in first.text
    assert json.loads(second.text) == {"ok": True, "problems": []}
    assert not final.is_error
