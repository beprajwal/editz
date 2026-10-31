"""Dynamic roles (spec §9): a `role` asset is `payload/role.json` (a RoleSpec) plus `payload/prompt.md`.

A role is a specialist agent the Director drafts or selects. Its power is bounded by data, never by its prompt:
the tools are a subset of ROLE_TOOLS (no `role_draft`, so roles can't make roles), the output is one of four
fixed contracts, the budget is capped, and its prompt is linted (size, invisible characters, framing tags).
Everything here is static (G0) and binary-safe; the FakeRunner dry run that checks the contract binds lives in
editz/agents/roles.py.
"""
import json
import re
import unicodedata
from datetime import UTC, datetime
from typing import Annotated, Literal, Union

from pydantic import AfterValidator, BaseModel, Field, StringConstraints, ValidationError, model_validator

from editz.assetlib.canonical import canonical_json, content_sha256
from editz.assetlib.models import (STRICT, AssetName, Constraints, CostEstimate, Kind, Manifest, Provenance,
                                   Tag, _clean_text)
from editz.assetlib.plan import AssetRequest, AssetUse

ROLE_PREFIX = "x-"
MAX_PROMPT_BYTES = 6 * 1024
MAX_ROLES_PER_RUN = 3
MAX_ROLES_OFFERED = 20
DISCOVERY_TOOLS = ("library_search", "library_show")
AUTHORING_TOOLS = ("asset_schema", "asset_draft", "asset_preview", "asset_validate", "asset_save")
MEDIA_TOOLS = ("beats", "stitched_view", "look_preview", "text_preview", "check_plan")
ROLE_TOOLS = (*DISCOVERY_TOOLS, *AUTHORING_TOOLS, *MEDIA_TOOLS)  # submit_result is always added
HOOKS = ("after-director", "after-cameraman", "after-colorist-look", "before-qa")
OUTPUTS = ("plan-patch", "asset-requests", "sfx-cues", "notes")
INPUTS = ("plan", "beats", "reel-stills", "draft-sheet", "scout", "library-digest", "brief")
MODELS = ("haiku", "sonnet", "opus")
# The kinds a role may author this release (the authoring session's engines); never "role".
AUTHORABLE = frozenset({"transition", "effect", "filter", "graphic"})
# Tools a hook can't use: nothing is stitched before the per-reel stages.
HOOK_TOOLS = {"after-director": frozenset({"stitched_view", "look_preview"})}

ToolName = Literal["library_search", "library_show", "asset_schema", "asset_draft", "asset_preview",
                   "asset_validate", "asset_save", "beats", "stitched_view", "look_preview", "text_preview",
                   "check_plan"]
Hook = Literal["after-director", "after-cameraman", "after-colorist-look", "before-qa"]
Output = Literal["plan-patch", "asset-requests", "sfx-cues", "notes"]
Input = Literal["plan", "beats", "reel-stills", "draft-sheet", "scout", "library-digest", "brief"]
OneLine = Annotated[str, Field(min_length=1), AfterValidator(_clean_text)]
ClipId = Annotated[str, StringConstraints(strict=True, pattern=r"^[a-z0-9][a-z0-9_-]{0,31}$")]
Note = Annotated[str, Field(max_length=1000), AfterValidator(_clean_text)]


class RoleBudget(BaseModel):
    model_config = STRICT

    max_usd: Annotated[float, Field(gt=0, le=1.0)] = 0.25
    max_turns: Annotated[int, Field(ge=1, le=12)] = 8
    max_images: Annotated[int, Field(ge=0, le=24)] = 8
    timeout_s: Annotated[int, Field(ge=30, le=600)] = 300


class RoleSpec(BaseModel):
    model_config = STRICT

    slug: AssetName  # the agent id is "x-<slug>"
    title: Annotated[OneLine, Field(max_length=40)]
    what: Annotated[OneLine, Field(max_length=160)]  # one line, used in the .claude/.codex descriptions
    hook: Hook
    inputs: Annotated[list[Input], Field(max_length=6)]
    tools: Annotated[list[ToolName], Field(max_length=12)]
    output: Output
    owns_kinds: Annotated[list[Kind], Field(max_length=4)] = []
    model: Literal["haiku", "sonnet", "opus"] = "sonnet"
    budget: RoleBudget = RoleBudget()

    @model_validator(mode="after")
    def _consistent(self) -> "RoleSpec":
        for name, values in (("inputs", self.inputs), ("tools", self.tools), ("owns_kinds", self.owns_kinds)):
            if len(set(values)) != len(values):
                raise ValueError(f"{name} must not repeat")
        if "role" in self.owns_kinds:
            raise ValueError("a role can't own the role kind (roles never create roles)")
        return self

    @property
    def agent(self) -> str:
        return ROLE_PREFIX + self.slug


