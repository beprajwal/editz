"""Crafter controller uses real bindings/store; only expensive renders and model calls are seams."""
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from editz.agents.context import RunContext, RunOptions
from editz.agents import crafter
from editz.agents.interactive import AwaitingAgent, AwaitingCheckpoint, InteractiveRunner
from editz.agents.runner import AgentFailed, FakeRunner, FakeStep
from editz.assetlib.canonical import canonical_json, content_sha256
from editz.assetlib.models import CostEstimate, Manifest, Provenance
from editz.config import Config
from editz.edit import ReelPlan
from editz.project import Manifest as ProjectManifest, Project
from test_authoring import graph, measured as _measured


def measured(*args, **kwargs):
    import base64
    report = _measured(*args, **kwargs)
    png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jE2sAAAAASUVORK5CYII=")
    for key in ("still", "sheet"):
        Path(report["preview"][key]).write_bytes(png)
    return report


def context(tmp_path, runner, **library):
    root = tmp_path / "project"
    root.mkdir(parents=True, exist_ok=True)
    project = Project(root, ProjectManifest(name="trip", created_at=datetime.now(UTC)))
    project.save()
    cfg = Config(paths={"library_dir": tmp_path / "library"}, library={"invent": "normal", **library})
    return RunContext.create(project, cfg, RunOptions(invent="normal"), runner)


def plan(reel=1, rid="tone", kind="effect", fallback="fallback-effect@1"):
    return ReelPlan(version=1, reel=reel, clips=[{"id": "c1", "source": "s1", "in_s": 0., "out_s": 1.}],
                    music={"track": "none"}, asset_requests=[{
                        "id": rid, "kind": kind, "intent": "Give the action a gentle lift", "where": "clip c1",
                        "fallback_ref": fallback, "justification": "Need a tailored brightness curve"}])


def stock(ctx, name="fallback-effect", kind="effect"):
    from editz.agents.library_tools import library_for
    payload = {"graph.json": canonical_json(graph())}
    m = Manifest(schema_version=1, name=name, kind=kind, engine="graph", version=1, tier=1,
                 title=name, description="Test", cost=CostEstimate(cost_class=1, est_ms_per_frame_1080=1.),
                 content_sha256="0" * 64, created=datetime.now(UTC), provenance=Provenance(origin="user"))
    m = m.model_copy(update={"content_sha256": content_sha256(m, payload)})
    report = {"content_sha256": m.content_sha256, "passed": True,
              "gates": {f"G{i}": {"passed": True} for i in range(11)}, "flags": []}
    return library_for(ctx).publish(m, payload, report)


def submit_result(**row):
    return [FakeStep("submit_result", {"results": [{"reel": 1, "request_id": "tone", **row}]})]


def new_draft_script(call):
    from editz.agents.crafter import _session
    # Tools normally perform these operations. Use service seams so the test measures controller state.
    from editz.agents.served import reopen
    from editz.agents.callfile import call_file
    service = _session(reopen(call_file(call)), call.binding.params)
    service.validator = measured
    made = service.draft(kind="effect", engine="graph", name="new-effect", payload=graph(.06))
    service.save(made["draft_id"], request_id="tone")
    return submit_result(draft_id=made["draft_id"])


def test_result_schema_requires_exactly_one_choice_and_bounded_request_keys():
    from editz.agents.crafter import CrafterOutput
    for row in ({"ref": "a@1", "draft_id": "d-" + "a" * 32}, {}, {"failed": True},
                {"ref": "../../a"}, {"ref": "a@1", "failed": True}):
        with pytest.raises(ValidationError):
            CrafterOutput(results=[{"reel": 1, "request_id": "tone", **row}])


