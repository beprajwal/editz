"""Pathless library tools shared by every runner, with role-local authoring."""
import hashlib
from pathlib import Path
import unicodedata

from editz.agents.prompting import untrusted
from editz.agents.runner import ImageBlock, ToolResult, scrub
from editz.assetlib.authoring import (AuthoringSession, DraftArgs, ForkArgs, PreviewArgs, SaveArgs, SchemaArgs,
                                     SearchArgs, ShowArgs, ValidateArgs)
from editz.assetlib.models import Provenance
from editz.assetlib.canonical import canonical_json
from editz.assetlib.store import Library, LibraryError, _json, _write_json
from editz.config import library_root
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

from editz.assetlib.authoring import DraftId
from editz.assetlib.models import AssetRef, ParamName, ParamValue
from editz.assetlib.plan import PlanClipId, SlotName
from editz.edit import ReelPlan

DISCOVERY = ("library_search", "library_show")
AUTHORING = (*DISCOVERY, "asset_schema", "asset_draft", "asset_preview", "asset_validate", "asset_save", "asset_fork")
ASSET_DOCS = {
    "library_search": "Search offered library assets by kind, tags, moods or text. Prefer reuse before invention.",
    "library_show": "Inspect a verified library asset, its params and gate evidence; optionally request one sheet image.",
    "asset_schema": "Get the strict payload schema, expression grammar and filter whitelist for an owned kind.",
    "asset_draft": "Save a bounded draft and run static checks. Fix returned errors before rendering. "
                   "engine python (Tier 2, sandboxed) needs tier2_reason and is only offered when enabled.",
    "asset_preview": "Preview one draft or offered asset on reference media or the bound reel; costs one image.",
    "asset_validate": "Run the measured validation gates. G10 stays pending until the controller reviews it.",
    "asset_save": "Queue a valid draft for visual QA and publication. pending_qa is not published; submit its draft_id.",
    "asset_fork": "Start a draft from an offered asset, preserving parent provenance.",
}
ASSET_ARGS = dict(zip(AUTHORING, (SearchArgs, ShowArgs, SchemaArgs, DraftArgs, PreviewArgs, ValidateArgs, SaveArgs, ForkArgs)))
RECIPE_PREVIEW = "recipe_expand_preview"
ASSET_DOCS[RECIPE_PREVIEW] = ("Expand a recipe (library ref or your draft_id) on a plan with its slots bound to clip ids: "
                              "returns the plan diff, the ops and the affected reel span. Without a plan, it runs on "
                              "the 12-clip reference reel (slots bound to c02, c03, ...).")


class RecipePreviewArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    ref: AssetRef | None = None
    draft_id: DraftId | None = None
    bind: Annotated[dict[SlotName, PlanClipId], Field(max_length=8)] = {}
    params: Annotated[dict[ParamName, ParamValue], Field(max_length=24)] = {}
    plan: ReelPlan | None = None

    @model_validator(mode="after")
    def _one(self):
        if (self.ref is None) == (self.draft_id is None):
            raise ValueError("give exactly one of ref or draft_id")
        return self


ASSET_ARGS[RECIPE_PREVIEW] = RecipePreviewArgs


def tier2_config(ctx):
    """The run's config with [fx] enabled when `editz run --tier2` asked for it (the flag travels in the options,
    so an MCP server process for the same run sees it too)."""
    if getattr(ctx.opts, "tier2", False) and not ctx.cfg.fx.enabled:
        return ctx.cfg.model_copy(update={"fx": ctx.cfg.fx.model_copy(update={"enabled": True})})
    return ctx.cfg


def library_for(ctx):
    cfg = tier2_config(ctx)
    library = Library(library_root(cfg), overlay=ctx.project.root / "library", max_bytes=cfg.library.max_bytes)
    if cfg.fx.enabled:
        from editz.tier2 import sandbox
        library.tier2_available = sandbox.tier2_status(cfg.fx).available
    return library


def _request_text(text):
    text = " ".join(text.split())
    return "".join(c for c in text if unicodedata.category(c) not in {"Cc", "Cs"} and
                   c not in "\u061c\u200e\u200f" and not "\u202a" <= c <= "\u202e" and
                   not "\u2066" <= c <= "\u2069")[:500]


