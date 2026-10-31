"""Dynamic roles as agents (spec §9): the binding kinds, the system prompt, the role's tools, its output contract
check, the FakeRunner dry run (gate G1 for roles) and publishing.

A role call is an ordinary AgentRequest: agent `x-<slug>`, one binding kind per output contract (`role_<output>`),
the role's tools bound like a built-in agent's, so every runner (sdk in process, claude-code/codex/interactive
through `editz mcp-serve`) serves exactly the same tools and checks.
"""
import hashlib
import json
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel, ValidationError
from pydantic import Field as PydanticField

from editz.agents.binding import Binding, Bound, binder
from editz.agents.prompting import load_prompt
from editz.agents.runner import AgentRequest, FakeRunner, ToolSpec, errors_of, run_agent, submit
from editz.agents.usage import Ledger
from editz.assetlib.models import STRICT, Manifest, Provenance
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


HOOK_ANCHOR = {"after-director": "director", "after-cameraman": "cameraman", "after-colorist-look": "colorist-look",
               "before-qa": "compose"}  # the built-in stage each hook runs after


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
                from editz.assetlib.builtins import get_or_seed
                get_or_seed(library, use.ref, kind=kind)  # built-ins (glow@1, ...) are seeded on first use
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
        if not ctx.cfg.roles.allow_tier2:
            session.tier2 = False  # Tier 2 drafts (engine python) only with [roles] allow_tier2
        by_name = {t.name: t for t in [*_media_tools(ctx, tctx, role.spec, params),
                                       *authoring_tools(session, tctx, lib_names)]}
        tools = [by_name[n] for n in names]

    def check(out: BaseModel) -> list[str]:
        saved = set()
        if session is not None:
            saved = {r["request_id"] for r in _saved_drafts(session)}
        return contract_errors(out, clips, None if params.get("dry_run") else library, saved)

    return Bound(CONTRACTS[output], tools, check, RoleState(role, session))


@dataclass
class RoleState:
    """What a stage reads back after acceptance: the role and its authoring session (None in a dry run)."""

    role: LoadedRole
    session: object = None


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


# ---- the run: selection, scheduling inputs, budget share, calls ------------------------------------------------


def agent_config(cfg, spec: RoleSpec):
    """The AgentConfig a role call runs with: its model alias mapped through [roles.models], its budget."""
    from editz.config import AgentConfig

    b = spec.budget
    return AgentConfig(model=getattr(cfg.roles.models, spec.model), effort=cfg.roles.effort, max_turns=b.max_turns,
                       max_images=b.max_images, max_usd=b.max_usd, timeout_s=b.timeout_s,
                       codex_model=cfg.roles.codex_model)


@dataclass
class Selection:
    """The roles this run runs (at most [roles] max_per_run distinct roles), per reel, and why others don't."""

    by_reel: dict[int, list[LoadedRole]] = field(default_factory=dict)
    skipped: list[str] = field(default_factory=list)

    def agents(self) -> dict[str, LoadedRole]:
        return {r.agent: r for roles in self.by_reel.values() for r in roles}

    def at(self, reel: int, hook: str) -> list[LoadedRole]:
        """A hook's roles on a reel, ordered by name (two roles on one hook run one after the other)."""
        return sorted((r for r in self.by_reel.get(reel, []) if r.spec.hook == hook), key=lambda r: r.spec.slug)


def select(ctx, plans: dict) -> Selection:
    """The plans' `roles`, loaded and verified once per run: the first max_per_run distinct roles (reel order) run;
    a rejected, deleted or broken role, a second version of a running role, or one over the cap is skipped."""
    from editz.agents.library_tools import library_for
    from editz.assetlib.models import parse_ref

    out = Selection()
    if not ctx.cfg.roles.enabled:
        out.skipped += [f"reel {r}: role {ref} skipped: [roles] enabled = false" for r, p in sorted(plans.items())
                        for ref in p.roles]
        return out
    library, chosen = None, {}
    for reel, plan in sorted(plans.items()):
        out.by_reel[reel] = []
        for ref in plan.roles:
            name = parse_ref(ref).name
            if name not in chosen:
                if len(chosen) >= ctx.cfg.roles.max_per_run:
                    out.skipped.append(f"reel {reel}: role {ref} skipped: at most {ctx.cfg.roles.max_per_run} "
                                       "roles run per run")
                    continue
                library = library or library_for(ctx)
                try:
                    chosen[name] = load(library, ref)
                except (ValueError, OSError) as e:
                    chosen[name] = None
                    out.skipped.append(f"reel {reel}: role {ref} skipped: {str(e)[:300]}")
            role = chosen[name]
            if role is None:
                continue
            if not _same(role.ref, ref):
                out.skipped.append(f"reel {reel}: role {ref} skipped: this run already runs {role.ref}")
                continue
            out.by_reel[reel].append(role)
    for agent, role in out.agents().items():
        ctx.role_agents[agent] = agent_config(ctx.cfg, role.spec)
    return out