def test_reuse_persists_outcomes_without_mutating_plan_or_repeating_call(tmp_path):
    from editz.agents.crafter import run_crafter, request_key
    runner = FakeRunner({"crafter": [submit_result(ref="fallback-effect@1")]})
    ctx = context(tmp_path, runner)
    asset = stock(ctx)
    p = plan()
    before = p.model_dump_json()
    result = run_crafter(ctx, [p])
    assert result == {1: {"tone": asset.ref}}
    saved = json.loads((ctx.project.root / "reels/1/asset-outcomes.json").read_text())
    assert saved["request_key"] == request_key(p) and saved["outcomes"] == result[1]
    assert p.model_dump_json() == before
    resumed = RunContext.create(ctx.project, ctx.cfg, ctx.opts, runner)
    assert run_crafter(resumed, [p]) == result and len(runner.calls) == 1
    assert runner.calls[0].model == ctx.cfg.agents.crafter.model


def test_completed_reel_outcomes_survive_a_later_single_reel_redo(tmp_path):
    rows = [{"reel": r, "request_id": "tone", "ref": "fallback-effect@1"} for r in (1, 2)]
    runner = FakeRunner({"crafter": [[FakeStep("submit_result", {"results": rows})]]})
    ctx = context(tmp_path, runner)
    asset = stock(ctx)
    crafter.run_crafter(ctx, [plan(1), plan(2)])
    result = crafter.run_crafter(RunContext.create(ctx.project, ctx.cfg, ctx.opts, runner), [plan(1)])
    assert result == {1: {"tone": asset.ref}} and len(runner.calls) == 1


def test_placement_failure_fallback_survives_same_batch_resume(tmp_path):
    runner = FakeRunner({"crafter": [submit_result(ref="custom-effect@1")]})
    ctx = context(tmp_path, runner)
    stock(ctx)
    stock(ctx, "custom-effect")
    p = plan()
    crafter.run_crafter(ctx, [p])
    result = crafter.fallback_outcomes(ctx, p, "Combined filter cost exceeds the reel allowance")
    assert result == {"tone": "fallback-effect@1"}
    resumed = RunContext.create(ctx.project, ctx.cfg, ctx.opts, runner)
    assert crafter.run_crafter(resumed, [p]) == {1: result}
    assert len(runner.calls) == 1


def test_result_with_incompatible_use_parameters_falls_back(tmp_path):
    runner = FakeRunner({"crafter": [submit_result(ref="custom-effect@1")]})
    ctx = context(tmp_path, runner)
    stock(ctx)
    stock(ctx, "custom-effect")
    p = plan()
    from editz.edit import Effects
    p.clips[0].effects = Effects(stack=[{"ref": "new:tone", "params": {"strength": .5}}])
    assert crafter.run_crafter(ctx, [p]) == {1: {"tone": "fallback-effect@1"}}
    saved = json.loads((ctx.project.root / "reels/1/asset-outcomes.json").read_text())
    assert saved["details"][0]["status"] == "fallback"
    assert "strength" in saved["details"][0]["reason"]


def test_semantic_scope_ignores_unrelated_plan_changes(tmp_path):
    from editz.agents.crafter import request_key, run_crafter
    runner = FakeRunner({"crafter": [submit_result(ref="fallback-effect@1")]})
    ctx = context(tmp_path, runner)
    stock(ctx)
    p = plan()
    run_crafter(ctx, [p])
    changed = p.model_copy(deep=True)
    changed.notes = "caption placement changed"
    changed.look = "old-film"
    changed.clips[0].stitched = "made-later"
    assert request_key(changed) == request_key(p)
    run_crafter(RunContext.create(ctx.project, ctx.cfg, ctx.opts, runner), [changed])
    assert len(runner.calls) == 1
    changed.asset_requests[0].intent = "Different visual intent"
    assert request_key(changed) != request_key(p)


