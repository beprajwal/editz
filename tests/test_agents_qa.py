from editz.agents.schemas import QAOutput
from editz.agents import qa


def test_qa_static_issues():
    report = {"beats": {"ok": False, "cuts": [{"t": 2.0, "beat": 2.1, "off_frames": 3.0}]},
              "fits": {"reels": True, "tiktok": False}, "duration_s": 61.0, "music": {"short_by_s": 0.5},
              "captions": [{"text": "hi", "start_s": 1.0, "inside_safe_zone": False, "overflow": True,
                            "subject_overlap": 0.4, "contrast_ok": False, "missing_glyphs": ["é"]}]}
    issues = qa.static_issues(report)
    assert [(i.stage, i.severity) for i in issues] == [
        ("director", "major"), ("director", "major"), ("director", "major"), ("compose", "major"),
        ("director", "major"), ("compose", "major"), ("director", "major"), ("compose", "minor")]
    assert qa.static_issues({"beats": {"ok": True, "cuts": []}, "fits": {}, "music": {}, "captions": []}) == []



def test_agent_issue_limit_leaves_room_for_automatic_issues(tmp_path, monkeypatch):
    import json

    from agentfix import context, copy_template, director_plan, template
    from media import needs_ffmpeg

    from editz.agents.runner import FakeRunner, FakeStep
    from editz.edit import ReelPlan

    del needs_ffmpeg
    project, cfg = copy_template(template(_mk(tmp_path / "t")), _mk(tmp_path / "r"))
    plan = ReelPlan.model_validate_json(json.dumps(director_plan(project, cfg)))
    report = {"beats": {"ok": True, "cuts": []}, "fits": {}, "music": {}, "duration_s": 6.0, "clips": [],
              "captions": [{"text": f"c{k}", "start_s": 1.0, "overflow": True} for k in range(29)]}
    monkeypatch.setattr(qa, "load_draft", lambda project, reel, aspect=None: (tmp_path, report))
    monkeypatch.setattr(qa, "sample_video", lambda *a, **k: [(t, tmp_path / "f.jpg") for t in (1.0, 2.0, 3.0)])
    two = {"passed": True, "issues": [{"stage": "compose", "issue": "x", "severity": "minor"}] * 6}
    one = {"passed": True, "issues": [{"stage": "compose", "issue": "x", "severity": "minor"}] * 5}
    runner = FakeRunner({"qa": [[FakeStep("submit_result", two), FakeStep("submit_result", one)]]})
    out = qa.run_qa(context(project, cfg, runner), 1, plan)  # no ValidationError after acceptance
    assert "at most 5 issues" in runner.results[0][0].text and len(out.issues) == 30
    assert sum(i.stage == "director" for i in out.issues) == 25  # 29 automatic issues cut to leave 5 slots
    assert out.passed is False  # the automatic majors that were cut still block the pass


def _mk(p):
    p.mkdir(parents=True, exist_ok=True)
    return p


def test_a_validation_error_in_stage_code_is_a_stage_failure(tmp_path):
    import pytest
    from agentfix import context, copy_template, template
    from pydantic import ValidationError

    from editz.agents.checkpoints import ScriptedConsole
    from editz.agents.orchestrator import Pipeline, StageFailed
    from editz.agents.runner import FakeRunner

    project, cfg = copy_template(template(_mk(tmp_path / "t")), _mk(tmp_path / "r"))
    pipe = Pipeline(context(project, cfg, FakeRunner({})), ScriptedConsole([]))

    def boom():
        QAOutput(passed=False)

    with pytest.raises(StageFailed, match="passed is false") as e:
        pipe.step("qa", 1, boom)
    assert isinstance(e.value.__cause__, ValidationError)


def test_static_issues_without_beats_do_not_crash():
    report = {"beats": {"ok": False, "cuts": [{"t": 2.0, "beat": None, "off_frames": None}]}, "fits": {},
              "music": {}, "captions": []}
    assert len(qa.static_issues(report)) == 1


def test_qa_flags_graphics_outside_the_safe_zone_or_over_text():
    report = {"beats": {"ok": True, "cuts": []}, "fits": {}, "music": {}, "captions": [],
              "graphics": [{"template": "callout", "start_s": 1.0, "box": [0, 0, 10, 10], "inside_safe_zone": False,
                            "text_overlap": 0.0},
                           {"template": "sticker", "start_s": 2.0, "box": [5, 5, 9, 9], "inside_safe_zone": True,
                            "text_overlap": 0.5}]}
    issues = qa.static_issues(report)
    assert [(i.stage, i.severity, i.time_s) for i in issues] == [("director", "major", 1.0), ("director", "minor", 2.0)]
    assert "safe zone" in issues[0].issue and "overlaps text" in issues[1].issue
    assert all(i.aspect == "16:9" for i in qa.static_issues(report, "16:9"))


def test_qa_reports_black_frames_from_compose():
    base = {"beats": {"ok": True, "cuts": []}, "fits": {}, "music": {}, "captions": []}
    edge = qa.static_issues({**base, "black": {"ok": False, "black": [], "edge_hits": 3, "summary": "3 edges"}})
    frame = qa.static_issues({**base, "black": {"ok": False, "black": [[1.0, 1.1]], "edge_hits": 0, "summary": "x"}})
    assert [(i.stage, i.severity) for i in edge] == [("director", "major")] and frame[0].stage == "compose"
    assert "covers the lens" in edge[0].issue
    assert qa.static_issues({**base, "black": {"ok": True}}) == []
