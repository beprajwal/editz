"""Dynamic roles as agents (spec §9): the binding kinds, the system prompt, the role's tools, its output contract
check, the FakeRunner dry run (gate G1 for roles) and publishing.

A role call is an ordinary AgentRequest: agent `x-<slug>`, one binding kind per output contract (`role_<output>`),
the role's tools bound like a built-in agent's, so every runner (sdk in process, claude-code/codex/interactive
through `editz mcp-serve`) serves exactly the same tools and checks.
"""
import json
import tempfile
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ValidationError

from editz.agents.binding import Binding, Bound, binder
from editz.agents.prompting import load_prompt
from editz.agents.runner import AgentRequest, FakeRunner, ToolSpec, errors_of, run_agent, submit
from editz.agents.usage import Ledger
from editz.assetlib.models import Manifest, Provenance
from editz.assetlib.roles import (AUTHORABLE, CONTRACT_TEXT, CONTRACTS, ROLE_TOOLS, AddCue, AddEffect, AddGraphic,
                                  AddRecipe, AddSfx, AssetRequestsOutput, NotesOutput, PlanPatchOutput, RoleSpec,
                                  SfxCuesOutput, load_role, minimal_output, role_manifest, role_payload, role_tags,
                                  static_report)
from editz.assetlib.store import LibraryError

ROLE_AGENT = "x"  # binding kinds of dynamic roles are registered under this agent; calls use "x-<slug>"
KINDS = {"plan-patch": "role_plan_patch", "asset-requests": "role_asset_requests", "sfx-cues": "role_sfx_cues",
         "notes": "role_notes"}
SUBMIT_HELP = "Submit your whole result for your role's output contract (see the end of your instructions)."
REF_KINDS = {AddEffect: "effect", AddSfx: "sound", AddRecipe: "recipe"}


@dataclass(frozen=True)
class LoadedRole:
    ref: str  # name@version#hash
    spec: RoleSpec
    prompt: str
    status: str

    @property
    def agent(self) -> str:
        return self.spec.agent


def load(library, ref: str, allow_deleted: bool = False) -> LoadedRole:
    """A role from the library: verified bytes, offered status (rejected/deleted roles never load)."""
    asset = library.get(ref, kind="role", allow_deleted=allow_deleted)
    spec, prompt = load_role(asset.payload())
    if spec.slug != asset.manifest.name:
        raise LibraryError(f"role {ref}: slug differs from its asset name")
    return LoadedRole(asset.ref, spec, prompt, asset.status)


def instructions(spec: RoleSpec, prompt: str) -> str:
    """The role's system prompt: editz's shared rules first, then the role's own prompt as a section, then its
    fixed output contract. The role prompt can't replace or follow the contract."""
    head = (f"You are editz's {spec.title}, a dynamic specialist role (agent x-{spec.slug}): {spec.what}. You run "
            f"once per reel at the {spec.hook} hook. A program applies your result only through your output "
            "contract, re-checks the plan, and drops anything the checks refuse.")
    return "\n\n".join([load_prompt("_common").strip(), head, "## Your role\n\n" + prompt.strip(),
                        "## Output contract (fixed by editz)\n\n" + CONTRACT_TEXT[spec.output]]) + "\n"


def tool_names(spec: RoleSpec) -> list[str]:
    """The role's tools in ROLE_TOOLS order (stable across exports)."""
    return [t for t in ROLE_TOOLS if t in spec.tools]


# ---- the contract check (structure, ids and refs; #108 applies a plan-patch and re-runs check_plan) ---------


def _op_errors(op, clips: set[str], library, placeholders: set[str]) -> list[str]:
    from editz.edit import Graphic, TextCue

    errors = []
    if isinstance(op, AddEffect) and op.clip not in clips:
        errors.append(f"add_effect: unknown clip {op.clip!r}")
    if isinstance(op, AddRecipe):
        errors += [f"add_recipe {op.id}: unknown clip {c!r}" for c in op.bind.values() if c not in clips]
    if isinstance(op, AddGraphic):
        try:
            Graphic.model_validate_json(json.dumps(op.graphic))
        except ValidationError as e:
            errors += [f"add_graphic: {m}" for m in errors_of(e, 4)]
    if isinstance(op, AddCue):
        try:
            TextCue.model_validate_json(json.dumps(op.cue))
        except ValidationError as e:
            errors += [f"add_cue: {m}" for m in errors_of(e, 4)]
    kind = next((k for cls, k in REF_KINDS.items() if isinstance(op, cls)), None)
    if kind is not None:
        use = op.use if isinstance(op, AddEffect) else op.sound if isinstance(op, AddSfx) else op.recipe
        if use.ref.startswith("new:"):
            if use.ref[4:] not in placeholders:
                errors.append(f"{op.op}: placeholder {use.ref} names no request or saved draft")
        elif library is not None:
            try:
                library.get(use.ref, kind=kind)
            except (ValueError, OSError) as e:
                errors.append(f"{op.op}: {use.ref}: {str(e)[:200]}")
    return errors