def test_missing_ambiguous_and_wrong_kind_results_use_fallback(tmp_path):
    from editz.agents.crafter import run_crafter
    for index, output in enumerate(({"results": []}, {"results": [
        {"reel": 1, "request_id": "tone", "ref": "wrong-kind@1"}]}, {"results": [
        {"reel": 1, "request_id": "tone", "failed": True, "reason": "Not feasible"}]*2})):
        root = tmp_path / str(index)
        root.mkdir()
        runner = FakeRunner({"crafter": [[FakeStep("submit_result", output)]]})
        ctx = context(root, runner)
        stock(ctx)
        stock(ctx, "wrong-kind", "filter")
        result = run_crafter(ctx, [plan()])
        assert result[1]["tone"].startswith("fallback-effect@1")
        details = json.loads((ctx.project.root / "reels/1/asset-outcomes.json").read_text())["details"]
        assert details[0]["status"] == "fallback"


def test_draft_runs_separate_qa_and_publication_replays_without_paid_calls(tmp_path, monkeypatch):
    from editz.agents import crafter
    runner = FakeRunner({"crafter": [new_draft_script]})
    ctx = context(tmp_path, runner)
    stock(ctx)
    reviews = []
    def qa(ctx, manifest, preview, report, **kwargs):
        reviews.append(manifest.content_sha256)
        return {"passed": True, "status": "reviewed", "reason": "Fits", "near_copy": None,
                "content_sha256": manifest.content_sha256, "cost_usd": .01, "model": "qa"}
    monkeypatch.setattr(crafter, "review_asset", qa)
    result = crafter.run_crafter(ctx, [plan()])
    assert result[1]["tone"].startswith("new-effect@1#") and len(reviews) == 1
    assert crafter.run_crafter(RunContext.create(ctx.project, ctx.cfg, ctx.opts, runner), [plan()]) == result
    assert len(runner.calls) == len(reviews) == 1


def test_qa_failure_falls_back_and_budget_skip_requires_real_stopped_ledger(tmp_path, monkeypatch):
    from editz.agents import crafter
    for index, mode in enumerate(("deny", "fake-budget", "real-budget")):
        folder = tmp_path / str(index)
        folder.mkdir()
        ctx = context(folder, FakeRunner({"crafter": [new_draft_script]}))
        stock(ctx)
        def qa(ctx, manifest, *args, **kwargs):
            if mode == "deny":
                return {"passed": False, "reason": "Artifacts", "content_sha256": manifest.content_sha256}
            if mode == "real-budget":
                ctx.ledger.data.total_usd = ctx.ledger.data.max_usd
                with pytest.raises(Exception):
                    ctx.ledger.check("qa")
            return {"passed": True, "status": "qa-skipped", "skipped": "budget", "budget_exhausted": True,
                    "reason": "Spent", "content_sha256": manifest.content_sha256}
        monkeypatch.setattr(crafter, "review_asset", qa)
        result = crafter.run_crafter(ctx, [plan()])
        assert result[1]["tone"].startswith("new-effect@1" if mode == "real-budget" else "fallback-effect@1")


def test_qa_suspension_preserves_crafter_result_and_digest(tmp_path, monkeypatch):
    from editz.agents import crafter
    runner = FakeRunner({"crafter": [new_draft_script]})
    ctx = context(tmp_path, runner)
    stock(ctx)
    seen = []
    def waiting(ctx, manifest, *args, **kwargs):
        seen.append(manifest.content_sha256)
        raise AwaitingAgent({"agent": "qa", "stage": "asset-review"})
    monkeypatch.setattr(crafter, "review_asset", waiting)
    with pytest.raises(AwaitingAgent):
        crafter.run_crafter(ctx, [plan()])
    original = list(runner.calls[0].content)
    stock(ctx, "published-in-between")
    monkeypatch.setattr(crafter, "review_asset", lambda ctx, manifest, *a, **kw:
                        {"passed": True, "reason": "Fits", "content_sha256": manifest.content_sha256})
    result = crafter.run_crafter(RunContext.create(ctx.project, ctx.cfg, ctx.opts, runner), [plan()])
    assert result[1]["tone"].startswith("new-effect@1") and len(runner.calls) == 1
    assert runner.calls[0].content == original