# ---- output contracts: fixed, no custom schemas -------------------------------------------------------------


class AddEffect(BaseModel):
    """Append a library effect to a clip's effect stack (applied after its built-in effects)."""

    model_config = STRICT
    op: Literal["add_effect"]
    clip: ClipId
    use: AssetUse


class AddGraphic(BaseModel):
    """Add a graphic overlay between two reel times (a library graphic ref or a built-in template)."""

    model_config = STRICT
    op: Literal["add_graphic"]
    graphic: dict  # an editz.edit.Graphic; validated against the plan's own model when the patch is applied


class AddCue(BaseModel):
    """Add a text cue (hook, caption or cta) between two reel times."""

    model_config = STRICT
    op: Literal["add_cue"]
    cue: dict  # an editz.edit.TextCue, validated like add_graphic


class AddSfx(BaseModel):
    """Place a library sound at a reel time or anchor ("cut:c04", "beat:16", "downbeat:4", "drop:1", "cue:hook")."""

    model_config = STRICT
    op: Literal["add_sfx"]
    sound: AssetUse
    at: Annotated[float, Field(ge=0, le=3600)] | Annotated[str, StringConstraints(
        strict=True, pattern=r"^(cut:[a-z0-9][a-z0-9_-]{0,31}|beat:\d{1,4}|downbeat:\d{1,4}|drop:\d{1,2}|"
                             r"cue:(hook|caption|cta))$")]
    align: Literal["start", "peak", "end"] = "peak"
    gain_db: Annotated[float, Field(ge=-30, le=6)] = 0.0
    pan: Annotated[float, Field(ge=-1, le=1)] = 0.0


class Duck(BaseModel):
    """Lower the music between two reel times."""

    model_config = STRICT
    op: Literal["duck"]
    start_s: Annotated[float, Field(ge=0, le=3600)]
    end_s: Annotated[float, Field(ge=0, le=3600)]
    gain_db: Annotated[float, Field(ge=-40, le=0)] = -12.0

    @model_validator(mode="after")
    def _order(self) -> "Duck":
        if self.end_s <= self.start_s:
            raise ValueError("duck end_s must be greater than start_s")
        return self


class AddRecipe(BaseModel):
    """Use a library recipe on clips of the plan (its slots bound to clip ids)."""

    model_config = STRICT
    op: Literal["add_recipe"]
    id: Annotated[str, StringConstraints(strict=True, pattern=r"^[a-z0-9-]{1,24}$")]
    recipe: AssetUse
    bind: Annotated[dict[Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,15}$")], ClipId],
                    Field(min_length=1, max_length=8)]


PatchOp = Annotated[Union[AddEffect, AddGraphic, AddCue, AddSfx, Duck, AddRecipe], Field(discriminator="op")]
PATCH_OPS = ("add_effect", "add_graphic", "add_cue", "add_sfx", "duck", "add_recipe")


class PlanPatchOutput(BaseModel):
    """plan-patch: additions only. A role can't remove clips, change sources, cuts or camera paths."""

    model_config = STRICT
    ops: Annotated[list[PatchOp], Field(max_length=24)]
    notes: Note = ""


class AssetRequestsOutput(BaseModel):
    """asset-requests (after-director only): new asset requests for the Crafter, each placed by an op that uses
    its `new:<id>` placeholder; every request keeps a fallback_ref so a failed invention never fails the run."""

    model_config = STRICT
    requests: Annotated[list[AssetRequest], Field(max_length=4)]
    ops: Annotated[list[PatchOp], Field(max_length=8)] = []
    notes: Note = ""

    @model_validator(mode="after")
    def _placed(self) -> "AssetRequestsOutput":
        ids = [r.id for r in self.requests]
        if len(set(ids)) != len(ids):
            raise ValueError("request ids must not repeat")
        if any(r.kind == "role" for r in self.requests):
            raise ValueError("a role can't request a role")
        used = {u.ref[4:] for u in _uses(self.ops) if u.ref.startswith("new:")}
        if used - set(ids):
            raise ValueError("an op uses a placeholder with no request: " + ", ".join(sorted(used - set(ids))))
        return self