def _same(full: str, ref: str) -> bool:
    from editz.assetlib.models import parse_ref

    a, b = parse_ref(full), parse_ref(ref)
    return a.name == b.name and a.version == b.version and (b.hash_prefix is None or
                                                           (a.hash_prefix or "").startswith(b.hash_prefix))


def plan_sha(plan) -> str:
    """The edit a role worked on: the plan without what later stages fill in (stitched frames, the look and the
    Colorist's filters, extra output formats, compose's text placements), so only a new edit (the Director again,
    or a hand edit) changes it."""
    data = plan.model_dump(mode="json")
    for key in ("look", "filters", "formats"):
        data.pop(key, None)
    for clip in data["clips"]:
        clip.pop("stitched", None)
    for cue in data["cues"]:
        cue.pop("placed", None)
        cue.pop("placements", None)
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:16]


def result_path(ctx, reel: int, slug: str) -> Path:
    from editz.reel import reel_dir

    return reel_dir(ctx.project, reel) / "roles" / f"{slug}.json"


def load_result(ctx, reel: int, role: LoadedRole) -> dict | None:
    path = result_path(ctx, reel, role.spec.slug)
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("role") == role.ref else None


class RoleSpend:
    """All role calls of one semantic run together may spend [roles] max_usd_share of max_usd_per_run, across
    resumed processes (persisted next to the run's authoring state)."""

    def __init__(self, ctx):
        scope = hashlib.sha256(ctx.authoring_scope_id.encode()).hexdigest()[:32]
        self.path = ctx.project.root / "authoring" / scope / "roles-spend.json"
        self.cap = round(ctx.cfg.roles.max_usd_share * ctx.cfg.agents.max_usd_per_run, 6)

    def _calls(self) -> dict[str, float]:
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {}
        return {k: float(v) for k, v in data.get("calls", {}).items()} if isinstance(data, dict) else {}

    def remaining(self) -> float:
        return max(0.0, self.cap - sum(self._calls().values()))

    def record(self, key: str, cost: float) -> None:
        from editz.fsutil import write_json

        calls = self._calls()
        calls[key] = round(calls.get(key, 0.0) + cost, 6)
        write_json(self.path, {"version": 1, "cap": self.cap, "calls": calls})


def _stills(ctx, reel: int, plan, pairs, limit: int) -> dict[str, Path]:
    """One still per clip (evenly picked, at most `limit`): reframed frames once they exist, else proxy views."""
    from editz.agents import scout
    from editz.agents.stills import proxy_still, reframed_still
    from editz.reel import reel_dir
    from editz.reframe import load_reframed

    if limit < 1:
        return {}
    n = min(limit, len(plan.clips))
    picks = sorted({round(i * (len(plan.clips) - 1) / max(1, n - 1)) for i in range(n)})
    out_dir = reel_dir(ctx.project, reel) / "stills" / "roles"
    try:
        gen, meta = load_reframed(ctx.project, reel)
    except (ValueError, OSError, KeyError):
        gen, meta = None, None
    stills = {}
    for i in picks:
        c = plan.clips[i]
        m = meta["clips"].get(c.id) if meta else None
        if m is not None:
            stills[f"still-{c.id}"] = reframed_still(gen / m["file"], m["frames"] / m["fps"] / 2,
                                                     out_dir / f"{c.id}.png")
        elif c.in_s is not None and c.out_s is not None:
            yaw, pitch = scout.hint_for(pairs, c.source, c.in_s, c.out_s)
            stills[f"still-{c.id}"] = proxy_still(ctx.project, c.source, (c.in_s + c.out_s) / 2, yaw, pitch,
                                                  out_dir / f"{c.id}.jpg", size=(320, 568))
    return stills