def test_awaiting_checkpoint_propagates_without_fallback(tmp_path, monkeypatch):
    from editz.agents import crafter
    ctx = context(tmp_path, FakeRunner({"crafter": [new_draft_script]}))
    stock(ctx)
    def waiting(*args, **kwargs):
        raise AwaitingCheckpoint({"checkpoint": "visual-review"})
    monkeypatch.setattr(crafter, "review_asset", waiting)
    with pytest.raises(AwaitingCheckpoint):
        crafter.run_crafter(ctx, [plan()])
    assert not (ctx.project.root / "reels/1/asset-outcomes.json").exists()


def test_usd_share_caps_call_and_exhausted_share_falls_back(tmp_path):
    from editz.agents.crafter import run_crafter
    runner = FakeRunner({"crafter": [submit_result(ref="fallback-effect@1")]})
    ctx = context(tmp_path, runner, budget={"max_usd_share": .01})
    stock(ctx)
    run_crafter(ctx, [plan()])
    assert runner.calls[0].max_usd <= ctx.cfg.agents.max_usd_per_run * .01
    another = context(tmp_path / "other", FakeRunner({}), budget={"max_usd_share": .01})
    stock(another)
    # Existing paid authoring in this run consumes the share before Crafter starts.
    another.ledger.data.by_agent["crafter"] = another.cfg.agents.max_usd_per_run
    assert run_crafter(another, [plan()])[1]["tone"].startswith("fallback-effect@1")
    assert not another.runner.calls


def test_actual_interactive_mcp_reopen_and_resume_keeps_same_task_and_digest(tmp_path):
    from editz.agents.crafter import run_crafter
    from editz.agents.served import ServedCall
    ctx = context(tmp_path, None)
    ctx.runner = InteractiveRunner(ctx.project.root)
    asset = stock(ctx)
    with pytest.raises(AwaitingAgent) as waiting:
        run_crafter(ctx, [plan()])
    first = waiting.value.pending
    served = ServedCall(Path(first["dir"]))
    assert served.ctx.ledger is None and served.ctx.runner is None
    stock(ctx, "newly-published")
    again = RunContext.create(ctx.project, ctx.cfg, ctx.opts, InteractiveRunner(ctx.project.root))
    with pytest.raises(AwaitingAgent) as pending:
        run_crafter(again, [plan()])
    assert pending.value.pending["key"] == first["key"]
    accepted = served.call("submit_result", {"results": [{"reel": 1, "request_id": "tone", "ref": asset.ref}]})
    assert not accepted.is_error
    resumed = RunContext.create(ctx.project, ctx.cfg, ctx.opts, InteractiveRunner(ctx.project.root))
    assert run_crafter(resumed, [plan()]) == {1: {"tone": asset.ref}}
    assert len(resumed.ledger.data.calls) == 1 and resumed.ledger.data.calls[0].cost_usd == 0
    assert not (ctx.project.root / "interactive/pending.json").exists()


def test_cached_completed_ref_is_rechecked_for_owner_rejection(tmp_path):
    from editz.agents.crafter import run_crafter
    from editz.agents.library_tools import library_for
    runner = FakeRunner({"crafter": [submit_result(ref="custom-effect@1")]})
    ctx = context(tmp_path, runner)
    stock(ctx)
    candidate = stock(ctx, "custom-effect")
    assert run_crafter(ctx, [plan()])[1]["tone"] == candidate.ref
    library_for(ctx).review(candidate.ref, "reject")
    result = run_crafter(RunContext.create(ctx.project, ctx.cfg, ctx.opts, runner), [plan()])
    assert result[1]["tone"] == "fallback-effect@1" and len(runner.calls) == 1


