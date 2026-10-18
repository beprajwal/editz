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
                     ("cameraman", "cameraman"), ("colorist", "colorist-look"), ("qa", "qa")]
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
    assert usage["total_usd"] == pytest.approx(0.06) and len(usage["calls"]) == 6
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
    assert [c.agent for c in runner.calls].count("qa") == 3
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
    assert [c.agent for c in runner.calls].count("qa") == 1  # a look change re-runs compose only
