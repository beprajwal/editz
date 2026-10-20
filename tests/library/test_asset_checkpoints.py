import json
from datetime import UTC, datetime

from editz.agents.asset_checkpoints import assets_panel, assets_summary, reject_asset
from editz.agents.context import RunContext, RunOptions
from editz.agents.crafter import request_key
from editz.agents.interactive import record_decision
from editz.agents.runner import FakeRunner
from editz.assetlib.expand import expand_project
from editz.assetlib.models import Provenance
from editz.assetlib.store import Library
from editz.config import Config, PathsConfig
from editz.edit import Effects, save_model
from editz.fsutil import write_json
from editz.project import Manifest, Project
from test_expansion import plan
from test_store import sample


def fixture(tmp_path):
    project = Project(tmp_path / "project", Manifest(name="test", created_at=datetime.now(UTC)))
    cfg = Config(paths=PathsConfig(library_dir=tmp_path / "library"))
    ctx = RunContext.create(project, cfg, RunOptions(), FakeRunner({}))
    library = Library(cfg.paths.library_dir, overlay=project.root / "library")
    return ctx, library


def test_rejection_keeps_request_intent_and_expands_to_its_fallback(tmp_path):
    ctx, library = fixture(tmp_path)
    candidate = library.publish(*sample(name="crafted"))
    fallback = library.publish(*sample(name="fallback"))
    p = plan(asset_requests=[{"id": "effect", "kind": "effect", "intent": "mood", "justification": "a new finish",
                              "fallback_ref": fallback.ref}])
    p.clips[0].effects = Effects(stack=[{"ref": "new:effect"}])
    folder = ctx.project.root / "reels" / "1"
    save_model(folder / "plan.json", p)
    write_json(folder / "asset-outcomes.json", {"version": 1, "request_key": request_key(p),
                "outcomes": {"effect": candidate.ref}, "details": [{"request_id": "effect", "ref": candidate.ref}]})
    assert expand_project(ctx.project, 1, ctx.cfg).plan.clips[0].effects.stack[0].ref == candidate.ref
    assert reject_asset(ctx, candidate.ref, [1]) == "crafter"
    assert library.inspect(candidate.ref).status == "rejected"
    assert json.loads((folder / "plan.json").read_text())["clips"][0]["effects"]["stack"][0]["ref"] == "new:effect"
    assert expand_project(ctx.project, 1, ctx.cfg).plan.clips[0].effects.stack[0].ref == fallback.ref


def test_checkpoint_panel_escapes_text_and_filters_other_runs(tmp_path):
    ctx, library = fixture(tmp_path)
    (ctx.project.root / "authoring").mkdir()
    manifest, payload, report = sample(name="crafted")
    manifest.title = "<script>bad()</script>"
    manifest.provenance = Provenance(origin="agent", project="test", run=ctx.authoring_scope_id)
    candidate = library.publish(manifest, payload, report)
    other, data, evidence = sample(name="older")
    other.provenance = Provenance(origin="agent", project="test", run="old")
    library.publish(other, data, evidence)
    summary = assets_summary(ctx, [1])
    assert [row["ref"] for row in summary["assets"]] == [candidate.ref]
    html = assets_panel(tmp_path / "review.html", summary)
    assert "&lt;script&gt;" in html and "<script>bad" not in html
    assert "New this run" in html and "--reject-asset" in html


def test_checkpoint_rejection_records_strict_ref(tmp_path):
    root = tmp_path / "project"
    write_json(root / "interactive/checkpoint.json", {"checkpoint": 1, "id": "1:1"})
    value = record_decision(root, "reject-asset", "crafted@1")
    assert value["action"] == "reject-asset" and value["text"] == "crafted@1"


def test_rejecting_dependency_removes_direct_dependent_uses_and_stale_pins(tmp_path):
    ctx, library = fixture(tmp_path)
    dependency = library.publish(*sample(name="base-filter", kind="filter"))
    dependent = library.publish(*sample(name="dependent-effect", requires=[dependency.ref]))
    p = plan()
    p.clips[0].effects = Effects(stack=[{"ref": dependent.ref}])
    folder = ctx.project.root / "reels/1"
    save_model(folder / "plan.json", p)
    expand_project(ctx.project, 1, ctx.cfg)
    reject_asset(ctx, dependency.ref, [1])
    assert library.inspect(dependent.ref).status == "blocked-by"
    expanded = expand_project(ctx.project, 1, ctx.cfg)
    assert expanded.plan.clips[0].effects.stack == []
    assert json.loads((folder / "assets.lock.json").read_text()) == {
        "version": 1, "assets": {}, "dependencies": {}}
    assert json.loads((folder / "expansion.json").read_text())["uses"] == []


def test_checkpoint_rejection_of_shared_asset_applies_to_other_projects(tmp_path):
    ctx, library = fixture(tmp_path)
    shared = Library(library.root)
    candidate = shared.publish(*sample(name="shared-effect"))
    p = plan()
    p.clips[0].effects = Effects(stack=[{"ref": candidate.ref}])
    save_model(ctx.project.root / "reels/1/plan.json", p)
    reject_asset(ctx, candidate.ref, [1])
    other = Library(library.root, overlay=tmp_path / "other-project/library")
    assert other.inspect(candidate.ref).status == "rejected"
    assert not other.search()