def _runner_name(ctx, agent):
    from editz.agents.select import RoutedRunner
    runner = ctx.runner
    if isinstance(runner, RoutedRunner):
        name = runner.names.get(agent, runner.names.get("roles") if agent.startswith("x-") else None)
    else:
        name = getattr(runner, "name", None)
    if type(runner).__module__ == "editz.agents.sdk" and type(runner).__name__ == "SdkRunner":
        name = "sdk"
    return name if name in {"sdk", "claude-code", "codex", "interactive"} else None


def _model_name(ctx, agent, runner, requested):
    if runner != "codex":
        return requested
    from editz.agents.select import RoutedRunner
    concrete = ctx.runner._made.get("codex") if isinstance(ctx.runner, RoutedRunner) else ctx.runner
    models = getattr(concrete, "models", None)
    if hasattr(concrete, "model_for"):
        return concrete.model_for(agent)
    return models.get(agent) if isinstance(models, dict) else ctx.agent(agent).codex_model


def _provenance_path(session):
    return session.session_dir / "provenance" / (hashlib.sha256(session.call_id.encode()).hexdigest() + ".json")


def _load_provenance(session):
    with session._locked():
        path = _provenance_path(session)
        if path.exists():
            saved = Provenance.model_validate(_json(path))
            if any(getattr(saved, key) != getattr(session.provenance, key) for key in ("origin", "agent", "project", "run")):
                raise LibraryError("authoring provenance does not match its controller scope")
            session.provenance = saved


def copy_provenance(source, target):
    """Controller-only baseline proposals inherit the call that actually produced them."""
    fields = ("runner", "model", "prompt_sha256", "request")
    with target._locked():
        target.provenance = target.provenance.model_copy(
            update={field: getattr(source.provenance, field) for field in fields})
        _write_json(_provenance_path(target), target.provenance.model_dump(mode="json"))


def bind_provenance(ctx, bound, request):
    """Capture actual instruction/task text; the audit hash deliberately excludes image bytes."""
    session = bound.state
    if not isinstance(session, AuthoringSession):
        return
    text = [block if isinstance(block, str) else block["text"] for block in request.content
            if isinstance(block, str) or isinstance(block, dict) and "text" in block]
    digest = hashlib.sha256(canonical_json({"system": request.system, "text": text})).hexdigest()
    binding = request.binding if isinstance(request.binding, dict) else request.binding.to_json()
    intents = [row["request"]["intent"] for row in binding.get("params", {}).get("requests", [])
               if isinstance(row, dict) and isinstance(row.get("request"), dict) and
               isinstance(row["request"].get("intent"), str)]
    summary = [*intents, *([ctx.opts.brief] if ctx.opts.brief else [])]
    if not summary:
        summary = [next((block.removeprefix("<task>").removesuffix("</task>").strip()
                         for block in text if block.startswith("<task>")), "")]
    runner = _runner_name(ctx, request.agent)
    if runner is None and ctx.runner is None and request.scope:
        candidate = request.scope.get("authoring_runner")
        runner = candidate if candidate in {"sdk", "claude-code", "codex", "interactive"} else None
    if runner is None and ctx.runner is None and session.provenance.prompt_sha256 == digest:
        runner = session.provenance.runner
    model = _model_name(ctx, request.agent, runner, request.model)
    if ctx.runner is None and request.scope and "authoring_model" in request.scope:
        model = request.scope["authoring_model"]
    elif ctx.runner is None and session.provenance.prompt_sha256 == digest:
        model = session.provenance.model
    with session._locked():
        session.provenance = Provenance.model_validate({
            **session.provenance.model_dump(), "runner": runner, "model": model, "prompt_sha256": digest,
            "request": _request_text("; ".join(summary))})
        _write_json(_provenance_path(session), session.provenance.model_dump(mode="json"))
    if request.scope is not None:
        request.scope.update(authoring_runner=runner, authoring_model=model)


def session_for(ctx, scope_id, *, agent="crafter", call_id="crafter", kinds=("transition", "effect", "filter", "graphic", "sound"),
                invention=None, reel=None):
    def reel_preview(manifest, payload, workdir, **kwargs):
        from editz.fx.render import preview_asset
        from editz.reframe import load_reframed
        if reel is None:
            raise ValueError("this authoring call is not bound to a reel")
        root, report = load_reframed(ctx.project, reel)
        paths = [root / row["file"] for row in report["clips"].values()]
        count = 2 if manifest.kind == "transition" else 1
        if len(paths) < count:
            raise ValueError("the reel has too few reframed clips for this preview")
        return preview_asset(manifest, payload, workdir, on=tuple(paths[:2]) if count == 2 else paths[0], **kwargs)
    runner = _runner_name(ctx, agent)
    session = AuthoringSession(
        ctx.project.root / "authoring", library_for(ctx), tier2_config(ctx), scope_id=scope_id, call_id=call_id,
        allowed_kinds=kinds, invention=invention if invention is not None else ctx.authoring_invention,
        provenance=Provenance(origin="agent", agent=agent, model=_model_name(ctx, agent, runner, ctx.agent(agent).model),
                              project=ctx.project.name, run=scope_id, runner=runner,
                              request=_request_text(ctx.opts.brief or "")),
        reel_previewer=reel_preview if reel is not None else None,
        budget_authorizer=lambda token: token == "ledger-spent" and ctx.ledger is not None and
        ctx.ledger.data.stopped is not None,
    )
    _load_provenance(session)
    return session