def contract_errors(out: BaseModel, clips: list[str], library=None, placeholders: set[str] = frozenset()) -> list[str]:
    ids = set(clips)
    if isinstance(out, NotesOutput):
        return [f"by_clip: unknown clip {c!r}" for c in out.by_clip if c not in ids]
    if isinstance(out, SfxCuesOutput):
        ops = out.cues
    elif isinstance(out, AssetRequestsOutput):
        ops = out.ops
        placeholders = set(placeholders) | {r.id for r in out.requests}
        library_ok = []
        for r in out.requests:
            if library is not None:
                try:
                    library.get(r.fallback_ref, kind=r.kind)
                except (ValueError, OSError) as e:
                    library_ok.append(f"request {r.id}: fallback_ref {r.fallback_ref}: {str(e)[:200]}")
        return library_ok + [e for op in ops for e in _op_errors(op, ids, library, placeholders)]
    else:
        ops = out.ops
    return [e for op in ops for e in _op_errors(op, ids, library, placeholders)]


# ---- binding kinds ----------------------------------------------------------------------------------------


def _media_tools(ctx, tctx, spec: RoleSpec, params: dict) -> list[ToolSpec]:
    """The non-library tools the role lists, bound to its reel the way the built-in agents bind them."""
    from editz.agents.director import PlanChecker
    from editz.agents.stills import StitchedClip
    from editz.agents.tools import (DOCS, beats_tool, check_tool, look_preview_tool, stitched_view_tool,
                                    text_preview_tool)
    from editz.edit import ReelPlan

    tracks = {k: Path(v) for k, v in params.get("tracks", {}).items()}
    stills = {k: Path(v) for k, v in params.get("stills", {}).items()}
    out = {}
    if "beats" in spec.tools:
        out["beats"] = beats_tool(tctx, tracks)
    if "stitched_view" in spec.tools:
        clips = {k: StitchedClip(**v) for k, v in params.get("stitched", {}).items()}
        out["stitched_view"] = stitched_view_tool(tctx, clips, params.get("formats") or None)
    if "look_preview" in spec.tools:
        out["look_preview"] = look_preview_tool(tctx, stills)
    if "text_preview" in spec.tools:
        out["text_preview"] = text_preview_tool(tctx, stills)
    if "check_plan" in spec.tools:
        checker = PlanChecker(ctx, tracks, [params["reel"]], {}, 0)
        out["check_plan"] = check_tool("check_plan", DOCS["check_plan"], ReelPlan, checker.dry_run, tctx)
    return [out[n] for n in tool_names(spec) if n in out]


def _bind(ctx, tctx, params: dict, output: str) -> Bound:
    from editz.agents.library_tools import authoring_tools, library_for, session_for
    from editz.agents.tools import static_spec

    library = library_for(ctx)
    role = load(library, params["ref"])
    if role.spec.output != output:
        raise ValueError(f"role {role.ref} answers {role.spec.output}, not {output}")
    names = tool_names(role.spec)
    clips = list(params.get("clips", []))
    if params.get("dry_run"):
        tools = [static_spec(n) for n in names]
        session = None
    else:
        lib_names = [n for n in names if n.startswith(("library_", "asset_"))]
        kinds = sorted(set(role.spec.owns_kinds) & AUTHORABLE)
        session = session_for(ctx, params["scope_id"], agent=role.agent, call_id=params["call_id"],
                              kinds=kinds or ("effect",), reel=params.get("reel"))
        by_name = {t.name: t for t in [*_media_tools(ctx, tctx, role.spec, params),
                                       *authoring_tools(session, tctx, lib_names)]}
        tools = [by_name[n] for n in names]

    def check(out: BaseModel) -> list[str]:
        saved = set()
        if session is not None:
            saved = {r["request_id"] for r in _saved_drafts(session)}
        return contract_errors(out, clips, None if params.get("dry_run") else library, saved)

    return Bound(CONTRACTS[output], tools, check, role)


