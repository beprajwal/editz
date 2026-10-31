"""The whole `editz run` on synthetic media with scripted agents: no API calls, real reframe/compose/export."""
import json
from pathlib import Path

import pytest
from agentfix import agents, context, copy_template, fake_engines, template
from media import needs_ffmpeg

from editz.agents.checkpoints import ScriptedConsole
from editz.agents.orchestrator import Pipeline
from editz.agents.runner import submit
from editz.edit import load_camera, load_plan
from editz.status import read_status
from editz.textpreview import TextError, libass_ffmpeg


def _libass() -> bool:
    try:
        libass_ffmpeg(None)
        return True
    except TextError:
        return False


pytestmark = [needs_ffmpeg, pytest.mark.libass,
              pytest.mark.skipif(not _libass(), reason="needs an ffmpeg with libass (brew install ffmpeg-full)")]


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Path:
    return template(tmp_path_factory.mktemp("template"))


def test_full_run_with_fake_agents(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    runner = agents(project, cfg)
    calls: list[str] = []
    ctx = context(project, cfg, runner)
    assert Pipeline(ctx, ScriptedConsole([]), fake_engines(tmp_path, calls)).run() == [1]

    order = [(c.agent, c.stage) for c in runner.calls]
    assert order == [("scout", "scout"), ("director", "director"), ("colorist", "colorist-base"),
                     ("cameraman", "cameraman"), ("colorist", "colorist-look"),
                     *[("qa", "asset-review")] * 3, ("qa", "qa")]
    plan = load_plan(project.root / "reels/1/plan.json")
    assert [round(c.out_s - c.in_s, 1) for c in plan.clips] == [2.0, 2.0, 2.0]  # snapped onto the beat grid
    assert plan.look == "warm-test" and all(c.stitched for c in plan.clips) and plan.platforms == ["reels"]
    camera = load_camera(project.root / "reels/1/camera.json")
    path = camera.clips["a"]
    assert path.space == "stitched" and path.measured_on == plan.clips[0].stitched
    assert path.track.startswith("tracks/") and path.stabilization["flowstate"] is True
    compose = json.loads(next((project.root / "reels/1/compose").glob("gen-*/compose.json")).read_text())
    assert compose["beats"]["ok"] and compose["text"] == "rendered"
    final = next((project.root / "reels/1/final").glob("gen-*/export.json"))
    assert set(json.loads(final.read_text())["platforms"]) == {"reels"}
    for name in ("director", "checkpoint-1"):
        assert read_status(project.root, name, 1).status == "ok"
    for name in ("colorist-base", "stitch-frames", "track", "cameraman", "reframe", "colorist-look", "compose",
                 "qa", "checkpoint-2", "export"):
        assert read_status(project.root, name, 1).status == "ok", name
    usage = json.loads((ctx.run_dir / "usage.json").read_text())
    assert usage["total_usd"] == pytest.approx(0.09) and len(usage["calls"]) == 9
    assert usage["by_agent"]["colorist"] == pytest.approx(0.02)
    assert usage["calls"][1]["tool_calls"] == ["beats", "check_plan", "submit_result"]
    assert (project.root / "review/plan.html").is_file() and (project.root / "review/reel-1.html").is_file()
    assert calls[:4] == ["probe", "telemetry", "proxy", "candidates"] and "stitch" in calls and "track" in calls


def test_rerun_skips_everything_and_from_redoes_the_tail(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    Pipeline(context(project, cfg, agents(project, cfg)), ScriptedConsole([]), fake_engines(tmp_path)).run()
    idle = agents(project, cfg)
    Pipeline(context(project, cfg, idle), ScriptedConsole([]), fake_engines(tmp_path)).run()
    assert idle.calls == []  # nothing changed: no agent is called again
    tail = agents(project, cfg)
    Pipeline(context(project, cfg, tail, from_stage="compose"), ScriptedConsole([]), fake_engines(tmp_path)).run()
    assert [c.agent for c in tail.calls] == ["qa"]


def test_qa_sends_work_back_at_most_twice(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    def fail(call):
        return submit({"passed": False, "issues": [{"stage": "cameraman", "clip": "b", "issue": "subject cut off"}]})

    runner = agents(project, cfg, qa=[fail, fail, fail])
    console = ScriptedConsole([])
    Pipeline(context(project, cfg, runner), console, fake_engines(tmp_path)).run()
    assert [c.agent for c in runner.calls].count("cameraman") == 3  # first pass + 2 redos
    assert [c.stage for c in runner.calls].count("qa") == 3
    redo = [c for c in runner.calls if c.agent == "cameraman"][1]
    assert any("subject cut off" in b for b in redo.content if isinstance(b, str))
    assert any("left for checkpoint 2" in s for s in console.said)
    issues = json.loads((project.root / "reels/1/qa.json").read_text())["issues"]
    assert issues and "subject cut off" in (project.root / "review/reel-1.html").read_text()


def test_interactive_checkpoints(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    runner = agents(project, cfg)
    runner.scripts["director"] = [runner.scripts["director"][0]] * 2
    console = ScriptedConsole(["f", "shorter captions please", "a", "2", "a"])
    Pipeline(context(project, cfg, runner, auto=False), console, fake_engines(tmp_path)).run()
    directors = [c for c in runner.calls if c.agent == "director"]
    assert len(directors) == 2
    assert any("<user_feedback>" in b and "shorter captions" in b for b in directors[1].content if isinstance(b, str))
    assert load_plan(project.root / "reels/1/plan.json").look == "flat-test"  # picked look 2 at checkpoint 2
    assert [c.stage for c in runner.calls].count("qa") == 1  # a look change re-runs compose only


def _flaky_compose(engines, fail_times: int):
    from editz.compose import PlanProblem

    real, state = engines.compose, {"n": 0}

    def compose(p, n, c, mode, replace):
        state["n"] += 1
        if state["n"] <= fail_times:
            raise PlanProblem("the draft's music measures -20 LUFS, more than 1 LU from the target -14")
        return real(p, n, c, mode, replace)

    engines.compose = compose
    return state


def test_a_plan_problem_in_compose_goes_back_to_the_director(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    runner = agents(project, cfg)
    runner.scripts["director"] = [runner.scripts["director"][0]] * 2
    engines = fake_engines(tmp_path)
    state = _flaky_compose(engines, 1)
    console = ScriptedConsole([])
    assert Pipeline(context(project, cfg, runner), console, engines).run() == [1]
    directors = [c for c in runner.calls if c.agent == "director"]
    assert len(directors) == 2 and state["n"] == 2
    assert any("LUFS" in b and "compose_error" in b for b in directors[1].content if isinstance(b, str))
    assert any("back to the Director (1/2)" in s for s in console.said)


def test_compose_sendbacks_stop_at_the_redo_limit(tmp_path: Path, built: Path):
    from editz.agents.orchestrator import StageFailed

    project, cfg = copy_template(built, tmp_path)
    runner = agents(project, cfg)
    runner.scripts["director"] = [runner.scripts["director"][0]] * 3
    engines = fake_engines(tmp_path)
    _flaky_compose(engines, 99)
    with pytest.raises(StageFailed, match="already redid this reel 2 time"):
        Pipeline(context(project, cfg, runner), ScriptedConsole([]), engines).run()
    assert len([c for c in runner.calls if c.agent == "director"]) == 3


def test_plain_rerun_resumes_after_a_failure(tmp_path: Path, built: Path):
    """The resume hint is the plain command: finished stages are skipped from their status files."""
    from editz.agents.orchestrator import StageFailed

    project, cfg = copy_template(built, tmp_path)
    cfg.agents.max_usd_per_run = 0.025  # scout, director, then the budget is gone before colorist-base
    first = agents(project, cfg)
    with pytest.raises(StageFailed, match="agent budget spent"):
        Pipeline(context(project, cfg, first), ScriptedConsole([]), fake_engines(tmp_path)).run()
    assert [c.agent for c in first.calls] == ["scout", "director", "colorist"][:len(first.calls)]
    cfg.agents.max_usd_per_run = 5.0
    second = agents(project, cfg)
    assert Pipeline(context(project, cfg, second), ScriptedConsole([]), fake_engines(tmp_path)).run() == [1]
    assert {c.agent for c in second.calls}.isdisjoint({"scout", "director"})


def _break_plan_once(monkeypatch):
    from editz.agents.orchestrator import Pipeline as P
    from editz.edit import save_model

    real, done = P.render_plans, []

    def render(self, reels):
        if not done:  # a hand edit made while the checkpoint page is open
            done.append(1)
            plan = self.plan(1)
            save_model(self.project.root / "reels/1/plan.json",
                       plan.model_copy(update={"music": plan.music.model_copy(update={"track": "other/song.mp3"})}))
        return real(self, reels)

    monkeypatch.setattr(P, "render_plans", render)


def test_approving_checkpoint_1_revalidates_hand_edited_plans(tmp_path: Path, built: Path, monkeypatch):
    from editz.agents.orchestrator import Stopped

    project, cfg = copy_template(built, tmp_path)
    _break_plan_once(monkeypatch)
    console = ScriptedConsole(["a", "q"])
    with pytest.raises(Stopped):
        Pipeline(context(project, cfg, agents(project, cfg), auto=False), console, fake_engines(tmp_path)).run()
    assert any("not a catalog id" in s for s in console.said) and "before approving" in " ".join(console.said)
    assert read_status(project.root, "checkpoint-1", 1) is None  # approval was refused


def test_auto_approval_fails_on_an_invalid_plan(tmp_path: Path, built: Path, monkeypatch):
    from editz.agents.orchestrator import StageFailed

    project, cfg = copy_template(built, tmp_path)
    _break_plan_once(monkeypatch)
    with pytest.raises(StageFailed, match="not a catalog id"):
        Pipeline(context(project, cfg, agents(project, cfg)), ScriptedConsole([]), fake_engines(tmp_path)).run()


def test_unreadable_plans_are_stage_failures_with_a_status(tmp_path: Path, built: Path):
    from editz.agents.orchestrator import StageFailed

    project, cfg = copy_template(built, tmp_path)
    (project.root / "reels" / "2").mkdir(parents=True)
    (project.root / "reels/2/plan.json").write_text("{not json")
    pipe = Pipeline(context(project, cfg, agents(project, cfg)), ScriptedConsole([]), fake_engines(tmp_path))
    pipe._scout = None
    with pytest.raises(StageFailed, match="director"):
        pipe.direct([1], "again")
    assert read_status(project.root, "director", 1).status == "failed"


def test_from_an_analysis_stage_forces_it(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    calls: list[str] = []
    Pipeline(context(project, cfg, agents(project, cfg), from_stage="proxy"), ScriptedConsole([]),
             fake_engines(tmp_path, calls)).run()
    assert calls[:4] == ["probe", "telemetry", "proxy!", "candidates!"]


def test_from_scout_calls_scout_again(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    Pipeline(context(project, cfg, agents(project, cfg)), ScriptedConsole([]), fake_engines(tmp_path)).run()
    again = agents(project, cfg)
    Pipeline(context(project, cfg, again, from_stage="scout"), ScriptedConsole([]), fake_engines(tmp_path)).run()
    assert [c.agent for c in again.calls][0] == "scout"


def test_compose_errors_reach_the_director_as_untrusted_data(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    runner = agents(project, cfg)
    runner.scripts["director"] = [runner.scripts["director"][0]] * 2
    engines = fake_engines(tmp_path)
    _flaky_compose(engines, 1)
    Pipeline(context(project, cfg, runner), ScriptedConsole([]), engines).run()
    second = [c for c in runner.calls if c.agent == "director"][1]
    text = " ".join(b for b in second.content if isinstance(b, str))
    assert '<untrusted_data name="compose_error">' in text and "<user_feedback>" not in text


# ---- artifact-verified completion: delete an artifact and the stage runs again -----------------------------------


def _first_run(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    Pipeline(context(project, cfg, agents(project, cfg)), ScriptedConsole([]), fake_engines(tmp_path)).run()
    return project, cfg


def _stage_done(project, cfg, tmp_path, name):
    pipe = Pipeline(context(project, cfg, agents(project, cfg)), ScriptedConsole([]), fake_engines(tmp_path))
    return pipe.done(1, name)


def test_resume_regenerates_deleted_final_video(tmp_path: Path, built: Path):
    project, cfg = _first_run(tmp_path, built)
    final = project.root / "reels/1/final"
    outputs = list(final.rglob("*.mp4"))
    assert outputs
    for output in outputs:
        output.unlink()
    assert not _stage_done(project, cfg, tmp_path, "export")
    again = Pipeline(context(project, cfg, agents(project, cfg)), ScriptedConsole([]), fake_engines(tmp_path))
    assert again.run() == [1]
    assert list(final.rglob("*.mp4"))


@pytest.mark.parametrize("victim", ["reels/1/final/gen-*/*_silent.mp4", "reels/1/final/gen-*/audio_cue.txt"])
def test_export_needs_every_file_nonempty(tmp_path: Path, built: Path, victim: str):
    project, cfg = _first_run(tmp_path, built)
    assert _stage_done(project, cfg, tmp_path, "export")
    target = next(project.root.glob(victim))
    target.write_bytes(b"")  # emptied, not deleted
    assert not _stage_done(project, cfg, tmp_path, "export")
    target.unlink()
    assert not _stage_done(project, cfg, tmp_path, "export")


def test_export_is_not_done_for_other_platforms(tmp_path: Path, built: Path):
    project, cfg = _first_run(tmp_path, built)  # exported for "reels" only
    ctx = context(project, cfg, agents(project, cfg), platforms="reels,shorts")
    assert not Pipeline(ctx, ScriptedConsole([]), fake_engines(tmp_path)).done(1, "export")


def _remove(project, rel_glob):
    import shutil

    for p in list(project.root.glob(rel_glob)):
        shutil.rmtree(p) if p.is_dir() else p.unlink()


@pytest.mark.parametrize("name, glob", [
    ("track", "tracks/*/stitched-*.json"),
    ("track", "reels/1/tracks.json"),
    ("cameraman", "reels/1/camera.json"),
    ("colorist-base", "reels/1/grade.json"),
    ("reframe", "reels/1/reframe/gen-*/*.mp4"),
    ("compose", "reels/1/compose/gen-*/draft.mp4"),
    ("qa", "reels/1/qa.json"),
    ("stitch-frames", "projects-stitched-entries"),
])
def test_deleting_a_stage_artifact_makes_the_stage_run_again(tmp_path: Path, built: Path, name: str, glob: str):
    project, cfg = _first_run(tmp_path, built)
    assert _stage_done(project, cfg, tmp_path, name)
    if name == "stitch-frames":
        from editz.stitch import source_dir

        plan = load_plan(project.root / "reels/1/plan.json")
        _remove(project, str(source_dir(project.root, "stitched", plan.clips[0].stitched).relative_to(project.root)))
    else:
        assert list(project.root.glob(glob)), glob
        _remove(project, glob)
    assert not _stage_done(project, cfg, tmp_path, name)


def test_a_draft_from_another_plan_is_not_done(tmp_path: Path, built: Path):
    from editz.edit import save_model

    project, cfg = _first_run(tmp_path, built)
    plan = load_plan(project.root / "reels/1/plan.json")
    first = plan.clips[0]
    save_model(project.root / "reels/1/plan.json", plan.model_copy(update={"clips": [
        first.model_copy(update={"out_s": first.out_s - 0.04}), *plan.clips[1:]]}))
    assert not _stage_done(project, cfg, tmp_path, "compose")
    assert not _stage_done(project, cfg, tmp_path, "export")


def test_auto_does_not_export_over_a_major_brief_issue(tmp_path: Path, built: Path):
    """Issue #65: QA's send-backs did not fix a major issue against the brief, so --auto stops before export."""
    from editz.agents.orchestrator import StageFailed

    project, cfg = copy_template(built, tmp_path)

    def fail(call):
        return submit({"passed": False, "issues": [{"stage": "cameraman", "clip": "b", "brief": True,
                                                     "issue": "the rider's jacket fills the frame"}]})

    runner = agents(project, cfg, qa=[fail, fail, fail])
    with pytest.raises(StageFailed, match="--auto will not export reel 1: 1 major QA issue"):
        Pipeline(context(project, cfg, runner), ScriptedConsole([]), fake_engines(tmp_path)).run()
    assert read_status(project.root, "export", 1) is None or read_status(project.root, "export", 1).status != "ok"
    assert not list((project.root / "reels/1").glob("final/gen-*/export.json"))
