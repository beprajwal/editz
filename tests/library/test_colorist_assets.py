"""Colorist controller replay, quota separation, and real gated publication."""
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from editz.agents import colorist
from editz.agents.context import RunContext, RunOptions
from editz.agents.runner import ImageBudget
from editz.agents.usage import Ledger
from editz.assetlib.store import LibraryError
from editz.config import Config, library_root, luts_root
from editz.edit import ReelPlan


def setup_context(tmp_path, monkeypatch, *, real=False):
    cfg = Config()
    cfg.paths.library_dir, cfg.paths.luts_dir = tmp_path/"shared", tmp_path/"luts"
    cfg.library.invent = cfg.library.invent_max = "off"
    cfg.library.authoring.preview_size = "64x96"
    cfg.library.authoring.max_preview_seconds = .2
    cfg.library.cost.effect_ms = cfg.library.cost.filter_ms = 1e6
    root = tmp_path/"project"
    run = root/"runs"/"test"
    run.mkdir(parents=True)
    ctx = RunContext(SimpleNamespace(root=root, name="project"), cfg, RunOptions(invent="off"),
                     None, Ledger(run/"usage.json", 10.), run)
    plan = ReelPlan.model_validate({"version": 1, "clips": [{"id": "a", "source": "source",
                                    "in_s": 0., "out_s": 1.}],
                                   "music": {"track": "none", "start_s": 0., "reason": "quiet"}})
    still = root/"still.png"
    still.write_bytes(b"immutable still fixture")
    monkeypatch.setattr(colorist, "look_stills", lambda *args: {"still-a": still})
    monkeypatch.setattr(colorist, "grade_preview", lambda src, out, **kwargs: out.write_bytes(b"preview"))
    if not real:
        from tests.library.test_authoring import measured
        monkeypatch.setattr("editz.fx.validation.validate_asset", measured)
    return ctx, plan


def proposals(**extra):
    return colorist.ColoristAssetOutput.model_validate({"options": [
        {"look": {"name": name, "colour": {"eq": {"brightness": value}}}, "reason": name}
        for name, value in (("cool", -.05), ("clean", 0.), ("warm", .05))], "recommended": 1, **extra})


def successful_review(*args, **kwargs):
    return {"passed": True, "status": "reviewed", "reason": "scripted test reviewer", "near_copy": None,
            "request_key": "fixture", "model": "test", "cost_usd": 0.}


def test_role_tools_are_shared_and_off_policy_cannot_draft_extras(tmp_path, monkeypatch):
    from editz.agents.library_tools import AUTHORING
    ctx, _ = setup_context(tmp_path, monkeypatch)
    bound = colorist.bind_look(ctx, ctx.tools(ImageBudget(8)), {"stills": {}, "names": [], "reel": 1})
    assert [tool.name for tool in bound.tools] == ["look_preview", *AUTHORING]
    assert bound.output is colorist.ColoristAssetOutput
    with pytest.raises(LibraryError, match="off"):
        bound.state.draft(kind="filter", engine="graph", name="extra", payload={})
    with pytest.raises(LibraryError, match="allowed"):
        bound.state.schema("effect", "graph")


