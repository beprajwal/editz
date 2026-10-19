"""Multi-format QA and resume: the reviewer's regressions (P5-QA-CAP, P5-QA-ASPECT, P5-RENDER-SIZE, the safe-zone
advisory) and the resume cases on real tiny renders."""
from pathlib import Path
from types import SimpleNamespace

import pytest
from media import SID, new_project
from reelfix import camera_dict, plan_dict, write_reel

from editz.agents import qa
from editz.agents.checkpoints import ScriptedConsole
from editz.agents.context import RunContext, RunOptions
from editz.agents.orchestrator import Pipeline
from editz.agents.schemas import QAIssue, QAOutput
from editz.compose import compose_base, load_draft, plan_digest
from editz.config import Config, OutputConfig
from editz.edit import load_camera, load_plan
from editz.export import entry_fingerprint, video_filter
from editz.fsutil import write_json
from editz.project import Project
from editz.reel import ClipInput
from editz.reframe import fingerprint, reframe_base
from editz.status import stage


def test_secondary_platform_duration_failure_prevents_qa_pass(tmp_path, monkeypatch):
    """150 s is valid for existing 9:16 reels, but an added 4:5 feed output allows only 140 s."""
    reports = {
        fmt: {"duration_s": 150.0, "fps": 30, "size": [216, 384 if fmt == "9:16" else 270],
              "fingerprint": fmt, "clips": [], "captions": [], "beats": {"ok": True, "cuts": []},
              "fits": {name: fits}, "music": {}}
        for fmt, name, fits in [("9:16", "reels", True), ("4:5", "feed", False)]
    }
    monkeypatch.setattr(qa, "load_draft", lambda p, n, fmt: (tmp_path, reports[fmt]))
    monkeypatch.setattr(qa, "sample_video", lambda *a: [(i, tmp_path / f"{i}.png") for i in range(3)])
    cfg = Config()
    assert cfg.platforms["feed"].max_duration_s == 140
    plan = SimpleNamespace(aspect="9:16", outputs=lambda: ["9:16", "4:5"], clips=[], cues=[], look=None,
                           music=SimpleNamespace(model_dump=lambda **kw: {}))
    ctx = SimpleNamespace(project=Project(tmp_path, None), cfg=cfg, agent=lambda _: cfg.agents.qa,
                          request=lambda *a, **kw: None, bound=lambda *a, **kw: (None, None), call=lambda _: QAOutput(passed=True, issues=[]))
    result = qa.run_qa(ctx, 1, plan)
    assert not result.passed, f"QA accepted secondary-format report with fits.feed=False: {result}"
    assert any(i.stage == "director" and i.aspect == "4:5" and "feed" in i.issue for i in result.issues)


def make_pipeline(tmp_path, cfg):
    project = new_project(tmp_path)
    write_reel(project, plan_dict([{"id": "a", "source": SID, "frames": [0, 60]}], formats=["16:9"]),
               camera_dict({"a": [{"t": 0.0, "yaw": 0.0, "pitch": 0.0, "fov": 80.0}]}))
    ctx = RunContext.create(project, cfg, RunOptions(auto=True, aspects=["9:16", "16:9"]), None)
    return Pipeline(ctx, ScriptedConsole([]))


def test_qa_sendback_preserves_structured_aspect(tmp_path, monkeypatch):
    p = make_pipeline(tmp_path, Config())
    result = QAOutput(passed=False, issues=[QAIssue(stage="cameraman", aspect="16:9", clip="a",
                                                   issue="the rider is clipped on the right")])
    monkeypatch.setattr(qa, "run_qa", lambda *a: result)
    target, text = p.stage_qa(1, None)
    assert target == "cameraman"
    assert "16:9" in text, f"Format lost before Cameraman receives feedback: {text!r}"


def generation(base, meta_name, meta, media_name):
    gen = base / "gen-1"
    gen.mkdir(parents=True)
    write_json(gen / meta_name, meta)
    (gen / media_name).write_bytes(b"nonempty synthetic media marker")
    write_json(base / "current.json", {"generation": "gen-1"})


