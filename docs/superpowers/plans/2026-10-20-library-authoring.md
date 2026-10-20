# Persistent Asset Authoring Implementation Plan

> **For agentic workers:** Execute inline with test-driven development. Parent owns orchestration and tool bindings; do not edit those files or commit this shared worktree.

**Goal:** Expose bounded, pathless asset authoring with persistent replay-safe quotas and controller-only visual QA publication.

**Architecture:** `AuthoringSession` stores immutable draft snapshots and atomic state under a hash of the caller's stable scope ID. A process flock serializes reservations, preview charges and finalization. Actual static checks and renders use `fx`; a save queues successful G0–G9 for controller-supplied G10. Store publication remains the only way to allocate refs.

**Tech Stack:** Python, strict Pydantic models, existing canonical hashing/store filesystem helpers, pytest, actual `fx.render` and `fx.validation`.

## Owned files

- `editz/assetlib/authoring.py`: closed tool arguments, persisted service, real render adapters, QA handoff.
- `tests/library/test_authoring.py`: real store/compiler integration, injected expensive-render seams, small actual render smoke.
- This plan. No agent bindings, configuration, renderer, store or legacy API edits.

## Execution

- [x] Write failing tests for strict/pathless arguments, real static G0, deterministic draft IDs, persisted per-name limits, dependency pinning, and frozen digest.
- [x] Run `.venv/bin/python -m pytest tests/library/test_authoring.py -q`; confirm missing service fails.
- [x] Implement `schema`, `draft`, `draft_info`, snapshot durability, source conversion and schema limits. Use canonical content hashes, actual `prepare_asset`, and atomic state writes.
- [x] Add failing tests for measured preview counters/replay, validation caching, missing reel context, pending QA, duplicate reuse and budgets.
- [x] Implement `preview`, `validate`, `save`, `show`, `search`; persist quota charges before rendering and preserve report preview files under the session.
- [x] Add failing tests for finalization pass/fail, budget authorization, resumed finalization, interrupted publication recovery and symlink/corruption rejection.
- [x] Implement controller-only `finalize`; exact reports with G10 success or authorized budget skip pass to the immutable store. Failed G10 never publishes.
- [x] Add `fork` and actual LUT duplicate suggestions; preserve parent provenance and reject unsupported native forks explicitly.
- [x] Run focused authoring tests and library regressions, then one tiny actual graph validation through G0–G9. Record observed results below.

## API contract

```python
AuthoringSession(root, library, config=None, *, scope_id, call_id='default',
                 allowed_kinds, invention=None, provenance=None,
                 previewer=None, validator=None, reel_previewer=None,
                 budget_authorizer=None)
# schema(kind, engine), draft(**DraftArgs), preview(**PreviewArgs), validate(draft_id)
# save(draft_id, request_id=None) -> pending_qa/ref=None or published/reused real ref
# finalize(draft_id, qa_result, *, budget_token=None) -> published/rejected
# fork(ref, name=None), show(ref, with_preview=False), search(**SearchArgs)
# draft_info(draft_id) -> manifest, payload, report, preview Paths, status
# snapshot_digest(key, *, kinds=None, tags=(), moods=(), text=None)
```

`finalize` and budget tokens are never exposed by MCP argument models. Root checks ledger spending and provides a token accepted by an injected controller callback. Root accounts for images and the run USD share. Failed QA retains a consumed invention reservation to bound repeated rejected saves. Unused drafts consume no new-asset budget. Cache replay does not rerender; a new preview parameter set consumes another per-call slot. A stable scope cannot silently change its invention limits on resume.

## Verification record

- `.venv/bin/python -m pytest tests/library/test_authoring.py -q`: **31 passed**.
- `.venv/bin/python -m pytest tests/library -q`: **343 passed**.
- Actual graph G0–G9 generated valid PNG previews and remained pending G10; look and graph-look LUTs were baked through actual ffmpeg helpers, frozen before the measured gate hash, then verified by the real static renderer.
- Covered persistent replay, six-draft limits, bounded pathless models, concurrency, slot reservations before rendering, controller-authorized budget skips, rejected QA, owner rejection after queue, interrupted publication recovery, dependencies, digest freezing, corrupted payloads/previews, symlinks and renderer path traversal.
- Fresh derived look snapshots live under `drafts/<draft_id>/prepared/`; use `draft_info` or validate's content hash after materialization. Source draft IDs remain stable.
- The controller owns ledger USD-share checks, ImageBudget and visual QA dispatch. Native builtin forks remain explicitly unsupported; authorable graph/xfade/look/SVG assets can be forked. Root owns the graph-look legacy adapter integration. No commits were created.