def test_three_baselines_publish_even_off_and_resume_without_repaid_calls(tmp_path, monkeypatch):
    from editz.agents.library_tools import library_for
    ctx, plan = setup_context(tmp_path, monkeypatch)
    calls = []
    ctx.call = lambda req: calls.append(req) or proposals()
    reviews = []
    def review(*args, **kwargs):
        reviews.append(args[1].content_sha256)
        return successful_review()
    monkeypatch.setattr("editz.agents.asset_review.review_asset", review)
    first, grade = colorist.run_looks(ctx, 1, plan)
    second, repeated = colorist.run_looks(ctx, 1, plan)
    assert first == second and grade == repeated
    assert len(calls) == 1 and len(reviews) == 3
    assert first.look == "clean" and len(grade.looks) == 3
    assets = library_for(ctx).list(kind="look")
    assert len(assets) == 3
    for record in grade.looks:
        ref, filters = colorist.selected_assets(ctx, 1, record.name)
        assert library_for(ctx).get(ref).manifest.kind == "look"
        assert not filters
    assert ctx.cfg.library.invent_max == "off"
    assert library_root(ctx.cfg).is_relative_to(tmp_path)
    import hashlib
    from editz.assetlib.canonical import canonical_json
    prompt_hash = hashlib.sha256(canonical_json({
        "system": calls[0].system, "text": [block for block in calls[0].content if isinstance(block, str)]
    })).hexdigest()
    for asset in assets:
        assert asset.manifest.provenance.prompt_sha256 == prompt_hash
        assert "Propose three looks" in asset.manifest.provenance.request
        assert asset.manifest.provenance.runner is None  # this controller fixture calls no real runner


def test_pending_visual_qa_preserves_proposals_and_bakes(tmp_path, monkeypatch):
    from editz.agents.interactive import AwaitingAgent
    ctx, plan = setup_context(tmp_path, monkeypatch)
    calls, bakes = [], []
    ctx.call = lambda req: calls.append(req) or proposals()
    native = colorist.bake_look
    def bake(*args, **kwargs):
        bakes.append(args[1].name)
        return native(*args, **kwargs)
    monkeypatch.setattr(colorist, "bake_look", bake)
    attempts = []
    def review(*args, **kwargs):
        attempts.append(args[1].name)
        if len(attempts) == 1:
            raise AwaitingAgent({"agent": "qa", "stage": "asset-review"})
        return successful_review()
    monkeypatch.setattr("editz.agents.asset_review.review_asset", review)
    with pytest.raises(AwaitingAgent):
        colorist.run_looks(ctx, 1, plan)
    _, grade = colorist.run_looks(ctx, 1, plan)
    assert len(calls) == 1 and len(bakes) == 3 and len(grade.looks) == 3
    assert len(attempts) == 4


def test_qa_failure_preserves_legacy_workflow_and_records_diagnostics(tmp_path, monkeypatch):
    from editz.agents.library_tools import library_for
    ctx, plan = setup_context(tmp_path, monkeypatch)
    ctx.call = lambda req: proposals()
    monkeypatch.setattr("editz.agents.asset_review.review_asset", lambda *args, **kwargs:
                        {"passed": False, "status": "failed", "reason": "does not match description"})
    updated, grade = colorist.run_looks(ctx, 1, plan)
    assert updated.look == "clean" and len(grade.looks) == 3
    assert library_for(ctx).list() == []
    assert colorist.selected_assets(ctx, 1, "clean") == (None, [])
    states = [json.loads(path.read_text()) for path in colorist._controller_dir(ctx).glob("*.json")]
    assert any(any(row.get("publication", {}).get("status") == "rejected" for row in state.get("records", [])) for state in states)


def test_extra_filter_failure_falls_back_without_breaking_three_options(tmp_path, monkeypatch):
    ctx, plan = setup_context(tmp_path, monkeypatch)
    ctx.cfg.library.invent = ctx.cfg.library.invent_max = "low"
    ctx.opts.invent = "low"
    session = colorist._extra_session(ctx, "test", 1)
    made = session.draft(kind="filter", engine="graph", name="broken-filter", payload={"bad": "graph"})
    ctx.call = lambda req: proposals(filter_draft=made["draft_id"])
    monkeypatch.setattr("editz.agents.asset_review.review_asset", successful_review)
    updated, grade = colorist.run_looks(ctx, 1, plan)
    assert updated.look == "clean" and len(grade.looks) == 3
    assert colorist.selected_assets(ctx, 1, "clean")[1] == []