class SfxCuesOutput(BaseModel):
    """sfx-cues: sounds placed on the reel's timeline."""

    model_config = STRICT
    cues: Annotated[list[AddSfx], Field(max_length=24)]
    notes: Note = ""


class NotesOutput(BaseModel):
    """notes: advice only (shown on the checkpoint page and to QA); the plan is never changed."""

    model_config = STRICT
    notes: Annotated[str, Field(min_length=1, max_length=2000), AfterValidator(_clean_text)]
    by_clip: Annotated[dict[ClipId, Annotated[str, Field(max_length=300), AfterValidator(_clean_text)]],
                       Field(max_length=40)] = {}


CONTRACTS: dict[str, type[BaseModel]] = {"plan-patch": PlanPatchOutput, "asset-requests": AssetRequestsOutput,
                                         "sfx-cues": SfxCuesOutput, "notes": NotesOutput}
CONTRACT_TEXT = {
    "plan-patch": "Submit {ops:[...], notes?}: additions to the reel's plan, from the closed set add_effect "
                  "{clip,use}, add_graphic {graphic}, add_cue {cue}, add_sfx {sound,at,align?,gain_db?,pan?}, "
                  "duck {start_s,end_s,gain_db?} and add_recipe {id,recipe,bind}. You can't remove or move clips, "
                  "change sources or cuts, or touch camera paths. An empty ops list is a valid answer.",
    "asset-requests": "Submit {requests:[AssetRequest...], ops:[...], notes?}: at most 4 requests for new assets "
                      "(each with a fallback_ref from the library and a justification naming the closest library "
                      "asset), each placed by an op that uses its new:<id> placeholder. The Crafter fulfils them.",
    "sfx-cues": "Submit {cues:[{op:\"add_sfx\",sound,at,align?,gain_db?,pan?}], notes?}: library sounds placed at "
                "reel seconds or anchors (cut:<clip>, beat:<n>, downbeat:<n>, drop:<n>, cue:<role>).",
    "notes": "Submit {notes, by_clip?}: advice for the owner and QA only; the plan is not changed.",
}


def _uses(ops) -> list[AssetUse]:
    out = []
    for op in ops:
        if isinstance(op, AddEffect):
            out.append(op.use)
        elif isinstance(op, AddSfx):
            out.append(op.sound)
        elif isinstance(op, AddRecipe):
            out.append(op.recipe)
    return out


def minimal_output(output: str) -> dict:
    """The smallest answer each contract accepts (the dry run submits it)."""
    return {"plan-patch": {"ops": []}, "asset-requests": {"requests": []}, "sfx-cues": {"cues": []},
            "notes": {"notes": "dry run"}}[output]


# ---- payload, manifest and G0 ---------------------------------------------------------------------------------

_INVISIBLE = frozenset("\u200b\u200c\u200d\u2060\ufeff\u180e\u00ad\u034f\u115f\u1160\u3164")
_FRAMING = re.compile(r"</?\s*(untrusted_data|task|user_brief|user_feedback)\b", re.I)
_URL = re.compile(r"\b(?:https?|ftp|file)://|\bwww\.[a-z0-9-]+\.", re.I)
_SHELL = re.compile(r"^\s*(?:\$ |#!|sudo\b|rm -|curl\b|wget\b|chmod\b|bash\b|sh -c\b|python3? -c\b|eval\b|"
                    r"powershell\b|nc\b)|`[^`]*\b(?:rm|curl|wget|bash|sudo)\b[^`]*`", re.I | re.M)


def role_payload(spec: RoleSpec, prompt: str) -> dict[str, bytes]:
    return {"role.json": canonical_json(spec.model_dump(mode="json")), "prompt.md": prompt.encode("utf-8")}


def load_role(payload: dict[str, bytes]) -> tuple[RoleSpec, str]:
    if set(payload) != {"role.json", "prompt.md"}:
        raise ValueError("a role payload is exactly role.json and prompt.md")
    spec = RoleSpec.model_validate(json.loads(payload["role.json"]))
    return spec, payload["prompt.md"].decode("utf-8")