def _draft_sheet(ctx, reel: int, plan, limit: int) -> list[tuple[float, Path]]:
    from editz.agents.stills import sample_video
    from editz.compose import load_draft
    from editz.reel import reel_dir

    gen, report = load_draft(ctx.project, reel, plan.aspect)
    duration = float(report.get("duration_s") or ctx.opts.length_s)
    return sample_video(gen / "draft.mp4", duration, 1.0, 270, min(6, limit),
                        reel_dir(ctx.project, reel) / "stills" / "roles-draft")


def _content(ctx, role: LoadedRole, reel: int, plan, pairs, scout_file, stills, sheet, digest) -> list:
    from editz.agents.prompting import image, task, untrusted

    spec = role.spec
    clips = [{"id": c.id, "source": c.source, "in_s": c.in_s, "out_s": c.out_s, "intent": c.intent}
             for c in plan.clips]
    content = [task(f"Do your role ({spec.title}) on reel {reel} at the {spec.hook} hook, then submit your "
                    f"{spec.output} result. Clip ids: {', '.join(c.id for c in plan.clips)}. Use only your tools.")]
    content.append(untrusted("plan", plan.model_dump(mode="json")) if "plan" in spec.inputs
                   else untrusted("clips", clips))
    if "beats" in spec.inputs:
        from editz.agents import director
        from editz.config import music_root

        tracks = director.allowed_tracks(ctx)
        if plan.music.track in tracks:
            info = director.beats_for(tracks[plan.music.track], director.cache_dir(music_root(ctx.cfg)),
                                      backend=ctx.cfg.music.beat_backend)
            end = plan.music.start_s + ctx.opts.length_s + 5
            window = lambda xs: [round(x, 3) for x in xs if plan.music.start_s <= x <= end]  # noqa: E731
            content.append(untrusted("beats", {"track": plan.music.track, "bpm": info.bpm,
                                               "track_start_s": plan.music.start_s, "beats": window(info.beats),
                                               "downbeats": window(info.downbeats), "drops": window(info.drops)}))
    if "scout" in spec.inputs and scout_file is not None:
        ids = {c.id for c, _ in pairs}
        content.append(untrusted("scout", [i.model_dump(mode="json") for i in scout_file.items
                                           if i.candidate in ids][:40]))
    if "library-digest" in spec.inputs:
        content.append(untrusted("library_digest", digest))
    content += [image(p, sid) for sid, p in stills.items()] if "reel-stills" in spec.inputs else []
    content += [image(p, f"draft at {t:g}s") for t, p in sheet]
    return content