def _saved_drafts(session) -> list[dict]:
    """Drafts this role call queued with asset_save(request_id=...): their ids are the `new:<id>` placeholders a
    plan-patch may use; the controller publishes them after visual QA (or drops the ops that use them)."""
    with session._locked() as state:
        return [{"draft_id": d, "request_id": r["request_id"], "status": r["status"]}
                for d, r in sorted(state["drafts"].items())
                if r.get("request_id") and r["status"] in {"pending_qa", "publishing", "published", "reused"}]


@binder(KINDS["plan-patch"], ROLE_AGENT, PlanPatchOutput, ROLE_TOOLS)
def bind_plan_patch(ctx, tctx, params):
    return _bind(ctx, tctx, params, "plan-patch")


@binder(KINDS["asset-requests"], ROLE_AGENT, AssetRequestsOutput, ROLE_TOOLS)
def bind_asset_requests(ctx, tctx, params):
    return _bind(ctx, tctx, params, "asset-requests")


@binder(KINDS["sfx-cues"], ROLE_AGENT, SfxCuesOutput, ROLE_TOOLS)
def bind_sfx_cues(ctx, tctx, params):
    return _bind(ctx, tctx, params, "sfx-cues")


@binder(KINDS["notes"], ROLE_AGENT, NotesOutput, ROLE_TOOLS)
def bind_notes(ctx, tctx, params):
    return _bind(ctx, tctx, params, "notes")


# ---- G1: the dry run -------------------------------------------------------------------------------------------

REFERENCE_CLIPS = [f"r{i:02d}" for i in range(1, 13)]  # the reference reel fixture: 12 clips on a 120 BPM grid


def dry_run(spec: RoleSpec, prompt: str) -> dict:
    """Bind the role's request (system prompt, its tools' schemas, its output contract) against the reference reel
    and play a FakeRunner session that submits the contract's minimal answer. Passes when the submission is
    accepted; no model, no media, no network."""
    from editz.agents.tools import static_spec

    try:
        output = CONTRACTS[spec.output]
        tools = [static_spec(n) for n in tool_names(spec)]
        req = AgentRequest(agent=spec.agent, stage=spec.agent, reel=1, model="dry-run", effort="low",
                           max_turns=spec.budget.max_turns, max_usd=spec.budget.max_usd,
                           max_images=spec.budget.max_images, timeout_s=spec.budget.timeout_s,
                           system=instructions(spec, prompt), content=["<task>\ndry run\n</task>"], output=output,
                           submit_help=SUBMIT_HELP, tools=tools,
                           check=lambda out: contract_errors(out, REFERENCE_CLIPS))
        with tempfile.TemporaryDirectory(prefix="editz-role-dry-") as tmp:
            ledger = Ledger(Path(tmp) / "usage.json", 1.0)
            runner = FakeRunner({spec.agent: [submit(minimal_output(spec.output))]}, cost_usd=0.0)
            run_agent(req, runner, ledger, Path(tmp) / "call")
        return {"passed": True, "contract": spec.output, "tools": tool_names(spec),
                "system_bytes": len(req.system.encode())}
    except Exception as e:  # noqa: BLE001 - any failure to bind is the gate's verdict, reported, never raised
        return {"passed": False, "contract": spec.output, "error": f"{type(e).__name__}: {str(e)[:500]}"}


def validate(manifest: Manifest, payload: dict[str, bytes], *, allow_tier2: bool = False) -> dict:
    """validation.json for a role: G0 (lint) and G1 (dry run)."""
    try:
        spec, prompt = load_role(payload)
        g1 = dry_run(spec, prompt)
    except (ValueError, UnicodeError) as e:
        g1 = {"passed": False, "error": str(e)[:500]}
    return static_report(manifest, payload, allow_tier2=allow_tier2, dry_run=g1)


def publish(library, spec: RoleSpec, prompt: str, provenance: Provenance, *, allow_tier2: bool = False,
            moods: list[str] | None = None):
    """Validate and publish a role as `unreviewed` (global library). Returns (StoredAsset | None, report)."""
    manifest = role_manifest(spec, prompt, provenance, tags=role_tags(spec), moods=moods)
    payload = role_payload(spec, prompt)
    report = validate(manifest, payload, allow_tier2=allow_tier2)
    if not report["passed"]:
        return None, report
    return library.publish_global(manifest, payload, report), report