def authoring_tools(session, tctx, names=AUTHORING):
    from editz.agents.tools import _tool, _no_budget

    def handler(name):
        def run(args):
            raw = args.model_dump()
            images = []
            if name == "asset_preview":
                if not tctx.budget.take():
                    return _no_budget()
                preview = session.preview(**raw)
                if hasattr(preview, "waveform"):  # a sound: its waveform picture plus numbers to listen with
                    images = [ImageBlock(preview.waveform, "Sound waveform (min/max per column, time left to right)")]
                    result = {"stats": preview.stats, "what": "audio",
                              "note": "peak_s is where `align: peak` lands; envelope_db_per_tenth is the level of "
                                      "each tenth of the sound; true_peak_db stays <= -1."}
                else:
                    path = preview.still if args.what == "still" else preview.sheet
                    images = [ImageBlock(path, "Asset preview" if args.what == "still" else "Asset contact sheet")]
                    result = {"stats": preview.stats, "what": args.what,
                              "note": "A contact sheet represents the clip." if args.what == "clip" else ""}
            elif name == "library_show":
                if args.with_preview and not tctx.budget.take():
                    return _no_budget()
                result = session.show(**raw)
                sheet = result.pop("sheet", None)
                if sheet:
                    images = [ImageBlock(Path(sheet), "Library asset contact sheet")]
            else:
                method = {"library_search": "search", "asset_schema": "schema", "asset_draft": "draft",
                          "asset_validate": "validate", "asset_save": "save", "asset_fork": "fork"}[name]
                result = getattr(session, method)(**raw)
            roots = {**tctx.roots(), str(library_root(tctx.cfg)): "<library>"}
            def clean(value):
                if isinstance(value, (str, Path)):
                    return scrub(str(value), roots, limit=20000)
                if isinstance(value, dict):
                    return {key: clean(child) for key, child in value.items()}
                if isinstance(value, (list, tuple)):
                    return [clean(child) for child in value]
                return value
            text = untrusted(name, clean(result))
            return ToolResult(text, images)
        return run
    return [_tool(name, ASSET_DOCS[name], ASSET_ARGS[name], handler(name), tctx) for name in names]


def recipe_preview(session, args: RecipePreviewArgs, env_for=None) -> dict:
    """The plan diff a recipe would make; `env_for(plan)` gives the timing of a real plan (probe + beats)."""
    from editz.assetlib.macro_validation import preview_recipe, reference_env, reference_plan
    from editz.assetlib.recipes import load_macro

    if args.ref is not None:
        asset = session.library.get(args.ref, kind="recipe")
        manifest, payload = asset.manifest, asset.payload()
    else:
        info = session.draft_info(args.draft_id)
        manifest, payload = info["manifest"], info["payload"]
        if manifest.kind != "recipe":
            raise LibraryError("recipe_expand_preview needs a recipe draft")
    macro = load_macro(payload)
    if args.plan is None:
        plan, env = reference_plan(), reference_env()
        bind = args.bind or {slot: f"c{k + 2:02d}" for k, slot in enumerate(macro.slots)}
    else:
        plan, bind = args.plan, args.bind
        env = env_for(plan) if env_for else None
    result = preview_recipe(plan, macro, manifest, bind, args.params, env)
    result["recipe"] = f"{manifest.name}@{manifest.version}" if args.ref else args.draft_id
    return result


def recipe_preview_tool(session, tctx, env_for=None):
    from editz.agents.tools import _tool

    def run(args):
        return ToolResult(untrusted(RECIPE_PREVIEW, recipe_preview(session, args, env_for)))
    return _tool(RECIPE_PREVIEW, ASSET_DOCS[RECIPE_PREVIEW], RecipePreviewArgs, run, tctx)
