"""Dynamic roles at the orchestrator's hook points (#105): x-<slug> stages, order, budgets, skip-on-failure,
--from x-<slug> and resumability, on synthetic media with scripted agents."""
import json
from pathlib import Path

import pytest
from agentfix import agents, context, copy_template, director_script, fake_engines, template
from media import needs_ffmpeg

from editz.agents import roles
from editz.agents.checkpoints import ScriptedConsole
from editz.agents.orchestrator import Pipeline, StageFailed
from editz.agents.runner import FakeRunner, FakeStep, submit
from editz.assetlib.models import Provenance
from editz.assetlib.roles import RoleSpec
from editz.assetlib.store import Library
from editz.config import library_root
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
PROMPT = "Read the plan and write one useful note for the owner.\n"


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Path:
    return template(tmp_path_factory.mktemp("template"))


def publish(cfg, slug: str, hook: str, **kw) -> str:
    spec = RoleSpec.model_validate({"slug": slug, "title": slug.replace("-", " ").title()[:40],
                                    "what": f"the {slug} test role", "hook": hook, "inputs": ["plan"],
                                    "tools": ["check_plan"], "output": "notes", **kw})
    asset, report = roles.publish(Library(library_root(cfg)), spec, PROMPT, Provenance(origin="user"))
    assert asset is not None, report
    return asset.ref


def with_roles(project, cfg, refs: list[str]):
    base = director_script(project, cfg)

    def script(call):
        steps = base(call)
        plans = steps[-1].args["plans"]
        return [*steps[:-1], *submit({"plans": [{**p, "roles": refs} for p in plans]})]
    return script


def note(text="looks good"):
    return lambda call: [FakeStep("check_plan", json.loads(call.content[1].split("\n", 1)[1].rsplit("\n", 1)[0])),
                         *submit({"notes": text, "by_clip": {"a": "strong open"}})]


def runner(project, cfg, refs, **role_scripts) -> FakeRunner:
    r = agents(project, cfg, director=with_roles(project, cfg, refs))
    r.scripts.update({k: [v] for k, v in role_scripts.items()})
    return r


