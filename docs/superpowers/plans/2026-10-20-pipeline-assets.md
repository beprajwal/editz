# Pipeline Asset Integration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Run Crafter before plan approval, expose resolved assets to readonly stages, preserve authored placeholders, and count approved exports once.

**Architecture:** `Pipeline.plan` remains the editable authored plan. `Pipeline.resolved_plan` delegates to the existing immutable asset expansion and lock implementation. Crafter owns durable outcomes; Colorist owns choice mappings; the orchestrator tracks only which Colorist filters it added. Export usage is recorded after successful export and checkpoint 2 approval using an export fingerprint.

**Tech Stack:** Python, existing Pydantic models, pytest, existing asset library and stage status APIs.

---

Ownership: modify `editz/agents/orchestrator.py`; create `tests/library/test_pipeline_assets.py`. Root owns checkpoint UI/CLI and rejection decisions. Existing worktree and branch are approved; do not commit.

### Task 1: Crafter ordering and immutable resolved reads

**Files:** `editz/agents/orchestrator.py`, `tests/library/test_pipeline_assets.py`.

- [x] Write focused tests using a real `RunContext`, synthetic project metadata and monkeypatched agent/media calls. Assert Crafter runs on a resumed plan before checkpoint 1, and runs after Director feedback.

```python
def test_director_redo_crafts_before_checkpoint(pipeline, monkeypatch):
    events = []
    monkeypatch.setattr(pipeline, "direct", lambda *a: events.append("director"))
    monkeypatch.setattr(pipeline, "craft", lambda *a: events.append("crafter"))
    monkeypatch.setattr(pipeline, "checkpoint1", lambda *a: events.append("checkpoint"))
    pipeline.redo_director(1, "change pacing")
    assert events == ["director", "crafter", "checkpoint"]
```

- [x] Run `.venv/bin/python -m pytest tests/library/test_pipeline_assets.py -q`; observe missing method/order failures.
- [x] Implement these methods and add `"crafter"` between `"director"` and `"checkpoint-1"` in the stage registry:

```python
def resolved_plan(self, reel):
    return expand_project(self.project, reel, self.cfg, plan=self.plan(reel)).plan

def craft(self, reels):
    before = {}
    for reel in reels:
        path = reel_dir(self.project, reel) / "asset-outcomes.json"
        before[reel] = read_json(path).get("outcomes", {}) if path.is_file() else {}
    outcomes = self.step("crafter", None, lambda: crafter.run_crafter(
        self.ctx, [self.plan(reel) for reel in reels]))
    for reel in reels:
        self.guard("crafter", reel, lambda reel=reel: self.resolved_plan(reel))
    return {reel for reel in reels if before[reel] != outcomes.get(reel, {})}
```

Wrap expansion `ValueError` and filesystem failures as `EditError`; add the asset library error to known stage failures. Use bounded library JSON reads for persisted outcomes. Call `craft(reels)` after initial/resumed Director processing and include changed reels in pending approvals. Call it after checkpoint 1 feedback or successful hand edits and in `redo_director`. Do not call it inside `direct`, which would create duplicate controller batches.

- [x] Switch readonly plan/checkpoint/QA and artifact freshness checks to `resolved_plan`. Keep writes such as stitched paths and Director snapping on authored models. Use `clip_sweeps` and `push_of` in reframe fingerprints, matching the renderer.
- [x] Add tests that resolve a real stored asset while authored JSON remains byte-identical, and assert QA receives the pinned plan.
- [x] Re-run the focused tests; expect passing ordering and immutable-plan assertions.

### Task 2: Colorist asset choices

**Files:** `editz/agents/orchestrator.py`, `tests/library/test_pipeline_assets.py`.

- [x] Add a failing choice-switch test with one authored filter and one Colorist filter. Switching choices must remove only the prior Colorist addition.

```python
first = pipeline.apply_colorist_assets(1, authored, "warm")
assert first.filters == [authored_filter, selected_filter]
second = pipeline.apply_colorist_assets(1, first, "clean")
assert second.filters == [authored_filter]
assert second.look == clean_ref
```

- [x] Run the focused file and observe the missing method failure.
- [x] Implement `apply_colorist_assets(n, plan, legacy_name)` with `colorist.selected_assets`. Read bounded `colorist-applied-assets.json`, remove its exact previous additions only when the current plan still has the previously selected look, append unique new `AssetUse` values, validate `ReelPlan`, and save `{version: 1, look: selected_look, filters: [added use dictionaries]}`. The Pydantic maximum of three filters rejects overflow rather than dropping authored choices.
- [x] In `stage_colorist_look`, apply the helper to the returned plan while preserving the pre-call authored look long enough to identify old managed additions. In checkpoint look switching, use the helper and restamp QA with the resolved plan.
- [x] Re-run the focused file and existing Colorist tests; expect no duplicate filters, preserved originals and stable snapshots.