def run_stage(ctx, role: LoadedRole, reel: int, plan, pairs=(), scout_file=None, save_to: Path | None = None) -> dict | str:
    """One role call on one reel. Returns the saved result, or why the role was skipped (a str): a dynamic role
    never fails the run. Waiting for an interactive session (AwaitingAgent) is raised as usual."""
    from editz.agents.binding import Binding
    from editz.agents.director import allowed_tracks
    from editz.agents.library_tools import session_for
    from editz.agents.stills import StitchedClip
    from editz.fsutil import write_json
    from editz.probe import load_probe
    from editz.reel import resolve_clip

    spec, spend = role.spec, RoleSpend(ctx)
    left = spend.remaining()
    if left < 0.01:
        return f"the roles' budget share is spent (${spend.cap:.2f}, [roles] max_usd_share)"
    ctx.role_agents[role.agent] = agent_config(ctx.cfg, spec)
    stills = _stills(ctx, reel, plan, pairs, spec.budget.max_images // 2) \
        if {"reel-stills"} & set(spec.inputs) or {"look_preview", "text_preview"} & set(spec.tools) else {}
    sheet = _draft_sheet(ctx, reel, plan, spec.budget.max_images - len(stills) * ("reel-stills" in spec.inputs)) \
        if "draft-sheet" in spec.inputs else []
    stitched = {}
    if "stitched_view" in spec.tools:
        probe = load_probe(ctx.project)
        for c in plan.clips:
            inp = resolve_clip(ctx.project, c, probe)
            stitched[c.id] = {"key": inp.key, "fps": inp.fps, "f0": inp.f0, "f1": inp.f1}
        StitchedClip(**next(iter(stitched.values())))  # the shape the binder rebuilds
    call_id = f"{role.agent}:{reel}:" + hashlib.sha256(role.ref.encode()).hexdigest()[:16]
    params = {"ref": role.ref, "reel": reel, "scope_id": ctx.authoring_scope_id, "call_id": call_id,
              "clips": [c.id for c in plan.clips], "formats": plan.outputs(),
              "tracks": {k: str(v) for k, v in allowed_tracks(ctx).items()} if {"beats", "check_plan"} & set(spec.tools)
              else {}, "stills": {k: str(v) for k, v in stills.items()}, "stitched": stitched}
    digest = []
    if "library-digest" in spec.inputs:
        kinds = sorted((set(spec.owns_kinds) & AUTHORABLE) or {"effect", "transition", "filter", "graphic"})
        digest = session_for(ctx, ctx.authoring_scope_id, agent=role.agent, call_id=call_id + ":digest",
                             kinds=kinds).snapshot_digest(call_id, kinds=kinds, text=ctx.opts.brief)
    export_to_workspace(ctx, role)
    content = _content(ctx, role, reel, plan, pairs, scout_file, stills, sheet, digest)
    req, bound = ctx.bound(role.agent, None, role.agent, reel, content, Binding(KINDS[spec.output], params),
                           SUBMIT_HELP, system=instructions(spec, role.prompt))
    req.max_usd = round(min(req.max_usd, left), 4)
    before = ctx.ledger.data.by_agent.get(role.agent, 0.0) if ctx.ledger is not None else 0.0
    try:
        out = ctx.call(req)
    finally:
        if ctx.ledger is not None:
            spend.record(call_id, ctx.ledger.data.by_agent.get(role.agent, 0.0) - before)
    data, dropped = finalize(ctx, bound.state, out, reel)
    result = {"version": 1, "role": role.ref, "agent": role.agent, "hook": spec.hook, "reel": reel,
              "plan_sha": plan_sha(plan), "output": spec.output, "result": data, "dropped": dropped,
              "applied": False}
    write_json(save_to or result_path(ctx, reel, spec.slug), result)
    return result


def finalize(ctx, state: RoleState, out: BaseModel, reel: int) -> tuple[dict, list[str]]:
    """Publish the drafts the role saved for its `new:<id>` placeholders (visual QA, like every authored asset)
    and pin them; an op whose draft doesn't publish is dropped (and reported), never the whole result."""
    data = out.model_dump(mode="json")
    if isinstance(out, (NotesOutput, AssetRequestsOutput)) or state.session is None:
        return data, []
    from editz.agents.colorist import _finish_asset

    key = "ops" if isinstance(out, PlanPatchOutput) else "cues"
    drafts = {d["request_id"]: d["draft_id"] for d in _saved_drafts(state.session)}
    pinned, dropped, ops = {}, [], []
    for op in data[key]:
        use = op.get("use") or op.get("sound") or op.get("recipe") or {}
        ref = use.get("ref", "")
        if ref.startswith("new:"):
            rid = ref[4:]
            if rid not in pinned:
                try:
                    done = _finish_asset(ctx, state.session, drafts[rid], reel)
                    pinned[rid] = done["ref"] if done.get("status") in {"published", "reused"} else None
                except (ValueError, OSError, KeyError) as e:
                    pinned[rid] = None
                    dropped.append(f"{ref}: {str(e)[:200]}")
            if pinned[rid] is None:
                dropped.append(f"{op['op']} using {ref}: its draft was not published")
                continue
            use["ref"] = pinned[rid]
        ops.append(op)
    data[key] = ops
    return data, dropped


# ---- the Director: the roles digest, role selection checks and role_draft ----------------------------------------

STATUS_RANK = {"favourite": 0, "kept": 1, "unreviewed": 2}


def digest(ctx) -> list[dict]:
    """The roles offered to the Director (favourite, kept, then new; at most [roles] digest_limit, never more
    than 20): what each does, where it runs and what it may touch. Shown inside <untrusted_data>."""
    from editz.agents.library_tools import library_for

    if not ctx.cfg.roles.enabled or ctx.cfg.roles.max_per_run < 1:
        return []
    library = library_for(ctx)
    seed(library)
    rows = []
    for asset in library.list(kind="role"):
        try:
            spec, _ = load_role(asset.payload())
        except (ValueError, OSError):
            continue
        rows.append({"ref": asset.ref.split("#")[0] + "#" + asset.manifest.content_sha256[:12],
                     "title": spec.title, "what": spec.what, "hook": spec.hook, "output": spec.output,
                     "tools": tool_names(spec), "owns_kinds": spec.owns_kinds, "model": spec.model,
                     "status": "new" if asset.status == "unreviewed" else asset.status,
                     "_rank": (STATUS_RANK.get(asset.status, 3), asset.manifest.name, -asset.manifest.version)})
    rows.sort(key=lambda r: r["_rank"])
    seen, out = set(), []
    for row in rows:
        name = row["ref"].split("@")[0]
        if name in seen:
            continue  # the best-ranked version of each role
        seen.add(name)
        out.append({k: v for k, v in row.items() if k != "_rank"})
    return out[:min(20, ctx.cfg.roles.digest_limit)]


def draft_allowance(ctx) -> int:
    """New roles the Director may draft this run: none unless roles are enabled; [library.budget] max_new_roles
    under invent=normal (default 0), at least 1 under bold, none under low/off."""
    if not ctx.cfg.roles.enabled or ctx.cfg.roles.max_per_run < 1:
        return 0
    level = ctx.authoring_invention
    if level == "bold":
        return max(1, ctx.cfg.library.budget.max_new_roles)
    return ctx.cfg.library.budget.max_new_roles if level == "normal" else 0


GUIDE = """Dynamic roles: a plan may name up to {cap} specialist roles from roles_digest in `roles` (refs as given,
at most {cap} different roles across all reels). Each runs once per reel at its hook (after-director,
after-cameraman, after-colorist-look or before-qa) and returns its fixed output (plan-patch additions, asset
requests, sfx cues or notes), which editz checks before using. Pick a role only when its `what` clearly helps this
brief; most reels need none.{draft}"""
DRAFT_GUIDE = """
You may also draft {n} new role(s) with role_draft when no listed role fits and the brief needs a specialist:
give `role` (slug, title <= 40, what <= 160, hook, inputs, tools from: {tools}, output, owns_kinds (only
transition, effect, filter or graphic, and only with asset_* tools), model haiku|sonnet|opus, budget) and a
Markdown `prompt` of at most 6 KB that says what the role looks for and what it adds. role_draft validates and
saves it; then put the returned ref in the plan's `roles`. Roles can't create roles."""


def director_guide(ctx, allowance: int) -> str | None:
    if not ctx.cfg.roles.enabled or ctx.cfg.roles.max_per_run < 1:
        return None
    draft = DRAFT_GUIDE.format(n=allowance, tools=", ".join(ROLE_TOOLS)) if allowance else ""
    return GUIDE.format(cap=ctx.cfg.roles.max_per_run, draft=draft)


def plan_errors(ctx, plans: list) -> list[str]:
    """The Director's role checks: roles enabled, every ref an offered role, at most max_per_run roles."""
    from editz.agents.library_tools import library_for
    from editz.assetlib.models import parse_ref

    used = [(p.reel, ref) for p in plans for ref in p.roles]
    if not used:
        return []
    if not ctx.cfg.roles.enabled:
        return ["roles are disabled ([roles] enabled = false): leave `roles` empty"]
    errors, names, library = [], {}, library_for(ctx)
    for reel, ref in used:
        try:
            load(library, ref)
        except (ValueError, OSError) as e:
            errors.append(f"reel {reel}: role {ref}: {str(e)[:200]}")
        name = parse_ref(ref).name
        if names.setdefault(name, ref) != ref:
            errors.append(f"reel {reel}: role {name} is used in two versions ({names[name]}, {ref}); use one")
    if len(names) > ctx.cfg.roles.max_per_run:
        errors.append(f"at most {ctx.cfg.roles.max_per_run} different roles per run; the plans use {len(names)}")
    return errors


class RoleDraftArgs(BaseModel):
    model_config = STRICT

    role: RoleSpec
    prompt: str = PydanticField(min_length=1, max_length=8000)


def drafted_path(ctx) -> Path:
    scope = hashlib.sha256(ctx.authoring_scope_id.encode()).hexdigest()[:32]
    return ctx.project.root / "authoring" / scope / "roles-drafted.json"


def drafted(ctx) -> list[str]:
    try:
        data = json.loads(drafted_path(ctx).read_text())
    except (OSError, ValueError):
        return []
    return [r for r in data.get("refs", []) if isinstance(r, str)] if isinstance(data, dict) else []


def draft_role(ctx, args: RoleDraftArgs, allowance: int) -> dict:
    """role_draft: G0 + dry run, then publish as unreviewed (counted against the run's role allowance; the same
    content again is the same role and costs nothing)."""
    from editz.agents.library_tools import _request_text, library_for
    from editz.fsutil import write_json

    library = library_for(ctx)
    provenance = Provenance(origin="agent", agent="director", project=ctx.project.name, run=ctx.authoring_scope_id,
                            request=_request_text(f"role {args.role.slug}: {args.role.what}"))
    manifest = role_manifest(args.role, args.prompt, provenance, tags=role_tags(args.role))
    for asset in library.list(kind="role", include_unavailable=True):
        if asset.manifest.content_sha256 == manifest.content_sha256:
            library.get(asset.ref)  # refuses a rejected or deleted copy
            return {"status": "reused", "ref": asset.ref}
    done = drafted(ctx)
    if len(done) >= allowance:
        return {"status": "refused", "errors": [f"this run may draft {allowance} new role(s); "
                                                "the allowance is spent"]}
    asset, report = publish(library, args.role, args.prompt, provenance, allow_tier2=ctx.cfg.roles.allow_tier2)
    if asset is None:
        g0, g1 = report["gates"]["G0"], report["gates"]["G1"]
        return {"status": "invalid", "errors": g0.get("errors", []) + ([g1["error"]] if g1.get("error") else []),
                "warnings": g0.get("warnings", [])}
    write_json(drafted_path(ctx), {"version": 1, "refs": [*done, asset.ref]})
    export_to_workspace(ctx, load(library, asset.ref))
    return {"status": "published", "ref": asset.ref, "warnings": report["gates"]["G0"]["warnings"],
            "note": "saved as a new (unreviewed) role; put the ref in the plan's roles to run it"}


def role_draft_tool(ctx, tctx, allowance: int) -> ToolSpec:
    from editz.agents.prompting import untrusted
    from editz.agents.runner import ToolResult
    from editz.agents.tools import DOCS, _tool

    def run(args: RoleDraftArgs) -> ToolResult:
        result = draft_role(ctx, args, allowance)
        return ToolResult(untrusted("role_draft", result), is_error=result["status"] in ("invalid", "refused"))

    return _tool("role_draft", DOCS["role_draft"], RoleDraftArgs, run, tctx)


def page_rows(ctx, selection: Selection, reels: list[int]) -> list[dict]:
    """The checkpoint pages' roles panel: each reel's roles, their status and their saved result (if any)."""
    rows = []
    for reel in reels:
        for role in sorted(selection.by_reel.get(reel, []), key=lambda r: (list(HOOK_ANCHOR).index(r.spec.hook),
                                                                            r.spec.slug)):
            saved = load_result(ctx, reel, role) or {}
            applied = []
            try:
                from editz.reel import reel_dir
                record = json.loads((reel_dir(ctx.project, reel) / "expansion.json").read_text())
                applied = [f"{o['op']} -> {', '.join(o.get('targets', []))}" for o in record.get("ops", [])
                           if o.get("source") == f"role {role.agent}"]
                saved.setdefault("dropped", [])
                saved["dropped"] = [*saved["dropped"], *(d["dropped"] for d in record.get("deferred", [])
                                                         if d.get("source") == f"role {role.agent}")]
            except (OSError, ValueError, KeyError, TypeError):
                pass
            rows.append({"applied": applied, "reel": reel, "ref": role.ref.split("#")[0], "title": role.spec.title,
                         "hook": role.spec.hook, "output": role.spec.output, "status": role.status,
                         "result": saved.get("result"), "dropped": saved.get("dropped", []),
                         "state": "" if saved else "not run yet"})
    return rows


def export_to_workspace(ctx, role: LoadedRole, root: Path | None = None) -> list[Path]:
    """Under the interactive runner, write the role's .claude/.codex definitions and its MCP server into the
    workspace at once (the folder `editz run` runs in, when it is one: it has .mcp.json or .claude/), so a session
    that loads new subagents can use them. Other runners don't need files."""
    from editz.agents import defs
    from editz.agents.library_tools import _runner_name
    from editz.fsutil import write_text_atomic

    if _runner_name(ctx, role.agent) != "interactive":
        return []
    root = root or Path.cwd()
    if not ((root / ".mcp.json").is_file() or (root / ".claude").is_dir()):
        return []
    offered = {**defs.library_roles(ctx.cfg), role.agent: role}
    files = defs.export(root, offered)
    wrote = []
    for path, text in files.items():
        if (path.name == ".mcp.json" or path.stem == f"editz-{role.agent}") and (
                not path.is_file() or path.read_text() != text):
            write_text_atomic(path, text)
            wrote.append(path)
    return wrote


# ---- seed roles (package resources, published into the library on first use) ------------------------------------

SEEDS = ("motion-designer", "sound-designer")


def seed_role(slug: str) -> tuple[RoleSpec, str]:
    from importlib import resources

    base = resources.files("editz.agents") / "seed_roles" / slug
    spec = RoleSpec.model_validate_json((base / "role.json").read_text(encoding="utf-8"))
    return spec, (base / "prompt.md").read_text(encoding="utf-8")


def seed(library) -> list[str]:
    """Publish the packaged seed roles into the shared library once (origin builtin, unreviewed). A seed whose
    name the library already has, in any state (a rejected seed stays rejected), is left alone."""
    from datetime import UTC, datetime

    from editz.assetlib.store import Library

    shared = Library(library.root, builtin_root=library.builtin_root, max_bytes=library.max_bytes)
    have = {a.manifest.name for a in shared.list(status="all", include_unavailable=True)}
    out = []
    for slug in SEEDS:
        if slug in have:
            continue
        spec, prompt = seed_role(slug)
        manifest = role_manifest(spec, prompt, Provenance(origin="builtin"), tags=role_tags(spec),
                                 created=datetime(2026, 10, 31, tzinfo=UTC))
        payload = role_payload(spec, prompt)
        report = validate(manifest, payload)
        if not report["passed"]:
            raise LibraryError(f"packaged seed role {slug} fails validation: {report['gates']}")
        with shared._locked():
            out.append(shared._publish(manifest, payload, report, trusted=True).ref)
    return out


EVAL_INPUTS = ("plan", "beats", "scout", "library-digest", "brief")  # what an eval plan has (no reel media)


def run_evals(ctx, plans: dict, refs: list[str] | None = None) -> list[dict]:
    """`editz agents eval --roles`: each seed role (or the given refs) on the Director eval plans, with the inputs an
    unrendered plan has. Per call: accepted, accepted on the first try, the result's size and contract problems,
    and the spend. Results go to runs/<ts>/eval/roles/, never into the project's reels."""
    from editz.agents.library_tools import library_for

    library = library_for(ctx)
    seed(library)
    picked = [load(library, ref) for ref in refs] if refs else [
        load(library, a.ref) for a in sorted(library.list(kind="role"), key=lambda a: -a.manifest.version)
        if a.manifest.name in SEEDS]
    seen, out = set(), []
    for role in picked:
        if role.spec.slug in seen:
            continue
        seen.add(role.spec.slug)
        spec = role.spec.model_copy(update={"inputs": [i for i in role.spec.inputs if i in EVAL_INPUTS]})
        trial = LoadedRole(role.ref, spec, role.prompt, role.status)
        for reel, plan in sorted(plans.items()):
            before, spent = len(ctx.ledger.data.calls), ctx.ledger.spent
            row = {"role": role.ref.split("#")[0], "reel": reel}
            try:
                res = run_stage(ctx, trial, reel, plan, save_to=ctx.run_dir / "eval" / "roles" /
                                f"{spec.slug}-reel-{reel}.json")
            except (ValueError, OSError, KeyError) as e:
                res = f"{type(e).__name__}: {str(e)[:300]}"
            except Exception as e:  # noqa: BLE001 - AgentFailed/BudgetExceeded: an eval records, never raises
                res = f"{type(e).__name__}: {str(e)[:300]}"
            calls = ctx.ledger.data.calls[before:]
            row.update(accepted=isinstance(res, dict), first_try=bool(calls) and calls[0].accepted,
                       usd=round(ctx.ledger.spent - spent, 4))
            if isinstance(res, dict):
                data = res["result"]
                row["items"] = len(data.get("ops") or data.get("cues") or data.get("requests") or [])
                row["dropped"] = len(res["dropped"])
            else:
                row["error"] = res
            out.append(row)
    return out
