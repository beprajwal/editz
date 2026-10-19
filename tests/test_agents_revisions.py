"""Checkpoint feedback survives the exit/resume of interactive mode (P4-M4, ported from the independent review):
the real pipeline loop and interactive lifecycle; only artifact-dependent media stages are no-ops."""
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from editz.agents.binding import Binding
from editz.agents.context import RunContext, RunOptions
from editz.agents.interactive import (AwaitingAgent, AwaitingCheckpoint, InteractiveDecider, InteractiveRunner,
                                      record_decision)
from editz.agents.orchestrator import Pipeline, REEL_STAGES
from editz.agents.prompting import feedback_block, task
from editz.agents.served import ServedCall
from editz.config import Config
from editz.fsutil import write_json
from editz.project import Manifest, Project
from editz.status import stage


ROOT = project = None  # set by the test
cfg = Config()


class MediaFreePipeline(Pipeline):
    def done(self, n, name):
        return self.ok(name, n)

    def render_draft(self, n):
        return ROOT / "review.html"

    def stage_cameraman(self, n, feedback):
        # A no-media QA-bound request is enough to exercise the unchanged key/replay logic.
        content = [task("Make the next revision")]
        if feedback:
            content += [feedback_block(feedback)]
        req, _ = self.ctx.bound("qa", "qa", "cameraman", n, content,
                                Binding("qa", {"ids": [], "room": 30, "auto": 0}), "Submit revision")
        def apply():
            out = self.ctx.call(req)
            write_json(ROOT / "applied.json", out.model_dump(mode="json"))
        self.step("cameraman", n, apply)


def make_pipeline():
    runner = InteractiveRunner(project.root)
    ctx = RunContext.create(project, cfg, RunOptions(), runner)
    decider = InteractiveDecider(project, cfg)
    p = MediaFreePipeline(ctx, decider, decider=decider)
    for name in REEL_STAGES:
        if name not in ("cameraman", "checkpoint-2"):
            setattr(p, "stage_" + name.replace("-", "_"),
                    lambda n, feedback, name=name: p.step(name, n, lambda: None))
    return p


def test_checkpoint_feedback_survives_the_exit_and_resume(tmp_path):
    global ROOT, project
    ROOT = tmp_path
    project = Project(ROOT / "projects" / "trip", Manifest(name="trip", created_at=datetime.now(UTC)))
    project.save()
    # Already-completed stages leading up to checkpoint 2.
    for name in REEL_STAGES[:8]:
        with stage(project.root, name, 1):
            pass
    write_json(project.root / "interactive" / "checkpoint.json",
               {"id": "2:1", "checkpoint": 2, "reels": [1], "looks": []})
    record_decision(project.root, "feedback", "cameraman: keep the rider visible")

    with patch("editz.agents.orchestrator.colorist.load_grade", return_value=SimpleNamespace(looks=[])), \
         patch("editz.agents.interactive.draft_summary", return_value={}):
        try:
            make_pipeline().reel(1)
        except AwaitingAgent as e:
            first = e.pending
        else:
            raise AssertionError("expected feedback revision task")

    first_folder = Path(first["dir"])
    first_call = json.loads((first_folder / "call.json").read_text())
    assert "keep the rider visible" in str(first_call["content"])
    served = ServedCall(first_folder)
    assert not served.call("submit_result", {"passed": True, "notes": "Followed user feedback"}).is_error

    # Resume exactly as documented: a fresh RunContext/InteractiveDecider/Pipeline.
    with patch("editz.agents.orchestrator.colorist.load_grade", return_value=SimpleNamespace(looks=[])), \
         patch("editz.agents.interactive.draft_summary", return_value={}):
        try:
            make_pipeline().reel(1)
        except AwaitingAgent as e:
            second = e.pending
        except AwaitingCheckpoint:
            second = None
        else:
            raise AssertionError("unexpected completion")
    assert second is None, "the accepted feedback revision must resume without asking for another task"
    assert json.loads((ROOT / "applied.json").read_text())["notes"] == "Followed user feedback"
    assert not (project.root / "interactive" / "decision.json").exists()
    assert not (project.root / "revisions.json").exists()  # done: nothing left to redo