def test_secondary_output_size_change_invalidates_render_and_qa(tmp_path):
    old_cfg = Config(output=OutputConfig(sizes={"9:16": "216x384", "16:9": "384x216"}))
    new_cfg = Config(output=OutputConfig(sizes={"9:16": "216x384", "16:9": "768x432"}))
    p = make_pipeline(tmp_path, new_cfg)
    plan = load_plan(p.project.root / "reels/1/plan.json")
    camera = load_camera(p.project.root / "reels/1/camera.json")
    inp = ClipInput(plan.clips[0], "00000000000000aa", "video", 10.0, 0, 60, (),
                    tmp_path / "stitched.mp4", 0, {}, "same-source-stamp")
    reports = {}
    for fmt in plan.outputs():
        w, h = old_cfg.output.size(fmt)
        old_fp = fingerprint(inp, camera.clips["a"], old_cfg.reframe, (w, h))
        generation(reframe_base(p.project, 1, fmt), "meta.json",
                   {"width": w, "height": h, "clips": {"a": {"file": "a.mp4", "fingerprint": old_fp}}},
                   "a.mp4")
        reports[fmt] = {"fingerprint": "old-draft-" + fmt, "plan_digest": plan_digest(plan),
                        "size": [w, h], "duration_s": 6.0, "music": {"track_id": "click", "start_s": 0.0}}
        generation(compose_base(p.project, 1, fmt), "compose.json", reports[fmt], "draft.mp4")
    write_json(p.project.root / "reels/1/qa.json", {"passed": True, "issues": [], "notes": "",
               "drafts": {fmt: report["fingerprint"] for fmt, report in reports.items()}})
    for name in ("reframe", "compose", "qa"):
        with stage(p.project.root, name, 1):
            pass
    # The export sees the new target size, while its source draft remains the old 384x216 one.
    assert entry_fingerprint(old_cfg, "youtube", "16:9", reports["16:9"]) != entry_fingerprint(
        new_cfg, "youtube", "16:9", reports["16:9"])
    assert fingerprint(inp, camera.clips["a"], new_cfg.reframe, new_cfg.output.size("16:9")) != fingerprint(
        inp, camera.clips["a"], old_cfg.reframe, old_cfg.output.size("16:9"))
    assert "scale=768:432" in video_filter((384, 216), 30, new_cfg.platforms["youtube"], (768, 432))
    actual = {name: p.done(1, name) for name in ("reframe", "compose", "qa")}
    # Invalidating reframe is sufficient: reel() then runs the dependent stages. The current code skips all 3.
    assert actual["reframe"] is False, actual


# ---- P5-RENDER-SIZE on a real (tiny) render: resuming after one format's size changed --------------------------


def _resume(tmp_path, monkeypatch, formats, sizes):
    """Pipeline.reel on an already drafted reel (stitch/agent stages count as done), with compose recorded."""
    from test_export_formats import _drafted

    from editz.compose import run_compose_all
    project, cfg = _drafted(tmp_path, formats)
    opts = RunOptions(auto=True, aspects=["9:16", *formats])
    first = Pipeline(RunContext.create(project, cfg, opts, None), ScriptedConsole([]))
    for name in ("reframe", "compose", "qa", "checkpoint-2", "export"):
        with stage(project.root, name, 1):
            pass
    write_json(qa.qa_path(first.ctx, 1), {"passed": True, "issues": [], "notes": "", "drafts": {
        fmt: load_draft(project, 1, fmt)[1]["fingerprint"] for fmt in opts.aspects}})
    from editz.export import run_export
    run_export(project, 1, cfg)
    drafts = {fmt: load_draft(project, 1, fmt)[0] for fmt in opts.aspects}
    now = cfg.model_copy(update={"output": OutputConfig(sizes=sizes)}) if sizes else cfg
    pipeline = Pipeline(RunContext.create(project, now, opts, None), ScriptedConsole([]))
    checks = pipeline.done
    monkeypatch.setattr(pipeline, "done", lambda n, name: checks(n, name) if name in {
        "reframe", "compose", "qa", "export"} else True)
    invoked = []

    def compose(p, n, c, mode, replace):
        invoked.append("compose")
        return run_compose_all(p, n, c, mode=mode, replace_text=replace)

    pipeline.engines.compose = compose
    monkeypatch.setattr(pipeline, "stage_qa", lambda n, feedback: invoked.append("qa"))
    monkeypatch.setattr(pipeline, "stage_checkpoint_2", lambda n, feedback: None)
    pipeline.reel(1)
    return project, drafts, invoked


def test_secondary_resize_reuses_primary_but_recomposes_secondary(tmp_path, monkeypatch):
    from test_export_formats import SIZES
    project, drafts, invoked = _resume(tmp_path, monkeypatch, ["16:9"], {**SIZES, "16:9": "768x432"})
    assert invoked == ["compose", "qa"]
    assert load_draft(project, 1, "16:9")[1]["size"] == [768, 432]
    assert load_draft(project, 1, "9:16")[0] == drafts["9:16"]  # the main format's draft is reused