def lint(spec: RoleSpec, prompt: str, *, allow_tier2: bool = False) -> tuple[list[str], list[str]]:
    """G0 for roles: (errors, warnings). Errors refuse the role; warnings are shown at review."""
    errors, warnings = [], []
    size = len(prompt.encode("utf-8"))
    if size > MAX_PROMPT_BYTES:
        errors.append(f"prompt is {size} bytes; the cap is {MAX_PROMPT_BYTES}")
    if not prompt.strip():
        errors.append("prompt is empty")
    for i, ch in enumerate(prompt):
        cat = unicodedata.category(ch)
        if ch in _INVISIBLE or cat == "Cf":
            errors.append(f"prompt has an invisible or bidi control character U+{ord(ch):04X} at {i}")
            break
        if cat in ("Cc", "Cs") and ch not in "\n\t":
            errors.append(f"prompt has a control character U+{ord(ch):04X} at {i}")
            break
    if "'''" in prompt:
        errors.append("prompt must not contain ''' (it is exported as a TOML literal string)")
    if _FRAMING.search(prompt):
        errors.append("prompt must not contain editz's framing tags (untrusted_data, task, user_brief, "
                      "user_feedback)")
    bad = [t for t in spec.tools if t not in ROLE_TOOLS]
    if bad:
        errors.append("tools outside ROLE_TOOLS: " + ", ".join(bad))
    hook_bad = sorted(set(spec.tools) & HOOK_TOOLS.get(spec.hook, frozenset()))
    if hook_bad:
        errors.append(f"tools not available at hook {spec.hook}: " + ", ".join(hook_bad))
    authoring = sorted(set(spec.tools) & set(AUTHORING_TOOLS))
    unowned = sorted(set(spec.owns_kinds) - AUTHORABLE)
    if unowned:
        errors.append("owns_kinds a role can't author: " + ", ".join(unowned))
    if authoring and not spec.owns_kinds:
        errors.append("authoring tools need owns_kinds")
    if spec.owns_kinds and "asset_draft" not in spec.tools:
        warnings.append("owns_kinds without asset_draft: the role can't author them")
    if spec.output == "asset-requests" and spec.hook != "after-director":
        errors.append("the asset-requests output is only valid at the after-director hook (before the Crafter)")
    if "draft-sheet" in spec.inputs and spec.hook != "before-qa":
        errors.append("the draft-sheet input exists only at the before-qa hook")
    if "reel-stills" in spec.inputs and spec.hook == "after-director":
        errors.append("the reel-stills input needs a per-reel hook (nothing is stitched after the Director)")
    del allow_tier2  # roles author Tier 1 only until a Tier 2 engine is offered to them ([roles] allow_tier2)
    if _URL.search(prompt):
        warnings.append("prompt contains a URL (roles have no network; check what it is for)")
    if _SHELL.search(prompt):
        warnings.append("prompt contains shell-looking lines (roles have no shell; check what they are for)")
    return errors, warnings


def role_manifest(spec: RoleSpec, prompt: str, provenance: Provenance, *, tags: list[str] | None = None,
                  moods: list[str] | None = None, created: datetime | None = None) -> Manifest:
    payload = role_payload(spec, prompt)
    manifest = Manifest(schema_version=1, kind="role", name=spec.slug, version=1, tier=1, engine="role",
                        title=spec.title, description=spec.what, tags=list(tags or []), moods=list(moods or []),
                        constraints=Constraints(), cost=CostEstimate(cost_class=1, est_ms_per_frame_1080=0.0),
                        content_sha256="0" * 64, created=created or datetime.now(UTC), provenance=provenance)
    return manifest.model_copy(update={"content_sha256": content_sha256(manifest, payload)})


def static_report(manifest: Manifest, payload: dict[str, bytes], *, allow_tier2: bool = False,
                  dry_run: dict | None = None) -> dict:
    """validation.json for a role: G0 is the lint, G1 the dry run (the contract binds); the render gates (G2-G9)
    and visual QA (G10) don't apply to a role and pass as not applicable."""
    errors, warnings = [], []
    try:
        if manifest.kind != "role" or manifest.engine != "role":
            raise ValueError("not a role manifest")
        spec, prompt = load_role(payload)
        if spec.slug != manifest.name:
            raise ValueError("role slug must equal the asset name")
        errors, warnings = lint(spec, prompt, allow_tier2=allow_tier2)
    except (ValidationError, ValueError, UnicodeError) as e:
        errors = [str(e)[:600]]
    g1 = dry_run if dry_run is not None else {"passed": False, "error": "no dry run"}
    gates = {"G0": {"passed": not errors, "errors": errors, "warnings": warnings}, "G1": g1}
    for n in range(2, 11):
        gates[f"G{n}"] = {"passed": True, "applies": False}
    return {"passed": not errors and g1.get("passed") is True, "content_sha256": manifest.content_sha256,
            "kind": "role", "gates": gates, "flags": ["prompt-warnings"] if warnings else []}


