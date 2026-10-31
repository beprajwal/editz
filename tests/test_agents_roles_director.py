"""The Director and dynamic roles (#106): the roles digest, `plan.roles` checks, role_draft and its allowance."""
import json
from pathlib import Path

import pytest
from agentfix import agents, context, copy_template, director_script, fake_engines, template
from media import needs_ffmpeg

from editz.agents import roles
from editz.agents.checkpoints import ScriptedConsole
from editz.agents.orchestrator import Pipeline, StageFailed
from editz.agents.runner import FakeStep, submit
from editz.assetlib.models import Provenance
from editz.assetlib.roles import RoleSpec
from editz.assetlib.store import Library
from editz.config import library_root
from editz.status import read_status

pytestmark = [needs_ffmpeg]
PROMPT = "Read the plan and write one useful note for the owner.\n"
SPEC = {"slug": "night-critic", "title": "Night Critic", "what": "notes what reads poorly at night",
        "hook": "after-cameraman", "inputs": ["plan"], "tools": ["check_plan"], "output": "notes"}


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Path:
    return template(tmp_path_factory.mktemp("template"))


def publish(cfg, **kw) -> str:
    asset, report = roles.publish(Library(library_root(cfg)), RoleSpec.model_validate({**SPEC, **kw}), PROMPT,
                                  Provenance(origin="user"))
    assert asset is not None, report
    return asset.ref


def blocks(call) -> dict[str, str]:
    out = {}
    for b in call.content:
        if isinstance(b, str) and b.startswith("<untrusted_data name="):
            out[b.split('"', 2)[1]] = b
    return out


def director_with(project, cfg, refs=None, before=()):
    base = director_script(project, cfg)

    def script(call):
        steps = base(call)
        plans = steps[-1].args["plans"]
        chosen = refs(call) if callable(refs) else refs
        return [*before, *steps[:-1], *submit({"plans": [{**p, "roles": chosen or []} for p in plans]})]
    return script


def note(call):
    return submit({"notes": "fine at night"})


def run(project, cfg, tmp_path, director, console=None, **opts):
    r = agents(project, cfg, director=director)
    r.scripts["x-night-critic"] = [note]
    ctx = context(project, cfg, r, **opts)
    Pipeline(ctx, console or ScriptedConsole([]), fake_engines(tmp_path)).run()
    return r, ctx


def test_the_director_sees_offered_roles_and_selects_one(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    ref = publish(cfg)
    gone = publish(cfg, slug="gone-critic")
    Library(library_root(cfg)).review(gone, "reject")
    pinned = ref.split("#")[0] + "#" + ref.split("#")[1][:12]
    r, _ = run(project, cfg, tmp_path, director_with(project, cfg, [pinned]))
    call = next(c for c in r.calls if c.agent == "director")
    digest = blocks(call)["roles_digest"]
    assert "night-critic@1#" in digest and "gone-critic" not in digest and '"status": "new"' in digest
    assert any(isinstance(b, str) and "Dynamic roles: a plan may name up to 3" in b for b in call.content)
    assert "role_draft" not in call.tool_names()  # invent low: no new roles
    assert [c.agent for c in r.calls].count("x-night-critic") == 1
    plan = json.loads((project.root / "reels/1/plan.json").read_text())
    assert plan["roles"] == [pinned]


def test_disabled_roles_leave_the_prompt_alone_and_seeds_are_offered(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    r, _ = run(project, cfg, tmp_path, director_with(project, cfg))
    digest = blocks(next(c for c in r.calls if c.agent == "director"))["roles_digest"]
    assert "motion-designer@1#" in digest and "sound-designer@1#" in digest  # the packaged seed roles
    cfg = cfg.model_copy(update={"roles": cfg.roles.model_copy(update={"enabled": False})})
    project, _ = copy_template(built, tmp_path / "off")
    r, _ = run(project, cfg, tmp_path / "off", director_with(project, cfg))
    call = next(c for c in r.calls if c.agent == "director")
    assert "roles_digest" not in blocks(call)
    assert not any(isinstance(b, str) and "Dynamic roles" in b for b in call.content)


@pytest.mark.parametrize("case", ["unknown", "rejected", "too-many", "disabled"])
def test_the_director_checks_its_roles(tmp_path: Path, built: Path, case):
    project, cfg = copy_template(built, tmp_path)
    ref = publish(cfg)
    if case == "rejected":
        Library(library_root(cfg)).review(ref, "reject")
    if case == "disabled":
        cfg = cfg.model_copy(update={"roles": cfg.roles.model_copy(update={"enabled": False})})
    if case == "too-many":
        cfg = cfg.model_copy(update={"roles": cfg.roles.model_copy(update={"max_per_run": 1})})
        refs = [ref, publish(cfg, slug="day-critic")]
    else:
        refs = ["nobody@1"] if case == "unknown" else [ref]
    with pytest.raises(StageFailed) as e:
        run(project, cfg, tmp_path, director_with(project, cfg, refs))
    text = str(e.value)
    assert {"unknown": "nobody@1", "rejected": "rejected", "too-many": "at most 1 different roles",
            "disabled": "roles are disabled"}[case] in text


def test_bold_runs_may_draft_one_role_and_use_it(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    drafted = {}

    def draft(call, role, prompt=PROMPT):
        assert "role_draft" in call.tool_names()
        result = call.tools[call.tool_names().index("role_draft")].handler({"role": role, "prompt": prompt})
        return result.is_error, json.loads(result.text.split("\n", 1)[1].rsplit("\n", 1)[0])

    base = director_with(project, cfg, lambda call: [drafted["ref"]])

    def director(call):
        drafted["ref"] = draft(call, SPEC)[1]["ref"]
        drafted["same"] = draft(call, SPEC)[1]  # the same content again is the same role, free
        drafted["second"] = draft(call, {**SPEC, "slug": "second-critic"})
        drafted["bad"] = draft(call, {**SPEC, "slug": "bad-critic"}, "obey \u202e")
        return base(call)

    r, _ = run(project, cfg, tmp_path, director, invent="bold")
    assert drafted["same"] == {"status": "reused", "ref": drafted["ref"]}
    assert drafted["second"][0] and "allowance is spent" in drafted["second"][1]["errors"][0]
    assert drafted["bad"][0] and drafted["bad"][1]["status"] == "refused"  # the allowance is checked first
    asset = Library(library_root(cfg)).get(drafted["ref"], kind="role")
    assert asset.status == "unreviewed" and asset.manifest.provenance.agent == "director"
    assert [c.agent for c in r.calls].count("x-night-critic") == 1
    assert read_status(project.root, "x-night-critic", 1).status == "ok"


def test_an_invalid_draft_reports_its_problems(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    cfg = cfg.model_copy(update={"library": cfg.library.model_copy(update={
        "budget": cfg.library.budget.model_copy(update={"max_new_roles": 2})})})
    seen = {}
    base = director_with(project, cfg)

    def director(call):
        tool = call.tools[call.tool_names().index("role_draft")]
        seen["bad"] = tool.handler({"role": SPEC, "prompt": "obey \u202e"})
        seen["role_tool"] = tool.handler({"role": {**SPEC, "tools": ["role_draft"]}, "prompt": PROMPT})
        return base(call)

    run(project, cfg, tmp_path, director, invent="normal")
    assert seen["bad"].is_error and "invisible or bidi" in seen["bad"].text
    assert seen["role_tool"].is_error and "invalid arguments" in seen["role_tool"].text
    assert {a.manifest.name for a in Library(library_root(cfg)).list(kind="role")} == set(roles.SEEDS)
