"""Director authoring of recipes and formats (#86): inline drafts, publication, justification, reuse rate."""
import json
from pathlib import Path

import pytest
from agentfix import TRACK_ID, context, copy_template, director_plan, template
from media import needs_ffmpeg

from editz.agents import director
from editz.agents.asset_plan import reuse_rate
from editz.agents.library_tools import library_for, session_for
from editz.agents.runner import FakeRunner, FakeStep
from editz.assetlib.store import LibraryError
from editz.edit import ReelPlan
from test_authoring import session

pytestmark = needs_ffmpeg

RAMP = {"slots": ["a"], "ops": [
    {"op": "set_speed", "slot": "a", "segments": [
        {"from": "in", "to": "in + share*dur*0.5", "speed": 0.5},
        {"from": "in + share*dur*0.5", "to": "out", "speed": 1.5}]},
    {"op": "add_effect", "slot": "a", "use": {"ref": "flash@1"}}]}
SHARE = {"share": {"type": "number", "default": .4, "min": .2, "max": .6}}


def recipe_session(tmp_path):
    s = session(tmp_path)
    s.allowed_kinds = {"recipe", "format"}
    return s


def test_recipe_drafts_pin_their_uses_and_publish_at_save(tmp_path):
    s = recipe_session(tmp_path)
    made = s.draft(kind="recipe", engine="macro", name="ramp-flash", payload=RAMP, params=SHARE,
                   description="Slow then rush, with a flash", tags=["ramp", "speed"])
    assert made["errors"] == []
    info = s.draft_info(made["draft_id"])
    assert [r.split("#")[0] for r in info["manifest"].requires] == ["flash@1"]
    with pytest.raises(LibraryError, match="no picture"):
        s.preview(draft_id=made["draft_id"])
    report = s.validate(made["draft_id"])
    assert report["passed"] and report["gates"]["G8"]["passed"]
    saved = s.save(made["draft_id"])
    assert saved["status"] == "published" and saved["ref"].startswith("ramp-flash@1#")
    assert s.library.get(saved["ref"]).manifest.kind == "recipe"


def test_bad_recipes_fail_at_draft_with_reasons(tmp_path):
    s = recipe_session(tmp_path)
    broken = {"slots": ["a"], "ops": [{"op": "set_camera_hint", "slot": "a", "push_in": "time(0)"}]}
    assert "not allowed" in s.draft(kind="recipe", engine="macro", name="bad", payload=broken)["errors"][0]
    # a slow segment longer than the clip can't keep the cut: G8 names the failing param sample
    greedy = {"slots": ["a"], "ops": [{"op": "set_speed", "slot": "a", "segments": [
        {"from": "in", "to": "out", "speed": 0.2}, {"from": "out", "to": "out + 1", "speed": 1}]}]}
    errors = s.draft(kind="recipe", engine="macro", name="greedy", payload=greedy)["errors"]
    assert errors and errors[0].startswith("G8")
    with pytest.raises(LibraryError, match="not allowed for this role"):
        s.draft(kind="effect", engine="graph", name="nope", payload={})


def test_format_drafts_validate_structure(tmp_path):
    s = recipe_session(tmp_path)
    fmt = {"sections": [{"name": "a", "share": .5, "clips": [1, 3]}, {"name": "b", "share": .5, "clips": [1, 3]}]}
    made = s.draft(kind="format", engine="format", name="two-halves", payload=fmt, tags=["halves"])
    assert made["errors"] == []
    assert s.save(made["draft_id"])["status"] == "published"
    bad = {"sections": [{"name": "a", "share": .3, "clips": [1, 3]}]}
    assert s.draft(kind="format", engine="format", name="bad-share", payload=bad)["errors"]


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Path:
    return template(tmp_path_factory.mktemp("template"))