def role_tags(spec: RoleSpec) -> list[Tag]:
    return [spec.hook, spec.output]


def agent_slug(agent: str) -> str | None:
    """"x-motion-designer" -> "motion-designer"; None for a built-in agent."""
    if not agent.startswith(ROLE_PREFIX):
        return None
    slug = agent[len(ROLE_PREFIX):]
    return slug if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,47}", slug) else None


# ---- applying a role's result to the expanded plan (#108) -------------------------------------------------------

PATCH_OUTPUTS = {"plan-patch": "ops", "sfx-cues": "cues"}
HOOK_ORDER = {h: i for i, h in enumerate(HOOKS)}


def saved_patches(folder, plan) -> list[dict]:
    """The role results to apply to a reel (reels/<n>/roles/*.json): only roles the plan still names, only the
    patch-shaped outputs, in hook then name order. {"source", "ops"}."""
    import json as _json
    from pathlib import Path

    names = {ref.partition("@")[0] for ref in plan.roles}
    out = []
    for path in sorted(Path(folder, "roles").glob("*.json")) if names else []:
        try:
            data = _json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        key = PATCH_OUTPUTS.get(data.get("output"))
        result = data.get("result") or {}
        if key is None or data.get("role", "").partition("@")[0] not in names or not result.get(key):
            continue
        out.append({"source": f"role {data['agent']}", "hook": data.get("hook"), "ops": result[key]})
    return sorted(out, key=lambda p: (HOOK_ORDER.get(p["hook"], 9), p["source"]))


def apply_patch(plan, ops: list[dict], applied, owner: str):
    """A role's additions (the closed op set), applied to a copy of the expanded plan and re-validated as a whole
    ReelPlan; returns the new plan or raises ValueError (the caller drops the whole patch). add_effect claims the
    clip's effects like a recipe op does, so a role can't touch a field a recipe set."""
    from editz.edit import Duck as PlanDuck
    from editz.edit import Effects, Graphic, ReelPlan, SfxCue, TextCue

    items = PlanPatchOutput.model_validate({"ops": ops}).ops
    new = plan.model_copy(deep=True)
    ids = {c.id: c for c in new.clips}
    records = []
    for i, op in enumerate(items):
        record = {"source": owner, "index": i, "op": op.op, "targets": []}
        if isinstance(op, AddEffect):
            if op.clip not in ids:
                raise ValueError(f"{owner}: unknown clip {op.clip}")
            held = applied.claims.get((op.clip, "effects"))
            if held is not None and not held.startswith("role "):
                raise ValueError(f"{owner}: clip {op.clip} effects are set by {held}")
            fx = ids[op.clip].effects or Effects()
            ids[op.clip].effects = fx.model_copy(update={"stack": [*fx.stack, op.use]})
            record["targets"].append(f"clip:{op.clip}:effects")
            record["values"] = {"ref": op.use.ref}
        elif isinstance(op, AddGraphic):
            new.graphics.append(Graphic.model_validate_json(_dumps(op.graphic)))
            record["targets"].append("reel:graphics")
        elif isinstance(op, AddCue):
            new.cues.append(TextCue.model_validate_json(_dumps(op.cue)))
            record["targets"].append("reel:cues")
        elif isinstance(op, AddSfx):
            new.sfx.append(SfxCue(sound=op.sound, at=op.at, align=op.align, gain_db=op.gain_db, pan=op.pan))
            record["targets"].append("reel:sfx")
        elif isinstance(op, Duck):
            new.music.duck.append(PlanDuck(start_s=op.start_s, end_s=op.end_s, gain_db=op.gain_db))
            record["targets"].append("reel:music.duck")
        else:
            raise ValueError(f"{owner}: {op.op} is not applied by this editz")
        records.append(record)
    new = ReelPlan.model_validate_json(new.model_dump_json())  # every plan rule again, on the whole result
    applied.ops.extend(records)
    return new


def _dumps(value) -> str:
    import json as _json

    return _json.dumps(value)
