# Colorist Shared Assets Implementation Plan

> Parent owns integration and commits. Use TDD and preserve other workers' changes.

**Goal:** Keep the existing three legacy Look proposals while publishing their gated equivalents, enable quota-bound inline look/filter authoring, and resume without repeated model calls, bakes, quota resets, or visual reviews.

**Ownership:** `editz/agents/colorist.py`, `prompts/colorist*.md`, `tests/library/test_colorist_assets.py`, and graph-look adapter changes in `assetlib/migrate.py` only.

**Approved policy:** The three routine Look proposals predate invention controls. Their controller-only session uses a copied config with exactly three look publication slots, separately scoped and inaccessible to agent tools, even when invention is off. All extra drafts share the run's real invention scope. Every new shared asset still requires real G0–G10 and shared authoring USD accounting. Share exhaustion is failure/fallback, never a fake global-budget skip.

**Contracts:** `ColoristAssetOutput` extends the old three-option result with optional look/filter draft IDs or offered refs, and saved draft IDs. `selected_assets(ctx,reel,legacy_name)` returns `(look_ref|None, list[AssetUse])` for root's orchestrator to apply; GradeFile and legacy option names remain unchanged. `AuthoringSpend(ctx,ctx.authoring_scope_id)` and review_asset(max_usd=...) are supplied by the integration workers. Regular tools use `session_for` and `authoring_tools` without changing those helpers.

## Bounded implementation

1. [x] RED: tests for exact role tools, off-policy extra denial, frozen digest/resume, three baseline publications despite invention off, technical/QA failure fallback, interactive pause replay, budget-share refusal, selected refs, and graph-look resolution/deduplication.
2. [x] Add the following local output model/helpers. Workflow keys include the incoming plan, brief, feedback and reel. Freeze legacy listing, names, digest and still paths before the first call. Save the accepted output before any bake or QA, cache each resolved legacy option and publication result separately. Save the legacy grade before review so a failed invention does not lose normal grading.
3. [x] Extend only the pass-2 binding with the shared AUTHORING tools; preserve pass-1 behavior. Persist selection mapping by legacy option name for root's checkpoint application.
4. [x] Extend graph-look adapter with static graph validation, supplied generated cube parsing, default Finish, and the manifest slug as seed. Existing migrated Look identities and cube bytes remain unchanged.
5. [x] GREEN: targeted new tests and existing Colorist/schema/migration/authoring tests. Include at least one real ffmpeg G0–G9 controller publication test with a scripted QA result; test seams only replace expensive rendering in replay/failure tests.
6. [x] Review changes, update prompts and evidence, run diff check, report without committing.

Implementation code for the main controller helpers (before edits):

```python
class ColoristAssetOutput(ColoristLookOutput):
    look_draft: DraftId | None = None
    filter_draft: DraftId | None = None
    look_ref: AssetRef | None = None
    filter_ref: AssetRef | None = None
    saved_assets: list[DraftId] = Field(default_factory=list, max_length=6)

    @model_validator(mode="after")
    def selections(self):
        if self.look_draft and self.look_ref or self.filter_draft and self.filter_ref:
            raise ValueError("select a draft or offered ref for each kind, not both")
        return self


def _scope(ctx):
    return getattr(ctx, "authoring_scope_id", ctx.run_dir.name)


def _extra_session(ctx, call_id, reel=None):
    return session_for(ctx, _scope(ctx), agent="colorist", call_id=call_id,
                       kinds=("look", "filter"), reel=reel)


def _baseline_session(ctx, key):
    from dataclasses import replace
    cfg = ctx.cfg.model_copy(deep=True)
    cfg.library.invent = cfg.library.invent_max = "normal"
    cfg.library.budget.max_new_assets = cfg.library.budget.max_new_per_kind = 3
    baseline = replace(ctx, cfg=cfg)
    return session_for(baseline, _scope(ctx) + "/colorist-baseline/" + key,
                       agent="colorist", call_id="baseline:" + key,
                       kinds=("look",), invention="normal")


def _finish_asset(ctx, session, draft_id, reel):
    from editz.agents.asset_review import review_asset
    from editz.agents.crafter import AuthoringSpend
    result = session.save(draft_id)
    if result["status"] != "pending_qa":
        return result
    info = session.draft_info(draft_id)
    spend = AuthoringSpend(ctx, _scope(ctx))
    reviewed = spend.run("qa:" + info["manifest"].content_sha256, .05,
        lambda cap: review_asset(ctx, info["manifest"], info["preview"], info["report"],
                                library=session.library, cache_dir=ctx.run_dir / "asset-qa",
                                reel=reel, max_usd=cap))
    verdict = {"passed": reviewed["passed"], "reason": reviewed.get("reason", "")[:2000]}
    if reviewed.get("skipped") == "budget":
        if not reviewed.get("budget_exhausted") or not ctx.ledger.data.stopped:
            raise ValueError("visual review has no verified exhausted global budget")
        verdict.update(status="skipped", skipped="budget")
    else:
        verdict["status"] = "passed" if verdict["passed"] else "failed"
    return session.finalize(draft_id, verdict, budget_token="ledger-spent" if verdict.get("skipped") else None)


def selected_assets(ctx, reel, look_name):
    path = ctx.run_dir / "colorist" / f"reel-{reel}-selected.json"
    if not path.is_file():
        return None, []
    row = json.loads(path.read_text()).get("looks", {}).get(look_name, {})
    return row.get("ref"), [AssetUse.model_validate(value) for value in row.get("filters", [])]
```