def test_interrupted_paid_call_recovers_accepted_submission_without_model_repeat(tmp_path):
    from editz.agents.crafter import run_crafter, AuthoringSpend
    class Interrupted(FakeRunner):
        def run(self, call, workdir):
            super().run(call, workdir)
            raise KeyboardInterrupt("process stopped after a valid submission")
    runner = Interrupted({"crafter": [submit_result(ref="fallback-effect@1")]})
    ctx = context(tmp_path, runner)
    asset = stock(ctx)
    with pytest.raises(KeyboardInterrupt):
        run_crafter(ctx, [plan()])
    resumed = RunContext.create(ctx.project, ctx.cfg, ctx.opts, runner)
    assert run_crafter(resumed, [plan()])[1]["tone"] == asset.ref and len(runner.calls) == 1
    spending = AuthoringSpend(resumed, resumed.authoring_scope_id)
    assert spending.remaining() == pytest.approx(spending.limit - ctx.agent("crafter").max_usd)


def test_shared_spend_reservation_survives_new_context_and_does_not_double_charge(tmp_path):
    from editz.agents.crafter import AuthoringSpend, AuthoringShareExceeded, AuthoringInterrupted
    runner = FakeRunner({"crafter": [submit_result(ref="fallback-effect@1")]})
    ctx = context(tmp_path, runner)
    stock(ctx)
    from editz.agents.crafter import run_crafter
    run_crafter(ctx, [plan()])
    spent = AuthoringSpend(ctx, ctx.authoring_scope_id)
    assert spent.remaining() == pytest.approx(spent.limit - .01)
    resumed = RunContext.create(ctx.project, ctx.cfg, ctx.opts, runner)
    assert AuthoringSpend(resumed, resumed.authoring_scope_id).remaining() == spent.remaining()
    def unknown(cap):
        raise RuntimeError("runner died without a trustworthy cost report")
    with pytest.raises(RuntimeError):
        spent.run("unknown-paid", .3, unknown)
    assert spent.remaining() == pytest.approx(spent.limit - .31)
    with pytest.raises(AuthoringInterrupted):
        spent.run("unknown-paid", .3, lambda cap: {})


def test_unknown_interruption_without_submission_never_repeats_paid_call(tmp_path):
    from editz.agents.crafter import run_crafter
    class Interrupted(FakeRunner):
        def run(self, call, workdir):
            self.calls.append(call)
            raise KeyboardInterrupt("unknown paid outcome")
    runner = Interrupted({})
    ctx = context(tmp_path, runner)
    stock(ctx)
    with pytest.raises(KeyboardInterrupt):
        run_crafter(ctx, [plan()])
    result = run_crafter(RunContext.create(ctx.project, ctx.cfg, ctx.opts, runner), [plan()])
    assert result[1]["tone"] == "fallback-effect@1" and len(runner.calls) == 1


def test_scope_quota_cannot_refill_when_director_changes_request(tmp_path, monkeypatch):
    from editz.agents import crafter
    ctx = context(tmp_path, FakeRunner({"crafter": [new_draft_script]}), budget={"max_new_assets": 1})
    stock(ctx)
    monkeypatch.setattr(crafter, "review_asset", lambda ctx, manifest, *a, **kw:
                        {"passed": True, "reason": "Fits", "content_sha256": manifest.content_sha256})
    crafter.run_crafter(ctx, [plan()])
    other = plan()
    other.asset_requests[0].intent = "Another new visual"
    def second(call):
        from editz.agents.served import reopen
        from editz.agents.callfile import call_file
        s = crafter._session(reopen(call_file(call)), call.binding.params)
        s.validator = measured
        made = s.draft(kind="effect", engine="graph", name="another-new", payload=graph(.08))
        with pytest.raises(ValueError, match="budget"):
            s.save(made["draft_id"], request_id="tone")
        return submit_result(failed=True, reason="Invention quota spent")
    runner = FakeRunner({"crafter": [second]})
    resumed = RunContext.create(ctx.project, ctx.cfg, ctx.opts, runner)
    assert crafter.run_crafter(resumed, [other])[1]["tone"] == "fallback-effect@1"