def test_an_unchanged_reel_runs_nothing_again(tmp_path, monkeypatch):
    _, _, invoked = _resume(tmp_path, monkeypatch, ["16:9"], None)
    assert invoked == []


def test_only_the_resized_one_of_two_extra_formats_is_redone(tmp_path, monkeypatch):
    from test_export_formats import SIZES
    project, drafts, invoked = _resume(tmp_path, monkeypatch, ["16:9", "4:5"], {**SIZES, "4:5": "432x540"})
    assert invoked == ["compose", "qa"]
    assert load_draft(project, 1, "4:5")[1]["size"] == [432, 540]
    assert {f: load_draft(project, 1, f)[0] for f in ("9:16", "16:9")} == {f: drafts[f] for f in ("9:16", "16:9")}


# ---- one fingerprint for compose and for resume (advisory: a changed safe zone after a captioned draft) -------


@pytest.mark.libass
@pytest.mark.parametrize("change", ["zone", "fonts", "placement", "none"])
def test_resume_redoes_compose_exactly_when_compose_would(tmp_path, monkeypatch, change):
    """A resumed run asks compose's own fingerprint (compose.compose_current): a new 16:9 safe zone moves the
    caption inside it, a font catalog or [placement] change recomposes, and an unchanged config reuses all."""
    from fontfix import make_font
    from test_compose_formats import _libass, cfg_for, reel

    from editz.compose import run_compose_all
    from editz.fonts import add_font
    from editz.platforms import safe_rect, safe_zone_for
    from editz.reframe import run_reframe_all
    binary = _libass()
    if binary is None:
        pytest.skip("requires real libass for captioned-media verification")
    root = tmp_path / "fonts"
    add_font(root, make_font(tmp_path / "B.ttf", family="Test Body", advance=500), ["calm"], ["body"])
    cfg = cfg_for(tmp_path)
    cfg.text.ffmpeg = Path(binary)
    cfg.placement.mode = "bottom"
    project = reel(tmp_path, ["16:9"], cues=[{"role": "caption", "text": "WATCH THIS", "start_s": 0.0, "end_s": 4.0}],
                   fonts={"display": "Test Body", "body": "Test Body"}, styles={"caption": {"font": "body", "size": 100}})
    run_reframe_all(project, 1, cfg)
    first = run_compose_all(project, 1, cfg)
    for name in ("reframe", "compose", "qa"):
        with stage(project.root, name, 1):
            pass
    write_json(project.root / "reels/1/qa.json", {"passed": True, "issues": [], "notes": "", "drafts": {
        fmt: report["fingerprint"] for fmt, report in first.items()}})
    changed = cfg.model_copy(deep=True)
    if change == "zone":
        changed.platforms["youtube"].safe_zone.bottom = 0.4
        rect = safe_rect(safe_zone_for(changed, ["youtube"], "16:9"), *changed.output.size("16:9"))
        assert not rect.contains(*first["16:9"]["captions"][0]["box"])  # the old box breaks the new zone
    elif change == "fonts":
        add_font(root, make_font(tmp_path / "X.ttf", family="Test Extra", advance=450), ["calm"], ["body"])
    elif change == "placement":
        changed.placement.rows = 5
    pipeline = Pipeline(RunContext.create(project, changed, RunOptions(auto=True, aspects=["9:16", "16:9"]), None),
                        ScriptedConsole([]))
    checks = pipeline.done
    monkeypatch.setattr(pipeline, "done", lambda n, name: checks(n, name) if name in {
        "reframe", "compose", "qa", "export"} else True)
    invoked = []

    def compose(p, n, c, mode, replace):
        invoked.append("compose")
        return run_compose_all(p, n, c, mode=mode, replace_text=replace)

    pipeline.engines.compose = compose
    monkeypatch.setattr(pipeline, "stage_qa", lambda n, feedback: invoked.append("qa"))
    monkeypatch.setattr(pipeline, "stage_checkpoint_2", lambda n, feedback: None)
    pipeline.reel(1)
    resumed = load_draft(project, 1, "16:9")[1]
    if change == "none":
        assert invoked == [] and resumed["fingerprint"] == first["16:9"]["fingerprint"]
        return
    assert invoked == ["compose", "qa"]
    again = run_compose_all(project, 1, changed)
    assert all(r.get("cached") for r in again.values())  # the resumed drafts are what compose makes now
    if change == "zone":
        assert rect.contains(*resumed["captions"][0]["box"])
        assert load_draft(project, 1, "9:16")[1]["fingerprint"] == first["9:16"]["fingerprint"]  # 9:16 untouched