The run controller retains `run_looks(ctx,reel,plan,feedback=None)->(ReelPlan,GradeFile)`. It reads/writes an atomic JSON workflow snapshot, builds an unchanged legacy GradeFile, then processes baseline and extra publication slots. Only known operational errors become explicit failed-publication rows; interactive scheduling exceptions propagate. Successful baseline refs are selected only when their frozen cube matches the original legacy cube, preventing old custom LUTs from silently changing. The publication result remains visible even when it cannot replace the legacy render.

## Final contracts and verification

The code above records the bounded pre-edit design; the delivered helpers refine it as follows:

- Workflow state is under the shared session's `controller/colorist/`, independent of `ctx.run_dir`. The semantic request excludes already-applied `plan.look` and `plan.filters`; accepted binder submissions are persisted separately before controller side effects, and each legacy bake/publication result is written atomically. A controller lock serializes replay.
- `AuthoringSpend` uses the shared scope and `asset-review:<content_sha256>` operation keys. QA inputs/cache live under the project authoring directory with a stable scope hash, and `cached_review` recovers a result written before a controller crash. An existing queued draft retains its original `asset_save` reservation.
- A budget-only G10 skip requires both the callback's explicit exhausted-budget result and `AuthoringSpend.budget_exhausted(key)`, which verifies the original persisted global ledger. An identity-checked controller token authorizes finalization. Authoring-share exhaustion keeps the legacy candidate and records failure.
- `selected_assets(ctx,reel,legacy_name)` verifies every offered ref before returning it. `invalidate_colorist_asset(ctx,reel,fullref)` removes rejected selections and cached extra refs while retaining accepted proposals and paid QA. The pipeline owns application/removal of Colorist-managed filters.
- `use_library_look` accepts shared refs, resolves the frozen cube, keeps a safe manifest slug in GradeFile, and returns a pinned `plan.look`. Forced legacy names keep their existing behavior.
- The baseline provenance scope is `<shared_scope>/colorist-baseline/<workflow_key>`; normal extra assets use the shared scope. The controller-only baseline config never reaches authoring tools.
- A legacy custom cube that differs from a fresh bake remains the render source. The shared asset represents the Look metadata, and the publication row records why it cannot replace that legacy render. Exact custom-cube import remains the migration path.
- A red regression exposed the existing infinite loop in `unique_name` for a repeated 64-character name; suffix-aware truncation now terminates while retaining the legacy name limit.

Evidence: the final targeted command
`pytest tests/library/test_colorist_assets.py tests/library/test_migrate.py tests/library/test_authoring.py tests/library/test_crafter.py tests/test_agents_schemas.py -q --tb=short`
passed **103 tests in 27.88 seconds**, including **20 Colorist tests** and a real ffmpeg G0–G9 three-proposal publication smoke with scripted visual QA. Additional prompting coverage passed 109 tests with one expected old Colorist-look prompt snapshot mismatch; root owns updating that fixture. `git diff --check` passed. No commits were made.

## Review correction: mixed-call budget and owner rejection

Root authorized this bounded correction after review found that the ordinary Colorist call could invoke optional authoring without reserving the USD share. The unreserved ledger charge also disappeared from share accounting after a fresh RunContext. Rejecting a baseline shared asset only removed its ref and consequently reapplied the identical legacy LUT.

1. [x] Add red tests for a capped mixed call, persisted spend across a fresh context, exhausted-share baseline-only tools, stable mixed-call suspension/recovery, distinct cached fallback after rejection, and neutral fallback after all three are rejected.
2. [x] Freeze a boolean workflow policy before building the request. When invention is enabled and the share is available, use `AuthoringSpend.run("colorist:"+key, cap, callback, recover=accepted_output)` and one paid session. The callback sets the actual cap. An unavailable share selects a separate registered `colorist_look_baseline` binding with discovery and legacy look-preview tools only; its output cannot submit draft IDs. This preserves the fixed binder tool contract and the routine proposals.
3. [x] Mark owner-rejected baseline records explicitly, retain their accepted proposal/bake/QA snapshots, and remove them from the visible GradeFile choices. Choose the recommended remaining record, otherwise the first remaining record, otherwise neutral `look=None`.
4. [x] Re-run Colorist, authoring/Crafter, binding/schema and pipeline-focused tests; report any fixture changes owned by root.

Planned mixed-call core:

```python
spend = AuthoringSpend(ctx, _scope(ctx))
state.setdefault("authoring", ctx.authoring_invention != "off" and spend.remaining() >= .0001)
binding_kind = "colorist_look" if state["authoring"] else "colorist_look_baseline"
req, _ = ctx.bound(..., Binding(binding_kind, params), LOOK_HELP)
if state["authoring"]:
    req.max_sessions = 1
    def author(cap):
        req.max_usd = min(req.max_usd, cap)
        return accepted_or_call(req)
    state["output"] = spend.run("colorist:" + key, req.max_usd, author,
                                recover=read_accepted)
else:
    state["output"] = accepted_or_call(req)
```

Correction evidence: the five behavioral regressions failed before the fix, including a real mixed call receiving `$0.75` against a `$0.05` authoring share and an owner-rejected `clean` LUT being selected again. The new definition-generation regression separately failed because `colorist_look_baseline.md` did not exist; root approved the minimal `defs.instructions` alias and prompt deduplication. The final combined Colorist/Crafter/authoring/migration/pipeline/schema run passed **141 tests in 55.89 seconds**, including **25 Colorist tests**. `selection_complete(ctx,reel,look_name)` now exposes the completed neutral choice to pipeline freshness checks. Root owns old binding/prompt fixture updates and generated definitions.