def test_baseline_publication_uses_real_g0_to_g9(tmp_path, monkeypatch):
    from editz.agents.library_tools import library_for
    ctx, plan = setup_context(tmp_path, monkeypatch, real=True)
    ctx.call = lambda req: proposals()
    monkeypatch.setattr("editz.agents.asset_review.review_asset", successful_review)
    colorist.run_looks(ctx, 1, plan)
    assets = library_for(ctx).list(kind="look")
    assert len(assets) == 3
    for item in assets:
        assert all(item.validation["gates"][f"G{i}"]["passed"] for i in range(11))
        assert item.validation["gates"]["G7"]["samples"][0]["first_sha256"]


def test_graph_look_adapter_and_duplicate_match_preserve_legacy_defaults(tmp_path):
    from tests.gates.test_validation import asset, rehash
    from tests.library.test_migrate import checked
    from editz.assetlib.migrate import resolved_look, find_duplicate_look
    from editz.assetlib.store import Library
    from editz.fx.render import bake_graph_look
    from editz.looks import Finish
    from editz.lut import parse_cube
    manifest, payload = asset("eq", {"brightness": .05}, kind="look")
    payload["look.cube"] = bake_graph_look(manifest, payload)
    manifest = rehash(manifest, payload)
    library = Library(tmp_path/"library")
    stored = library.publish(manifest, payload, checked(manifest, payload, tmp_path))
    resolved = resolved_look(stored)
    assert resolved.entry.look.finish == Finish()
    assert resolved.seed_name == manifest.name
    found = find_duplicate_look(library, parse_cube(payload["look.cube"].decode()), Finish(), 0.)
    assert found is not None and found[0].ref == stored.ref and found[1] == 0.


def test_prompt_digest_and_legacy_listing_are_frozen_across_agent_pause(tmp_path, monkeypatch):
    from editz.agents.interactive import AwaitingAgent
    from editz.agents.library_tools import library_for
    from tests.gates.test_validation import asset
    from tests.library.test_migrate import checked
    ctx, plan = setup_context(tmp_path, monkeypatch)
    keys = []
    def call(req):
        keys.append(req.key())
        if len(keys) == 1:
            raise AwaitingAgent({"agent": "colorist", "stage": "colorist-look"})
        return proposals()
    ctx.call = call
    monkeypatch.setattr("editz.agents.asset_review.review_asset", successful_review)
    with pytest.raises(AwaitingAgent):
        colorist.run_looks(ctx, 1, plan)
    manifest, payload = asset(kind="filter")
    library_for(ctx).publish(manifest, payload, checked(manifest, payload, tmp_path))
    colorist.run_looks(ctx, 1, plan)
    assert len(keys) == 2 and keys[0] == keys[1]


def test_successful_extra_filter_is_selected_and_uses_real_extra_quota(tmp_path, monkeypatch):
    from tests.library.test_authoring import graph
    ctx, plan = setup_context(tmp_path, monkeypatch)
    ctx.cfg.library.invent = ctx.cfg.library.invent_max = "low"
    ctx.opts.invent = "low"
    session = colorist._extra_session(ctx, "test", 1)
    draft = session.draft(kind="filter", engine="graph", name="extra-tone", payload=graph())
    ctx.call = lambda req: proposals(filter_draft=draft["draft_id"])
    monkeypatch.setattr("editz.agents.asset_review.review_asset", successful_review)
    colorist.run_looks(ctx, 1, plan)
    _, filters = colorist.selected_assets(ctx, 1, "clean")
    assert len(filters) == 1 and filters[0].ref.startswith("extra-tone@1#")
    assert colorist.selected_assets(ctx, 1, "warm")[1] == []
    second = session.draft(kind="filter", engine="graph", name="extra-two", payload=graph(.1))
    with pytest.raises(LibraryError, match="budget"):
        session.save(second["draft_id"])