### Task 3: Approved export usage

**Files:** `editz/agents/orchestrator.py`, `tests/library/test_pipeline_assets.py`.

- [x] Add failing tests that export the same fingerprint twice after approval and assert one use audit row per resolved asset, without promoting its review status. Export without approval must write no usage.
- [x] Run the focused file; observe missing usage rows.
- [x] After a successful engine export, require checkpoint 2 status `ok`/`skipped`, expand the authored plan, collect unique full refs from resolved assets and dependencies, and call the existing idempotent library API:

```python
identity = hashlib.sha256(str(self.project.root.resolve()).encode()).hexdigest()[:16]
export_id = f"{identity}:reel-{n}:{result['fingerprint']}"
for ref in sorted(refs):
    library_for(self.ctx).record_use(
        ref, export_id, allow_deleted=True, locked_dependencies=expanded.lock.dependencies)
```

`allow_deleted=True` is only for a successfully rendered existing lock. The library still rejects rejected assets. Reject a missing/invalid fingerprint when actual assets require tracking; legacy asset-free exports remain unchanged.

- [x] Re-run `tests/library/test_pipeline_assets.py`, then focused existing tests:

```bash
.venv/bin/python -m pytest tests/library/test_pipeline_assets.py tests/library/test_crafter.py tests/library/test_colorist_assets.py tests/test_agents_formats_resume.py tests/test_agents_e2e.py -q
git diff --check
```

Use the actual Colorist test filename if the adjacent worker names it differently. Inspect every failure and run related existing resume tests after fixes.
- [x] Report passing test counts, API handoff to root for checkpoint rejection UI, and any remaining edge cases. Do not commit.

### Task 4: Runtime compatibility and rejection recovery

**Files:** `editz/agents/orchestrator.py`, `tests/library/test_pipeline_assets.py`; root owns `editz/agents/crafter.py` and `asset_checkpoints.py`.

- [x] Add a regression where a generated filter fails the actual reel's cost checks. Verify one fallback attempt, durable fallback reason, unchanged authored placeholders, and an explicit stage failure if the fallback also fails. Observe three failing assertions before implementation.
- [x] Add `Pipeline.check_asset_compatibility(plan)` using the resolved timeline and Director's shared asset checker:

```python
tracks = director.allowed_tracks(self.ctx)
info = director.beats_for(tracks[plan.music.track], director.cache_dir(music_root(self.cfg)),
                          backend=self.cfg.music.beat_backend)
errors = director.check_assets(self.ctx, plan, info)
if errors:
    raise EditError(f"reel {plan.reel} assets: " + "; ".join(errors))
```

`craft` invokes this for nonfallback requests. A failed expansion/check invokes `crafter.fallback_outcomes(ctx, plan, reason, request_ids=eligible)` once, then expands and checks the fallback once. A direct-reference error with no generated outcome never invokes fallback.
- [x] Change checkpoint 2's Crafter rejection return stage to `reframe`, with a regression proving Colorist base, stitching, tracks and camera planning do not repeat. Reframe still recomputes native camera effects before compose and QA.
- [x] Preserve an intentionally neutral completed Colorist selection through `selection_complete(ctx, reel, None)`; test `plan.look=None` remains current.
- [x] Update the existing full-run agent call expectation with three `qa/asset-review` calls. Completed test artifacts verified those calls and a successful export; the focused real-media rerun verifies the updated expectation.

## Execution evidence

Focused regressions observed RED before implementation: 9 initial failures, 4 readonly/cache failures, 6 checkpoint/panel failures, forced-look cleanup, rejection stage selection, compatibility fallback, and neutral-look completion. The combined pipeline, Crafter, Colorist, interactive and revision suite passes 87 tests. Final current-code verification passed 131 selected pipeline/controller/legacy media tests in 151.18s.

Checkpoint integration additionally consumes the root-owned rejection helper, persists an asset-review marker before consuming the decision, and places the root-owned asset summary in HTML and interactive pending data. No authored placeholders are rewritten by resolution.

The original broad run completed with 93 passes and three obsolete e2e call-count expectations in 22m24s. Those assertions were updated to include three Colorist G10 calls and their cost; the three tests then passed with real numeric validation in 230.29s.

With root authorization, `tests/agentfix.py` now supplies a restored-after-test numeric validation seam for legacy scripted-agent modules that import this harness. It applies only to Colorist baseline look publication, preserves controller G10 and hashes, and copies real graded stills/reframed video into the validation workdir. Dedicated library/gate suites and live-agent modules are excluded. Two focused regressions observed missing-helper failures, then passed; 32 pipeline/fixture regressions plus the three corrected e2e cases passed in 22.89s. The fixture is registered through an explicit import in `tests/conftest.py`.

Final verification: `git diff --check` passed. No commits were made. All original broad-run processes and focused retries completed; the final selected suite is green.