def test_roles_run_at_their_hooks_in_name_order(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    refs = [publish(cfg, "brief-reader", "after-director"), publish(cfg, "zoom-critic", "after-cameraman"),
            publish(cfg, "accent-artist", "after-cameraman")]
    r = runner(project, cfg, refs, **{"x-brief-reader": note(), "x-zoom-critic": note(),
                                      "x-accent-artist": note()})
    ctx = context(project, cfg, r)
    assert Pipeline(ctx, ScriptedConsole([]), fake_engines(tmp_path)).run() == [1]
    order = [c.agent for c in r.calls if c.stage != "asset-review"]
    assert order == ["scout", "director", "x-brief-reader", "colorist", "cameraman", "x-accent-artist",
                     "x-zoom-critic", "colorist", "qa"]
    for slug in ("brief-reader", "accent-artist", "zoom-critic"):
        assert read_status(project.root, f"x-{slug}", 1).status == "ok"
        saved = json.loads((project.root / "reels/1/roles" / f"{slug}.json").read_text())
        assert saved["result"]["notes"] == "looks good" and saved["role"].startswith(f"{slug}@1#")
    page = (project.root / "review/reel-1.html").read_text()
    assert "Dynamic roles" in page and "zoom-critic@1" in page and "new role (unreviewed): first use" in page
    assert "looks good" in page and "Brief Reader" in (project.root / "review/plan.html").read_text()
    call = next(c for c in r.calls if c.agent == "x-accent-artist")
    assert call.tools[-1].name == "submit_result" and [t.name for t in call.tools] == ["check_plan", "submit_result"]
    assert call.model == "claude-sonnet-5-5" and call.max_turns == 8 and "## Your role" in call.system
    assert "editz task" not in call.system and PROMPT.strip() in call.system
    usage = json.loads((ctx.run_dir / "usage.json").read_text())
    assert usage["by_agent"]["x-accent-artist"] == pytest.approx(0.01)
    spend = json.loads(next((project.root / "authoring").glob("*/roles-spend.json")).read_text())
    assert spend["cap"] == pytest.approx(cfg.roles.max_usd_share * cfg.agents.max_usd_per_run)
    assert sum(spend["calls"].values()) == pytest.approx(0.03)

    idle = runner(project, cfg, refs)
    Pipeline(context(project, cfg, idle), ScriptedConsole([]), fake_engines(tmp_path)).run()
    assert idle.calls == []  # resumable: done roles are skipped like any stage

    tail = runner(project, cfg, refs, **{"x-zoom-critic": note("second look")})
    Pipeline(context(project, cfg, tail, from_stage="x-zoom-critic"), ScriptedConsole([]),
             fake_engines(tmp_path)).run()
    assert [c.agent for c in tail.calls if c.stage != "asset-review"] == ["x-zoom-critic", "colorist", "qa"]
    saved = json.loads((project.root / "reels/1/roles/zoom-critic.json").read_text())
    assert saved["result"]["notes"] == "second look"


def test_a_failing_role_is_skipped_and_never_fails_the_run(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    refs = [publish(cfg, "bad-critic", "before-qa")]
    bad = lambda call: submit({"notes": "x", "by_clip": {"nope": "unknown clip"}})  # noqa: E731
    r = runner(project, cfg, refs, **{"x-bad-critic": bad})
    ctx = context(project, cfg, r)
    assert Pipeline(ctx, ScriptedConsole([]), fake_engines(tmp_path)).run() == [1]
    assert [c.agent for c in r.calls].count("x-bad-critic") == 2  # rejected twice (two sessions), then skipped
    status = read_status(project.root, "x-bad-critic", 1)
    assert status.status == "skipped" and "role skipped" in status.error
    run = json.loads((ctx.run_dir / "run.json").read_text())
    assert any(e.get("stage") == "x-bad-critic" and "skipped" in e for e in run["events"])
    assert read_status(project.root, "export", 1).status == "ok"


def test_budget_share(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    cfg = cfg.model_copy(update={"roles": cfg.roles.model_copy(update={"max_usd_share": 0.001})})
    refs = [publish(cfg, "first-role", "after-cameraman")]
    r = runner(project, cfg, refs)  # no role script: a role call would fail the test
    assert Pipeline(context(project, cfg, r), ScriptedConsole([]), fake_engines(tmp_path)).run() == [1]
    assert not any(c.agent.startswith("x-") for c in r.calls)
    assert read_status(project.root, "x-first-role", 1).status == "skipped"
    assert "budget share" in read_status(project.root, "x-first-role", 1).error


def test_selection_caps_roles_per_run(tmp_path: Path, built: Path):
    from agentfix import director_plan

    from editz.edit import ReelPlan

    project, cfg = copy_template(built, tmp_path)
    cfg = cfg.model_copy(update={"roles": cfg.roles.model_copy(update={"max_per_run": 2})})
    a, b, c = (publish(cfg, s, "after-cameraman") for s in ("role-a", "role-b", "role-c"))
    other = publish(cfg, "role-a", "before-qa")  # a second version of role-a
    plans = {1: ReelPlan.model_validate({**director_plan(project, cfg, 1), "roles": [b, a]}),
             2: ReelPlan.model_validate({**director_plan(project, cfg, 2), "roles": [other, c]})}
    ctx = context(project, cfg, runner(project, cfg, []))
    sel = roles.select(ctx, plans)
    assert [r.agent for r in sel.at(1, "after-cameraman")] == ["x-role-a", "x-role-b"]  # by name
    assert sel.by_reel[2] == []
    assert any("already runs role-a@1" in s for s in sel.skipped)
    assert any("role-c" in s and "at most 2 roles" in s for s in sel.skipped)
    assert set(ctx.role_agents) == {"x-role-a", "x-role-b"}


def test_a_role_rejected_after_planning_is_skipped(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    ref = publish(cfg, "gone-role", "after-cameraman")
    r = runner(project, cfg, [ref], **{"x-gone-role": note()})
    assert Pipeline(context(project, cfg, r), ScriptedConsole([]), fake_engines(tmp_path)).run() == [1]
    Library(library_root(cfg)).review(ref, "reject")
    console = ScriptedConsole([])
    again = runner(project, cfg, [ref])
    Pipeline(context(project, cfg, again, from_stage="cameraman"), console, fake_engines(tmp_path)).run()
    assert not any(c.agent.startswith("x-") for c in again.calls)
    assert any("gone-role" in line and "rejected" in line for line in console.said)
    with pytest.raises(StageFailed, match="runs the role x-nobody"):
        Pipeline(context(project, cfg, runner(project, cfg, [ref]), from_stage="x-nobody"), console,
                 fake_engines(tmp_path))


def test_a_plan_patch_is_applied_in_expansion_or_dropped_whole(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    good = publish(cfg, "accent-artist", "after-cameraman", output="plan-patch")
    bad = publish(cfg, "sloppy-artist", "after-colorist-look", output="plan-patch")
    patch = lambda call: submit({"ops": [{"op": "add_effect", "clip": "b", "use": {"ref": "glow@1"}},  # noqa: E731
                                         {"op": "duck", "start_s": 1.0, "end_s": 2.0}]})
    sloppy = lambda call: submit({"ops": [{"op": "add_cue", "cue": {  # noqa: E731
        "role": "caption", "text": "hi", "start_s": 1, "end_s": 2, "style": "nope"}}]})
    r = runner(project, cfg, [good, bad], **{"x-accent-artist": patch, "x-sloppy-artist": sloppy})
    assert Pipeline(context(project, cfg, r), ScriptedConsole([]), fake_engines(tmp_path)).run() == [1]
    record = json.loads((project.root / "reels/1/expansion.json").read_text())
    ops = [o for o in record["ops"] if o["source"] == "role x-accent-artist"]
    assert [o["op"] for o in ops] == ["add_effect", "duck"] and ops[0]["targets"] == ["clip:b:effects"]
    expanded = json.loads((project.root / "reels/1/plan.expanded.json").read_text())
    clip_b = next(c for c in expanded["clips"] if c["id"] == "b")
    assert clip_b["effects"]["stack"][0]["ref"].startswith("glow@1#")
    assert {"start_s": 1.0, "end_s": 2.0, "gain_db": -12.0} in expanded["music"]["duck"]
    authored = json.loads((project.root / "reels/1/plan.json").read_text())
    assert not any((c.get("effects") or {}).get("stack") for c in authored["clips"])  # the authored plan stays
    status = read_status(project.root, "x-sloppy-artist", 1)
    assert status.status == "skipped" and "dropped" in status.error
    assert not (project.root / "reels/1/roles/sloppy-artist.json").exists()
    assert "applied: add_effect" in (project.root / "review/reel-1.html").read_text()
