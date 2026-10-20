"""Pipeline integration keeps authored assets editable and approved usage auditable."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from media import SID, new_project
from reelfix import camera_dict, plan_dict, write_reel
from test_store import sample

from editz.agents import colorist, crafter, orchestrator, qa
from editz.agents.checkpoints import Decision, ScriptedConsole
from editz.agents.context import RunContext, RunOptions
from editz.agents.library_tools import library_for
from editz.agents.orchestrator import Pipeline
from editz.agents.schemas import QAOutput
from editz.assetlib.plan import AssetUse
from editz.config import Config
from editz.edit import EditError, ReelPlan
from editz.fsutil import write_json
from editz.reel import plan_path, reel_dir
from editz.status import stage


@pytest.fixture
def pipeline(tmp_path):
    project = new_project(tmp_path)
    write_reel(project, plan_dict([{"id": "a", "source": SID, "in_s": 0., "out_s": 6.}]),
               camera_dict({"a": [{"t": 0., "yaw": 0., "pitch": 0., "fov": 80.}]}))
    cfg = Config()
    cfg.paths.library_dir = tmp_path / "library"
    return Pipeline(RunContext.create(project, cfg, RunOptions(auto=True), None), ScriptedConsole([]))


def publish_filter(pipeline, name="test-filter"):
    return library_for(pipeline.ctx).publish(*sample(name=name, kind="filter"))


def attach_filter(pipeline, ref):
    plan = pipeline.plan(1)
    pipeline.save_plan(plan.model_copy(update={"filters": [AssetUse(ref=ref)]}))


def test_director_redo_crafts_before_checkpoint(pipeline, monkeypatch):
    events = []
    monkeypatch.setattr(pipeline, "direct", lambda *a: events.append("director"))
    monkeypatch.setattr(pipeline, "craft", lambda *a: events.append("crafter"), raising=False)
    monkeypatch.setattr(pipeline, "checkpoint1", lambda *a: events.append("checkpoint"))
    pipeline.redo_director(1, "change pacing")
    assert events == ["director", "crafter", "checkpoint"]


@pytest.mark.parametrize("changed", [False, True])
def test_resume_always_crafts_and_rechecks_changed_outcome(pipeline, monkeypatch, changed):
    events = []
    for name in ("probe", "telemetry", "proxy", "candidates"):
        setattr(pipeline.engines, name, lambda *a: False)
    monkeypatch.setattr(orchestrator, "load_candidates", lambda *a: object())
    monkeypatch.setattr(orchestrator.scout, "is_current", lambda *a: True)
    monkeypatch.setattr(orchestrator.scout, "load_scout", lambda *a: object())
    monkeypatch.setattr(pipeline, "ok", lambda *a: True)
    monkeypatch.setattr(pipeline, "craft",
                        lambda *a: events.append("crafter") or ({1} if changed else set()), raising=False)
    monkeypatch.setattr(pipeline, "checkpoint1", lambda *a: events.append("checkpoint"))
    monkeypatch.setattr(pipeline, "reel", lambda *a, **kw: events.append(("reel", kw["rerun"])))
    assert pipeline.run() == [1]
    assert events == ["crafter", *(["checkpoint"] if changed else []), ("reel", changed)]


def test_checkpoint_feedback_crafts_new_plan_before_approval(pipeline, monkeypatch):
    pipeline.opts.auto = False
    answers = iter([Decision("feedback", "more momentum"), Decision("approve")])
    pipeline.decider = SimpleNamespace(checkpoint1=lambda *a: next(answers))
    events = []
    monkeypatch.setattr(pipeline, "render_plans", lambda *a: Path("plan.html"))
    monkeypatch.setattr(pipeline, "recheck", lambda *a, **kw: [])
    monkeypatch.setattr(pipeline, "direct", lambda *a: events.append("director"))
    monkeypatch.setattr(pipeline, "craft", lambda *a: events.append("crafter"), raising=False)
    pipeline.checkpoint1([1])
    assert events == ["director", "crafter"]


def test_crafter_resolves_placeholders_without_rewriting_authored_plan(pipeline):
    asset = publish_filter(pipeline)
    plan = pipeline.plan(1).model_dump(mode="json")
    plan.update(filters=[{"ref": "new:night"}], asset_requests=[{
        "id": "night", "kind": "filter", "intent": "Keep the highlights warm.",
        "fallback_ref": asset.ref, "justification": "A new setting for this night scene.",
    }])
    pipeline.save_plan(type(pipeline.plan(1)).model_validate_json(json.dumps(plan)))
    before = plan_path(pipeline.project, 1).read_bytes()
    pipeline.opts.invent = "off"
    assert pipeline.craft([1]) == {1}
    assert pipeline.craft([1]) == set()
    resolved = pipeline.resolved_plan(1)
    assert resolved.filters[0].ref == asset.ref
    assert resolved.asset_requests == []
    assert plan_path(pipeline.project, 1).read_bytes() == before


def test_qa_receives_resolved_plan_without_rewriting_authored_file(pipeline, monkeypatch):
    asset = publish_filter(pipeline)
    attach_filter(pipeline, "test-filter@1")
    before = plan_path(pipeline.project, 1).read_bytes()
    seen = []
    monkeypatch.setattr(qa, "run_qa", lambda ctx, n, plan: seen.append(plan) or QAOutput(passed=True))
    pipeline.stage_qa(1, None)
    assert seen[0].filters[0].ref == asset.ref
    assert plan_path(pipeline.project, 1).read_bytes() == before


def test_colorist_choice_removes_only_managed_filters(pipeline, monkeypatch):
    original = AssetUse(ref="authored-filter@1")
    selected = AssetUse(ref="selected-filter@1")
    authored = pipeline.plan(1).model_copy(update={"filters": [original]})
    choices = {"warm": ("warm-look@1", [selected]), "clean": ("clean-look@1", [original])}
    monkeypatch.setattr(colorist, "selected_assets", lambda ctx, n, name: choices[name])
    first = pipeline.apply_colorist_assets(1, authored, "warm")
    assert first.look == "warm-look@1"
    assert first.filters == [original, selected]
    assert pipeline.apply_colorist_assets(1, first, "warm") == first
    second = pipeline.apply_colorist_assets(1, first, "clean")
    assert second.look == "clean-look@1"
    assert second.filters == [original]
    assert authored.filters == [original] and authored.look is None


def test_colorist_look_stage_applies_asset_selection(pipeline, monkeypatch):
    selected = AssetUse(ref="selected-filter@1")
    monkeypatch.setattr(colorist, "run_looks",
                        lambda ctx, n, plan, feedback: (plan.model_copy(update={"look": "warm"}), object()))
    monkeypatch.setattr(colorist, "selected_assets", lambda *a: ("warm-look@1", [selected]))
    pipeline.stage_colorist_look(1, None)
    assert pipeline.plan(1).look == "warm-look@1"
    assert pipeline.plan(1).filters == [selected]


@pytest.mark.parametrize("approved", [False, True])
def test_export_usage_requires_approval_and_is_idempotent(pipeline, approved):
    asset = publish_filter(pipeline)
    attach_filter(pipeline, "test-filter@1")
    pipeline.engines.export = lambda *a: {"dir": "/unused", "platforms": {}, "fingerprint": "1234abcd"}
    if approved:
        with stage(pipeline.project.root, "checkpoint-2", 1):
            pass
    pipeline.stage_export(1, None)
    pipeline.stage_export(1, None)
    path = pipeline.project.root / "library" / "uses.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
    assert len(rows) == int(approved)
    if approved:
        assert rows[0]["ref"] == asset.ref
        assert "1234abcd" in rows[0]["export_id"]
    assert library_for(pipeline.ctx).get(asset.ref).status == "unreviewed"


def test_checkpoint_approval_checks_resolved_plan_but_edits_save_authored(pipeline, monkeypatch):
    asset = publish_filter(pipeline)
    attach_filter(pipeline, "test-filter@1")
    seen = []
    checker = SimpleNamespace(one=lambda plan, n: (seen.append(plan) or plan, []))
    monkeypatch.setattr(orchestrator.director, "PlanChecker", lambda *a: checker)
    monkeypatch.setattr(orchestrator.director, "allowed_tracks", lambda *a: {})
    assert pipeline.recheck([1], save=False) == []
    assert seen[-1].filters[0].ref == asset.ref
    assert pipeline.recheck([1], save=True) == []
    assert pipeline.plan(1).filters[0].ref == "test-filter@1"


def test_compose_freshness_uses_resolved_plan_digest(pipeline, monkeypatch):
    from editz.assetlib.expand import expand_project
    from editz.compose import plan_digest

    publish_filter(pipeline)
    attach_filter(pipeline, "test-filter@1")
    resolved = expand_project(pipeline.project, 1, pipeline.cfg).plan
    draft = pipeline.project.root / "draft"
    draft.mkdir()
    (draft / "draft.mp4").write_bytes(b"media")
    monkeypatch.setattr(orchestrator, "load_draft", lambda *a: (draft, {"plan_digest": plan_digest(resolved)}))
    monkeypatch.setattr(orchestrator, "compose_current", lambda *a: True)
    with stage(pipeline.project.root, "compose", 1):
        pass
    assert pipeline.done(1, "compose") is True


def test_reframe_freshness_matches_native_push_and_sweep(pipeline, monkeypatch):
    from editz.edit import Effects

    plan = pipeline.plan(1)
    plan.clips[0].effects = Effects(push_in=.2)
    pipeline.save_plan(plan)
    inp = SimpleNamespace(clip=plan.clips[0])
    seen = []
    sweep = object()
    monkeypatch.setattr(orchestrator, "resolve_reel", lambda *a: [inp])
    monkeypatch.setattr(orchestrator, "clip_sweeps", lambda *a: {"a": sweep}, raising=False)
    monkeypatch.setattr(orchestrator, "load_reframed",
                        lambda *a: (Path("."), {"clips": {"a": {"fingerprint": "correct"}}}))
    def fingerprint(inp, path, cfg, size, *args):
        seen.append(args)
        return "correct"
    monkeypatch.setattr(orchestrator, "reframe_fingerprint", fingerprint)
    assert pipeline.reframes_current(1)
    assert seen == [(sweep, .2)]


def test_approved_export_counts_locked_deleted_asset(pipeline):
    from editz.assetlib.expand import expand_project

    asset = publish_filter(pipeline)
    attach_filter(pipeline, "test-filter@1")
    expand_project(pipeline.project, 1, pipeline.cfg)
    library_for(pipeline.ctx).rm(asset.ref)
    pipeline.engines.export = lambda *a: {"dir": "/unused", "platforms": {}, "fingerprint": "deleted123"}
    with stage(pipeline.project.root, "checkpoint-2", 1):
        pass
    pipeline.stage_export(1, None)
    row = json.loads((pipeline.project.root / "library" / "uses.jsonl").read_text())
    assert row["ref"] == asset.ref


def test_colorist_filter_limit_fails_without_replacing_authored_plan(pipeline, monkeypatch):
    authored = pipeline.plan(1).model_copy(update={"filters": [
        AssetUse(ref=f"authored-{name}@1") for name in ("one", "two", "three")]})
    monkeypatch.setattr(colorist, "selected_assets", lambda *a: ("look@1", [AssetUse(ref="extra@1")]))
    with pytest.raises(ValueError, match="at most 3"):
        pipeline.apply_colorist_assets(1, authored, "warm")
    assert len(authored.filters) == 3
    assert not (reel_dir(pipeline.project, 1) / "colorist-applied-assets.json").exists()


def test_colorist_asset_look_counts_as_current_without_legacy_catalog(pipeline, tmp_path):
    from test_migrate import checked, legacy_look
    from editz.assetlib.migrate import migrate

    legacy = tmp_path / "legacy"
    legacy_look(legacy)
    report = migrate(library_for(pipeline.ctx), legacy, validator=checked)
    ref = report.aliases["look:warm-film"]
    pipeline.save_plan(pipeline.plan(1).model_copy(update={"look": ref}))
    with stage(pipeline.project.root, "colorist-look", 1):
        pass
    assert pipeline.done(1, "colorist-look") is True


def test_checkpoint_rejection_recrafters_without_paid_director(pipeline, monkeypatch):
    from editz.agents import asset_checkpoints

    pipeline.opts.auto = False
    answers = iter([Decision("reject-asset", "rejected@1"), Decision("approve")])
    pipeline.decider = SimpleNamespace(checkpoint1=lambda *a: next(answers))
    events = []
    monkeypatch.setattr(asset_checkpoints, "reject_asset", lambda *a: events.append("reject") or "crafter")
    monkeypatch.setattr(pipeline, "render_plans", lambda *a: Path("plan.html"))
    monkeypatch.setattr(pipeline, "recheck", lambda *a, **kw: [])
    monkeypatch.setattr(pipeline, "craft", lambda *a: events.append("crafter"))
    monkeypatch.setattr(pipeline, "direct", lambda *a: events.append("director"))
    pipeline.checkpoint1([1])
    assert events == ["reject", "crafter"]


@pytest.mark.parametrize("target", ["crafter", "colorist-look", "director"])
def test_draft_rejection_returns_to_required_stage(pipeline, monkeypatch, target):
    from editz.agents import asset_checkpoints

    pipeline.opts.auto = False
    pipeline.decider = SimpleNamespace(checkpoint2=lambda *a: Decision("reject-asset", "rejected@1"))
    monkeypatch.setattr(asset_checkpoints, "reject_asset", lambda *a: target)
    monkeypatch.setattr(pipeline, "render_draft", lambda *a: Path("draft.html"))
    monkeypatch.setattr(colorist, "load_grade", lambda *a: SimpleNamespace(looks=[]))
    events = []
    monkeypatch.setattr(pipeline, "craft", lambda *a: events.append("crafter"))
    monkeypatch.setattr(pipeline, "checkpoint1", lambda *a: events.append("checkpoint"))
    jump = pipeline.stage_checkpoint_2(1, None)
    assert jump[0] == ("reframe" if target == "crafter" else target)
    assert events == (["crafter", "checkpoint"] if target == "crafter" else [])


def test_interactive_decider_receives_asset_context(pipeline):
    decider = SimpleNamespace(asset_context=None)
    Pipeline(pipeline.ctx, pipeline.console, decider=decider)
    assert decider.asset_context is pipeline.ctx


def test_plan_review_includes_asset_summary(pipeline, monkeypatch):
    from editz.agents import asset_checkpoints

    summary = {"assets": [], "authoring_cost_usd": .25}
    seen = []
    monkeypatch.setattr(pipeline, "plan_section", lambda *a: "plan")
    monkeypatch.setattr(asset_checkpoints, "assets_summary", lambda *a: summary)
    monkeypatch.setattr(orchestrator, "plan_page",
                        lambda *a, **kw: seen.append(kw) or Path("plan.html"))
    pipeline.render_plans([1])
    assert seen == [{"asset_summary": summary}]


def test_forced_look_removes_previous_colorist_additions(pipeline, monkeypatch):
    authored = AssetUse(ref="authored-filter@1")
    managed = AssetUse(ref="selected-filter@1")
    pipeline.save_plan(pipeline.plan(1).model_copy(update={"filters": [authored]}))
    monkeypatch.setattr(colorist, "selected_assets", lambda *a: ("warm-look@1", [managed]))
    pipeline.save_plan(pipeline.apply_colorist_assets(1, pipeline.plan(1), "warm"))
    pipeline.opts.look = "clean"
    monkeypatch.setattr(colorist, "selected_assets", lambda *a: (None, []))
    monkeypatch.setattr(colorist, "use_library_look",
                        lambda ctx, n, plan, name: plan.model_copy(update={"look": name}))
    pipeline.stage_colorist_look(1, None)
    assert pipeline.plan(1).look == "clean"
    assert pipeline.plan(1).filters == [authored]


def test_restart_reopens_plan_review_after_interrupted_asset_rejection(pipeline, monkeypatch):
    events = []
    for name in ("probe", "telemetry", "proxy", "candidates"):
        setattr(pipeline.engines, name, lambda *a: False)
    monkeypatch.setattr(orchestrator, "load_candidates", lambda *a: object())
    monkeypatch.setattr(orchestrator.scout, "is_current", lambda *a: True)
    monkeypatch.setattr(orchestrator.scout, "load_scout", lambda *a: object())
    monkeypatch.setattr(pipeline, "ok", lambda *a: True)
    monkeypatch.setattr(pipeline, "craft", lambda *a: set())
    monkeypatch.setattr(pipeline, "checkpoint1", lambda *a: events.append("checkpoint"))
    monkeypatch.setattr(pipeline, "reel", lambda *a, **kw: events.append(("reel", kw["rerun"])))
    pipeline.revisions.remember("1:asset-review", "Owner rejected an asset.")
    assert pipeline.run() == [1]
    assert events == ["checkpoint", ("reel", True)]


def test_asset_rejection_rerenders_without_repeating_colorist_base(pipeline, monkeypatch):
    from editz.agents import asset_checkpoints

    pipeline.opts.auto = False
    decisions = iter([Decision("reject-asset", "rejected@1"), Decision("approve")])
    pipeline.decider = SimpleNamespace(checkpoint2=lambda *a: next(decisions))
    monkeypatch.setattr(asset_checkpoints, "reject_asset", lambda *a: "crafter")
    monkeypatch.setattr(pipeline, "render_draft", lambda *a: Path("draft.html"))
    monkeypatch.setattr(colorist, "load_grade", lambda *a: SimpleNamespace(looks=[]))
    monkeypatch.setattr(pipeline, "craft", lambda *a: None)
    monkeypatch.setattr(pipeline, "checkpoint1", lambda *a: None)
    monkeypatch.setattr(pipeline, "done", lambda n, name: name != "checkpoint-2")
    events = []
    for name in orchestrator.REEL_STAGES:
        if name != "checkpoint-2":
            monkeypatch.setattr(pipeline, "stage_" + name.replace("-", "_"),
                                lambda *a, name=name: events.append(name))
    pipeline.reel(1)
    assert events == ["reframe", "colorist-look", "compose", "qa", "export"]


@pytest.mark.parametrize("fallback_valid", [True, False])
def test_incompatible_crafter_output_falls_back_once(pipeline, monkeypatch, fallback_valid):
    preferred = publish_filter(pipeline, "preferred-filter")
    fallback = publish_filter(pipeline, "fallback-filter")
    data = pipeline.plan(1).model_dump(mode="json")
    data.update(filters=[{"ref": "new:night"}], asset_requests=[{
        "id": "night", "kind": "filter", "intent": "Keep the highlights warm.",
        "fallback_ref": fallback.ref, "justification": "A new setting for this night scene.",
    }])
    plan = ReelPlan.model_validate_json(json.dumps(data))
    pipeline.save_plan(plan)
    authored = plan_path(pipeline.project, 1).read_bytes()
    calls = []
    def authored_output(ctx, plans):
        calls.append("crafter")
        write_json(reel_dir(ctx.project, 1) / "asset-outcomes.json", {
            "version": 1, "request_key": crafter.request_key(plan), "outcomes": {"night": preferred.ref},
            "details": [{"request_id": "night", "status": "published", "ref": preferred.ref}],
        })
        return {1: {"night": preferred.ref}}
    monkeypatch.setattr(crafter, "run_crafter", authored_output)
    checked = []
    def check(plan):
        checked.append(plan.filters[0].ref)
        if plan.filters[0].ref == preferred.ref or not fallback_valid:
            raise EditError("filter placement exceeds whole-reel cost cap")
    monkeypatch.setattr(pipeline, "check_asset_compatibility", check, raising=False)
    if fallback_valid:
        assert pipeline.craft([1]) == {1}
    else:
        with pytest.raises(orchestrator.StageFailed, match="whole-reel cost"):
            pipeline.craft([1])
    assert calls == ["crafter"]
    assert checked == [preferred.ref, fallback.ref]
    saved = json.loads((reel_dir(pipeline.project, 1) / "asset-outcomes.json").read_text())
    assert saved["outcomes"] == {"night": fallback.ref}
    assert saved["details"][0]["status"] == "fallback"
    assert "whole-reel cost" in saved["details"][0]["reason"]
    assert plan_path(pipeline.project, 1).read_bytes() == authored


def test_invalid_direct_ref_cannot_invoke_crafter_fallback(pipeline, monkeypatch):
    attach_filter(pipeline, "missing-filter@1")
    monkeypatch.setattr(crafter, "fallback_outcomes",
                        lambda *a, **kw: pytest.fail("a direct reference must fail explicitly"))
    with pytest.raises(orchestrator.StageFailed, match="missing-filter"):
        pipeline.craft([1])


def test_compatibility_uses_actual_reel_asset_checks(pipeline, monkeypatch):
    seen = []
    info = object()
    plan = pipeline.plan(1)
    monkeypatch.setattr(orchestrator.director, "allowed_tracks", lambda *a: {"click": Path("click.wav")})
    monkeypatch.setattr(orchestrator.director, "beats_for", lambda *a, **kw: info)
    monkeypatch.setattr(orchestrator.director, "check_assets",
                        lambda ctx, plan, beats: seen.append((plan, beats)) or ["span violates asset frame constraints"])
    with pytest.raises(EditError, match="frame constraints"):
        pipeline.check_asset_compatibility(plan)
    assert seen == [(plan, info)]


def test_intentionally_neutral_colorist_result_is_current(pipeline, monkeypatch):
    monkeypatch.setattr(colorist, "selected_assets", lambda *a: (None, []))
    monkeypatch.setattr(colorist, "selection_complete", lambda ctx, n, name: name is None)
    neutral = pipeline.apply_colorist_assets(1, pipeline.plan(1), None)
    assert neutral.look is None
    pipeline.save_plan(neutral)
    with stage(pipeline.project.root, "colorist-look", 1):
        pass
    assert pipeline.done(1, "colorist-look") is True


def test_numeric_fixture_is_limited_to_legacy_agent_harness_modules():
    import agentfix

    module = SimpleNamespace(template=agentfix.template)
    assert agentfix.uses_numeric_fixture(module, Path("tests/test_agents_e2e.py"))
    for path in ("tests/library/test_colorist_assets.py", "tests/gates/test_validation.py",
                 "tests/test_agents_live.py", "tests/test_compose.py"):
        assert not agentfix.uses_numeric_fixture(module, Path(path))
    assert not agentfix.uses_numeric_fixture(SimpleNamespace(), Path("tests/test_agents_e2e.py"))


def test_numeric_fixture_retains_g10_and_copies_existing_media(tmp_path):
    import agentfix

    root = tmp_path / "project"
    still = root / "reels/1/looks/0-warm-test.png"
    video = root / "reels/1/reframe/gen-1/a.mp4"
    for path, raw in ((still, b"real-graded-still"), (video, b"real-reframed-video")):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    workdir = root / "authoring/session/.validate-test"
    workdir.mkdir(parents=True)
    manifest = SimpleNamespace(kind="look", name="warm-test", content_sha256="a" * 64,
                               provenance=SimpleNamespace(agent="colorist", run="run-x/colorist-baseline/y"))
    calls = []
    real = lambda *a, **kw: calls.append(a) or {"real": True}
    report = agentfix.fixture_numeric_validation(manifest, {}, workdir, real=real)
    assert report["content_sha256"] == manifest.content_sha256
    assert all(report["gates"][f"G{i}"]["passed"] for i in range(10))
    assert report["gates"]["G10"] == {"passed": False, "status": "pending"}
    assert Path(report["preview"]["still"]).read_bytes() == still.read_bytes()
    assert Path(report["preview"]["video"]).read_bytes() == video.read_bytes()
    assert calls == []
    manifest.kind = "filter"
    assert agentfix.fixture_numeric_validation(manifest, {}, workdir, real=real) == {"real": True}
    assert len(calls) == 1