def test_authoring_share_exhaustion_never_claims_global_budget_skip(tmp_path, monkeypatch):
    from editz.agents.crafter import AuthoringShareExceeded, AuthoringSpend
    from editz.agents.library_tools import library_for
    ctx, plan = setup_context(tmp_path, monkeypatch)
    ctx.call = lambda req: proposals()
    def spent(*args, **kwargs):
        raise AuthoringShareExceeded("authoring share spent")
    monkeypatch.setattr(AuthoringSpend, "run", spent)
    updated, grade = colorist.run_looks(ctx, 1, plan)
    assert updated.look == "clean" and len(grade.looks) == 3
    assert ctx.ledger.data.stopped is None and not library_for(ctx).list()
    snapshots = [json.loads(p.read_text()) for p in colorist._controller_dir(ctx).glob("*.json")]
    rows = next(state["records"] for state in snapshots if "records" in state)
    assert all(row["publication"]["status"] == "failed" for row in rows)
    assert all("share spent" in row["publication"]["reason"] for row in rows)


def test_technical_failure_never_calls_qa_or_breaks_legacy_grading(tmp_path, monkeypatch):
    from tests.library.test_authoring import measured
    ctx, plan = setup_context(tmp_path, monkeypatch)
    ctx.call = lambda req: proposals()
    def invalid(*args, **kwargs):
        report = measured(*args, **kwargs)
        report["gates"]["G4"] = {"passed": False, "reason": "clipping"}
        return report
    monkeypatch.setattr("editz.fx.validation.validate_asset", invalid)
    def no_qa(*args, **kwargs):
        raise AssertionError("technical failure must not reach G10")
    monkeypatch.setattr("editz.agents.asset_review.review_asset", no_qa)
    updated, grade = colorist.run_looks(ctx, 1, plan)
    assert updated.look == "clean" and len(grade.looks) == 3
    assert colorist.selected_assets(ctx, 1, "clean") == (None, [])


def test_custom_legacy_cube_is_not_replaced_by_a_rebaked_look(tmp_path, monkeypatch):
    from editz.library import publish
    from editz.looks import Look
    from editz.lut import identity_grid
    ctx, plan = setup_context(tmp_path, monkeypatch)
    for name in ("one", "two", "three"):
        publish(luts_root(ctx.cfg), Look(name=name), identity_grid(3).reshape(3, 3, 3, 3)*.8+.1, "null")
    ctx.call = lambda req: colorist.ColoristAssetOutput.model_validate(
        {"options": [{"library": name} for name in ("one", "two", "three")], "recommended": 0})
    monkeypatch.setattr("editz.agents.asset_review.review_asset", successful_review)
    updated, _ = colorist.run_looks(ctx, 1, plan)
    assert updated.look == "one"
    assert colorist.selected_assets(ctx, 1, "one") == (None, [])


def test_maximum_length_legacy_name_gets_a_bounded_unique_suffix():
    import subprocess
    import sys
    code = "from editz.agents.colorist import unique_name; n='a'*64; print(unique_name({n},n))"
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=2)
    assert result.returncode == 0
    assert result.stdout.strip() == "a"*62 + "-2"


def test_new_run_context_replays_semantic_colorist_snapshot(tmp_path, monkeypatch):
    from dataclasses import replace
    ctx, plan = setup_context(tmp_path, monkeypatch)
    ctx.call = lambda req: proposals()
    monkeypatch.setattr("editz.agents.asset_review.review_asset", successful_review)
    original, _ = colorist.run_looks(ctx, 1, plan)
    fresh_dir = ctx.project.root/"runs"/"resumed"
    fresh_dir.mkdir()
    fresh = replace(ctx, run_dir=fresh_dir, ledger=Ledger(fresh_dir/"usage.json", 10.))
    def no_call(req):
        raise AssertionError("completed semantic proposal must not be repaid")
    fresh.call = no_call
    replayed, _ = colorist.run_looks(fresh, 1, plan)
    assert replayed == original
    assert colorist.selected_assets(fresh, 1, "clean")[0]