def test_frozen_digest_first_return_exactly_matches_reloaded_json_and_fills_inventory(tmp_path):
    from editz.agents.library_tools import session_for
    ctx = context(tmp_path, FakeRunner({}))
    asset = stock(ctx)
    s = session_for(ctx, ctx.authoring_scope_id)
    one = s.snapshot_digest("inventory", kinds=["effect"], text="unmatched-brief-term")
    two = session_for(ctx, ctx.authoring_scope_id).snapshot_digest("inventory", kinds=["effect"], text="unmatched-brief-term")
    assert json.dumps(one, sort_keys=True) == json.dumps(two, sort_keys=True)
    assert [row["ref"] for row in one] == [asset.ref]


def test_real_review_binding_runs_after_crafter_and_returns_verified_g10(tmp_path):
    from editz.agents.crafter import run_crafter
    from editz.agents.library_tools import library_for
    runner = FakeRunner({"crafter": [new_draft_script], "qa": [[FakeStep("submit_result", {
        "passed": True, "reason": "The gentle lift matches the request."})]]})
    ctx = context(tmp_path, runner)
    stock(ctx)
    outcome = run_crafter(ctx, [plan()])
    assert [call.agent for call in runner.calls] == ["crafter", "qa"]
    assert library_for(ctx).get(outcome[1]["tone"]).validation["gates"]["G10"]["passed"]


def test_actual_interactive_saved_draft_then_separate_qa_resume(tmp_path):
    from editz.agents.crafter import run_crafter
    from editz.agents.served import ServedCall
    from editz.agents.library_tools import library_for
    ctx = context(tmp_path, None)
    ctx.runner = InteractiveRunner(ctx.project.root)
    stock(ctx)
    with pytest.raises(AwaitingAgent) as first:
        run_crafter(ctx, [plan()])
    served = ServedCall(Path(first.value.pending["dir"]))
    served.bound.state.validator = measured
    result = served.call("asset_draft", {"kind": "effect", "engine": "graph", "name": "interactive-effect", "payload": graph(.03)})
    assert not result.is_error
    made = json.loads(result.text.split("\n", 1)[1].rsplit("\n", 1)[0])
    result = served.call("asset_save", {"draft_id": made["draft_id"], "request_id": "tone"})
    assert not result.is_error and '"pending_qa"' in result.text
    assert not served.call("submit_result", {"results": [{"reel": 1, "request_id": "tone", "draft_id": made["draft_id"]}]}).is_error
    resumed = RunContext.create(ctx.project, ctx.cfg, ctx.opts, InteractiveRunner(ctx.project.root))
    with pytest.raises(AwaitingAgent) as qa:
        run_crafter(resumed, [plan()])
    assert qa.value.pending["agent"] == "qa"
    review = ServedCall(Path(qa.value.pending["dir"]))
    assert not review.call("submit_result", {"passed": True, "reason": "Fits the request"}).is_error
    final = RunContext.create(ctx.project, ctx.cfg, ctx.opts, InteractiveRunner(ctx.project.root))
    outcomes = run_crafter(final, [plan()])
    assert outcomes[1]["tone"].startswith("interactive-effect@1#")
    assert library_for(final).get(outcomes[1]["tone"]).validation["gates"]["G10"]["passed"]
    assert [row.agent for row in final.ledger.data.calls] == ["qa"]