def test_director_justifies_inventions_against_fitting_library_formats(tmp_path, built):
    project, cfg = copy_template(built, tmp_path)
    ctx = context(project, cfg, FakeRunner({}))
    from editz.assetlib.builtins import seed_macros
    lib = library_for(ctx)
    seed_macros(lib)
    s = session_for(ctx, ctx.authoring_scope_id, agent="director", call_id="t", kinds=("recipe", "format"),
                    invention="normal")
    fmt = {"sections": [{"name": "before", "share": .34, "clips": [1, 2]},
                        {"name": "switch", "share": .33, "clips": [1, 1], "transitions_any": ["zoom", "whip"]},
                        {"name": "after", "share": .33, "clips": [1, 2]}]}
    made = s.draft(kind="format", engine="format", name="quick-switch", payload=fmt,
                   tags=["before-after", "contrast", "switch"])
    ref = s.save(made["draft_id"])["ref"]
    sections = [{"name": "before", "first": "a", "last": "a"}, {"name": "switch", "first": "b", "last": "b"},
                {"name": "after", "first": "c", "last": "c"}]
    base = director_plan(project, cfg)
    base["clips"][1]["transition"] = {"type": "zoom"}
    plan = ReelPlan.model_validate_json(json.dumps({**base, "format": {"ref": ref}, "sections": sections}))
    checker = director.PlanChecker(ctx, director.allowed_tracks(ctx), [1], {}, 1)
    _, errors = checker.one(plan, 1)
    assert any("fitting before-after@1" in e for e in errors), errors
    why = {"level": "low", "why": "before-after@1 wants a 45/10/45 split; three equal beats suit this track"}
    _, errors = checker.one(ReelPlan.model_validate_json(json.dumps({**plan.model_dump(mode="json"),
                                                                     "invention": why})), 1)
    assert errors == []
    assert reuse_rate(ctx, [plan], lib) == 0.0
    seeded = ReelPlan.model_validate_json(json.dumps({**plan.model_dump(mode="json"),
                                                      "format": {"ref": "pov-story@1"}}))
    assert reuse_rate(ctx, [seeded], lib) == 1.0 and reuse_rate(ctx, [], lib) is None


def test_director_call_drafts_and_uses_a_recipe(tmp_path, built):
    project, cfg = copy_template(built, tmp_path)
    plan = director_plan(project, cfg)

    import hashlib
    from editz.assetlib.authoring import DraftArgs
    from editz.assetlib.canonical import canonical_json
    args = {"kind": "recipe", "engine": "macro", "name": "ramp-flash", "payload": RAMP, "params": SHARE,
            "description": "slow then rush", "tags": ["ramp"]}
    identity = canonical_json({"args": DraftArgs(**args).model_dump(mode="json"), "parent": None})
    draft_id = "d-" + hashlib.sha256(identity).hexdigest()[:32]
    used = {**plan, "recipes": [{"id": "r1", "recipe": {"ref": "ramp-flash@1"}, "bind": {"a": "b"}}],
            "invention": {"level": "low", "why": "no ramp recipe in the library"}}
    script = [FakeStep("asset_draft", args), FakeStep("asset_save", {"draft_id": draft_id}),
              FakeStep("check_plan", used), FakeStep("submit_result", {"plans": [used]})]
    runner = FakeRunner({"director": [script]})
    ctx = context(project, cfg, runner)
    from editz.agents.schemas import ScoutFile, ScoutItem
    from editz.candidates import load_candidates
    c = load_candidates(project).candidates[0]
    sc = ScoutFile(candidates_fingerprint="x", model="m", items=[ScoutItem(candidate=c.id, score=8, tags=["ramp"],
                                                                           yaw=0, pitch=0, description="d")])
    try:
        plans = director.run_director(ctx, sc, [1], {})
    except Exception:
        print([r.text[:500] for r in runner.results[0]])
        raise
    assert plans[1].recipes[0].recipe.ref.startswith("ramp-flash@1")
    assert not runner.results[0][-1].is_error