def test_owner_rejection_invalidates_selection_without_repaying_proposals(tmp_path, monkeypatch):
    from editz.agents.library_tools import library_for
    ctx, plan = setup_context(tmp_path, monkeypatch)
    calls = []
    ctx.call = lambda req: calls.append(req) or proposals()
    monkeypatch.setattr("editz.agents.asset_review.review_asset", successful_review)
    colorist.run_looks(ctx, 1, plan)
    ref, _ = colorist.selected_assets(ctx, 1, "clean")
    library_for(ctx).review(ref, "rejected")
    colorist.invalidate_colorist_asset(ctx, 1, ref)
    updated, grade = colorist.run_looks(ctx, 1, plan)
    assert len(calls) == 1
    assert colorist.selected_assets(ctx, 1, "clean") == (None, [])
    assert updated.look == "cool" and grade.chosen == "cool"
    assert {look.name for look in grade.looks} == {"cool", "warm"}


def test_cached_budget_skip_uses_original_persisted_ledger_after_resume(tmp_path, monkeypatch):
    from dataclasses import replace
    from editz.assetlib.authoring import AuthoringSession
    from editz.agents.library_tools import library_for
    ctx, plan = setup_context(tmp_path, monkeypatch)
    ctx.call = lambda req: proposals()
    ctx.ledger.data.total_usd = 10.
    ctx.ledger.data.stopped = "budget spent"
    ctx.ledger._save()
    reviewed = []
    def qa(*args, **kwargs):
        reviewed.append(args[1].content_sha256)
        if len(reviewed) == 1:
            return {"passed": True, "status": "qa-skipped", "skipped": "budget",
                    "budget_exhausted": True, "reason": "actual global budget spent"}
        return successful_review()
    monkeypatch.setattr("editz.agents.asset_review.review_asset", qa)
    finalize = AuthoringSession.finalize
    crashes = []
    def crash(self, *args, **kwargs):
        if not crashes:
            crashes.append(True)
            raise RuntimeError("process died after saved QA result")
        return finalize(self, *args, **kwargs)
    monkeypatch.setattr(AuthoringSession, "finalize", crash)
    with pytest.raises(RuntimeError, match="process died"):
        colorist.run_looks(ctx, 1, plan)
    fresh_dir = ctx.project.root/"runs"/"fresh-budget"
    fresh_dir.mkdir()
    fresh = replace(ctx, run_dir=fresh_dir, ledger=Ledger(fresh_dir/"usage.json", 10.))
    fresh.call = lambda req: (_ for _ in ()).throw(AssertionError("proposal already accepted"))
    colorist.run_looks(fresh, 1, plan)
    assert len(reviewed) == 3
    assert fresh.ledger.data.stopped is None
    assert len(library_for(fresh).list()) == 3
    assert sum("qa-skipped" in item.validation["flags"] for item in library_for(fresh).list()) == 1


def test_accepted_submission_recovers_after_controller_crash_without_paid_retry(tmp_path, monkeypatch):
    ctx, plan = setup_context(tmp_path, monkeypatch)
    def crash(req):
        assert req.check(proposals()) == []
        raise RuntimeError("crash after accepted submission")
    ctx.call = crash
    monkeypatch.setattr("editz.agents.asset_review.review_asset", successful_review)
    with pytest.raises(RuntimeError, match="accepted submission"):
        colorist.run_looks(ctx, 1, plan)
    ctx.call = lambda req: (_ for _ in ()).throw(AssertionError("accepted output must recover without new call"))
    updated, grade = colorist.run_looks(ctx, 1, plan)
    assert updated.look == "clean" and len(grade.looks) == 3


def test_queued_extra_with_request_id_is_reviewed_without_reserving_twice(tmp_path, monkeypatch):
    from tests.library.test_authoring import graph
    ctx, plan = setup_context(tmp_path, monkeypatch)
    ctx.cfg.library.invent = ctx.cfg.library.invent_max = "low"
    ctx.opts.invent = "low"
    session = colorist._extra_session(ctx, "test", 1)
    draft = session.draft(kind="filter", engine="graph", name="queued-tone", payload=graph())
    assert session.save(draft["draft_id"], request_id="color-filter")["status"] == "pending_qa"
    ctx.call = lambda req: proposals(filter_draft=draft["draft_id"])
    monkeypatch.setattr("editz.agents.asset_review.review_asset", successful_review)
    colorist.run_looks(ctx, 1, plan)
    assert colorist.selected_assets(ctx, 1, "clean")[1][0].ref.startswith("queued-tone@1#")