def test_review_budget_skip_proof_survives_controller_crash(tmp_path, monkeypatch):
    from editz.agents import crafter
    from editz.assetlib.authoring import AuthoringSession
    ctx = context(tmp_path, FakeRunner({"crafter": [new_draft_script]}))
    stock(ctx)
    def qa(ctx, manifest, *args, **kwargs):
        ctx.ledger.data.total_usd = ctx.ledger.data.max_usd
        with pytest.raises(Exception):
            ctx.ledger.check("qa")
        return {"passed": True, "skipped": "budget", "budget_exhausted": True,
                "reason": "Global budget spent", "content_sha256": manifest.content_sha256}
    monkeypatch.setattr(crafter, "review_asset", qa)
    original = AuthoringSession.finalize
    def stop(*args, **kwargs):
        raise KeyboardInterrupt("after QA was persisted")
    monkeypatch.setattr(AuthoringSession, "finalize", stop)
    with pytest.raises(KeyboardInterrupt):
        crafter.run_crafter(ctx, [plan()])
    monkeypatch.setattr(AuthoringSession, "finalize", original)
    resumed = RunContext.create(ctx.project, ctx.cfg, ctx.opts, ctx.runner)
    assert resumed.ledger.data.stopped is None
    outcomes = crafter.run_crafter(resumed, [plan()])
    assert outcomes[1]["tone"].startswith("new-effect@1#")


def test_request_key_ignores_later_colour_filter_assets_but_tracks_placeholders(tmp_path):
    from editz.agents.crafter import request_key
    from editz.assetlib.plan import AssetUse
    p = plan(kind="filter", fallback="fallback-filter@1")
    p.filters = [AssetUse(ref="new:tone")]
    original = request_key(p)
    p.filters.append(AssetUse(ref="late-colour@1"))
    assert request_key(p) == original
    p.filters[0] = AssetUse(ref="new:tone", params={"strength": .4})
    assert request_key(p) != original


def test_paid_qa_result_recovers_after_spend_commit_interruption(tmp_path, monkeypatch):
    from editz.agents import crafter
    runner = FakeRunner({"crafter": [new_draft_script], "qa": [[FakeStep("submit_result", {
        "passed": True, "reason": "Fits the requested lift"})]]})
    ctx = context(tmp_path, runner)
    stock(ctx)
    write = crafter._write_json
    def interrupted(path, value):
        if path.name == "spend.json" and any(key.startswith("asset-review:") and operation["status"] == "complete"
                                            for key, operation in value.get("operations", {}).items()):
            raise KeyboardInterrupt("after paid QA cache, before spending commit")
        return write(path, value)
    monkeypatch.setattr(crafter, "_write_json", interrupted)
    with pytest.raises(KeyboardInterrupt):
        crafter.run_crafter(ctx, [plan()])
    assert [c.agent for c in runner.calls] == ["crafter", "qa"]
    monkeypatch.setattr(crafter, "_write_json", write)
    resumed = RunContext.create(ctx.project, ctx.cfg, ctx.opts, runner)
    assert crafter.run_crafter(resumed, [plan()])[1]["tone"].startswith("new-effect@1#")
    assert len(runner.calls) == 2


def test_sound_request_is_drafted_gated_numerically_and_published_without_visual_qa(tmp_path, monkeypatch):
    from editz.agents import crafter
    from editz.agents.callfile import call_file
    from editz.agents.served import reopen

    def script(call):
        service = crafter._session(reopen(call_file(call)), call.binding.params)
        example = service.schema("sound", "synth")["examples"][1]["draft"]  # deep-thump: fixed length
        made = service.draft(**{**example, "name": "soft-thump"})
        assert service.save(made["draft_id"], request_id="tone")["status"] == "pending_qa"
        return submit_result(draft_id=made["draft_id"])

    monkeypatch.setattr(crafter, "review_asset", lambda *a, **k: pytest.fail("sounds skip visual QA"))
    ctx = context(tmp_path, FakeRunner({"crafter": [script]}))
    p = plan(kind="sound", fallback="impact-sub@1")
    p = p.model_copy(update={"sfx": [{"sound": {"ref": "new:tone"}, "at": 0.5, "align": "start"}]})
    p = ReelPlan.model_validate_json(p.model_dump_json())
    result = crafter.run_crafter(ctx, [p])
    assert result[1]["tone"].startswith("soft-thump@1#")