def test_forced_shared_look_keeps_legacy_grade_shape_and_pinned_plan(tmp_path, monkeypatch):
    from editz.agents.library_tools import library_for
    from tests.gates.test_validation import asset, rehash
    from tests.library.test_migrate import checked
    from editz.fx.render import bake_graph_look
    ctx, plan = setup_context(tmp_path, monkeypatch)
    manifest, payload = asset(kind="look")
    payload["look.cube"] = bake_graph_look(manifest, payload)
    manifest = rehash(manifest, payload)
    item = library_for(ctx).publish(manifest, payload, checked(manifest, payload, tmp_path))
    chosen = colorist.use_library_look(ctx, 1, plan, item.ref)
    grade = colorist.load_grade(ctx, 1)
    assert chosen.look == item.ref
    assert grade.forced and grade.chosen == item.manifest.name
    assert colorist.selected_assets(ctx, 1, grade.chosen) == (item.ref, [])


def test_applying_previous_selection_does_not_change_colorist_request_identity(tmp_path, monkeypatch):
    from editz.assetlib.plan import AssetUse
    ctx, plan = setup_context(tmp_path, monkeypatch)
    calls = []
    ctx.call = lambda req: calls.append(req) or proposals()
    monkeypatch.setattr("editz.agents.asset_review.review_asset", successful_review)
    colorist.run_looks(ctx, 1, plan)
    ref, _ = colorist.selected_assets(ctx, 1, "clean")
    applied = plan.model_copy(update={"look": ref, "filters": [AssetUse(ref="test-filter@1#"+"a"*64)]})
    colorist.run_looks(ctx, 1, applied)
    assert len(calls) == 1


def test_mixed_colorist_call_reserves_share_and_survives_fresh_context(tmp_path, monkeypatch):
    from dataclasses import replace
    from editz.agents.crafter import AuthoringSpend
    from editz.agents.runner import FakeRunner, FakeStep
    from tests.library.test_authoring import graph
    ctx, plan = setup_context(tmp_path, monkeypatch)
    ctx.cfg.library.invent = ctx.cfg.library.invent_max = ctx.opts.invent = "low"
    ctx.cfg.library.budget.max_usd_share = .01
    runner = FakeRunner({"colorist": [[
        FakeStep("asset_draft", {"kind": "filter", "engine": "graph", "name": "mixed-tone", "payload": graph()}),
        FakeStep("submit_result", proposals().model_dump(mode="json")),
    ]]}, cost_usd=.03)
    ctx.runner = runner
    monkeypatch.setattr("editz.agents.asset_review.review_asset", successful_review)
    colorist.run_looks(ctx, 1, plan)
    spend = AuthoringSpend(ctx, ctx.authoring_scope_id)
    assert runner.calls[0].max_usd <= spend.limit
    remaining = spend.remaining()
    assert remaining == round(spend.limit - .03, 6)
    fresh_dir = ctx.project.root/"runs"/"mixed-resumed"
    fresh_dir.mkdir()
    fresh = replace(ctx, run_dir=fresh_dir, ledger=Ledger(fresh_dir/"usage.json", 10.))
    assert AuthoringSpend(fresh, fresh.authoring_scope_id).remaining() == remaining
    colorist.run_looks(fresh, 1, plan)
    assert len(runner.calls) == 1


def test_share_exhaustion_uses_baseline_only_binding_and_rejects_draft_submission(tmp_path, monkeypatch):
    from editz.agents.crafter import AuthoringSpend
    from editz.agents.library_tools import DISCOVERY
    ctx, plan = setup_context(tmp_path, monkeypatch)
    ctx.cfg.library.invent = ctx.cfg.library.invent_max = ctx.opts.invent = "low"
    monkeypatch.setattr(AuthoringSpend, "remaining", lambda self: 0.)
    seen = []
    def call(req):
        seen.append(req)
        assert [tool.name for tool in req.tools] == ["look_preview", *DISCOVERY]
        assert req.binding.kind == "colorist_look_baseline"
        assert req.check(proposals(filter_draft="d-"+"a"*32))
        return proposals()
    ctx.call = call
    monkeypatch.setattr("editz.agents.asset_review.review_asset", successful_review)
    updated, grade = colorist.run_looks(ctx, 1, plan)
    assert len(seen) == 1 and updated.look == "clean" and len(grade.looks) == 3


def test_mixed_call_suspension_keeps_cap_key_and_accepted_recovery(tmp_path, monkeypatch):
    from dataclasses import replace
    from editz.agents.crafter import AuthoringSpend
    from editz.agents.interactive import AwaitingAgent
    ctx, plan = setup_context(tmp_path, monkeypatch)
    ctx.cfg.library.invent = ctx.cfg.library.invent_max = ctx.opts.invent = "low"
    ctx.cfg.library.budget.max_usd_share = .01
    seen = []
    def waiting(req):
        seen.append((req.key(), req.max_usd, req.max_sessions))
        raise AwaitingAgent({"agent": "colorist", "stage": "colorist-look"})
    ctx.call = waiting
    with pytest.raises(AwaitingAgent):
        colorist.run_looks(ctx, 1, plan)
    assert seen[0][1] <= AuthoringSpend(ctx, ctx.authoring_scope_id).limit
    assert seen[0][2] == 1
    def submitted(req):
        assert (req.key(), req.max_usd, req.max_sessions) == seen[0]
        assert req.check(proposals()) == []
        raise KeyboardInterrupt("after accepted output before controller save")
    ctx.call = submitted
    with pytest.raises(KeyboardInterrupt):
        colorist.run_looks(ctx, 1, plan)
    fresh_dir = ctx.project.root/"runs"/"mixed-crashed"
    fresh_dir.mkdir()
    fresh = replace(ctx, run_dir=fresh_dir, ledger=Ledger(fresh_dir/"usage.json", 10.))
    fresh.call = lambda req: (_ for _ in ()).throw(AssertionError("accepted output was already paid"))
    monkeypatch.setattr("editz.agents.asset_review.review_asset", successful_review)
    assert colorist.run_looks(fresh, 1, plan)[0].look == "clean"


def test_rejecting_every_baseline_completes_with_neutral_without_repaid_calls(tmp_path, monkeypatch):
    from editz.agents.library_tools import library_for
    ctx, plan = setup_context(tmp_path, monkeypatch)
    calls = []
    ctx.call = lambda req: calls.append(req) or proposals()
    monkeypatch.setattr("editz.agents.asset_review.review_asset", successful_review)
    _, grade = colorist.run_looks(ctx, 1, plan)
    for record in grade.looks:
        ref, _ = colorist.selected_assets(ctx, 1, record.name)
        library_for(ctx).review(ref, "rejected")
        colorist.invalidate_colorist_asset(ctx, 1, ref)
    updated, neutral = colorist.run_looks(ctx, 1, plan)
    assert updated.look is None and neutral.chosen is None and neutral.recommended is None
    assert neutral.looks == [] and len(calls) == 1
    assert colorist.selection_complete(ctx, 1, None)
    assert not colorist.selection_complete(ctx, 1, "clean")


def test_agent_definitions_share_one_prompt_for_both_look_bindings():
    from editz.agents.defs import instructions
    from editz.agents.prompting import load_prompt
    body = instructions("colorist")
    assert body.count(load_prompt("colorist_look").strip()) == 1
