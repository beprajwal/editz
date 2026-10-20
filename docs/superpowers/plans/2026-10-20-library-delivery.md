# v0.7 delivery map

The approved design is [the generative library spec](../specs/2026-10-20-generative-library-design.md).
This file tracks the implementation order and integration contracts. Each bounded
subsystem has its own test-first implementation plan. The owner has approved
implementation, PRs with rebase merges, local macOS/Linux CI, and notes-only
milestone releases. v0.8–v0.11 are subsequent milestones.

## Delivery order

- [x] #70: strict manifests, parameter validation, reference parsing, JCS and payload hashes.
- [x] #71: immutable store, publish transactions, reviews, dependencies, overlays and pins.
- [x] #72: rebuildable SQLite search with deterministic ranking and availability filtering.
- [x] #73: bounded expression AST, canonical emission, context variables and security corpus.
- [x] #74: typed graph whitelist and compiler, generated labels and structural validation.
- [x] #75: built-in transition/effect assets preserving existing render behavior.
- [x] #76: legacy LUT/graphics migration and backward-compatible resolution.
- [x] #77: reference media and validation gates G0–G9 with hostile/broken fixtures.
- [x] #78: estimated/measured costs, calibration and per-plan cost limits.
- [x] #80: additive plan fields, expansion, stable asset locks and compose/export integration.
- [x] #79: persisted authoring tools, Crafter, invention limits and fallback resolution.
- [x] #81: library CLI, offline review page, checkpoint assets and rejection.
- [x] #82: visual asset QA with a persisted budget-aware skip result.
- [x] Independent spec compliance review, followed by code-quality review.
- [ ] Full frozen-source local CI on macOS and Linux; no binary compilation.
- [ ] PRs, rebase merges, issue closure and notes-only v0.7 release.

## Boundaries

`editz/assetlib/` owns models, immutable storage, reviews, indexing, migration,
built-ins and plan resolution. `editz/fx/` owns expression parsing, filter-option
whitelists, graph compilation, rendering, gates and cost. The old `editz/library.py`
remains the legacy LUT API until its callers can resolve both representations.

The store accepts only safe relative payload names and verifies content on read.
Publish requires a gate report bound to the exact content hash. Dependencies are
pinned before hashing. Display text, provenance, reviews, previews and validation
are not semantic hash inputs. Deleted locked assets remain readable from trash;
rejected assets are excluded from discovery and new plan resolution.

The expression/compiler modules accept structured values only. User labels are
never emitted into ffmpeg syntax. No file-reading filter, timing-changing filter
or source is admitted. Compilation receives dimensions, fps, beats and seed from
trusted runtime context. Numeric bounds apply after parameter substitution.

Plan expansion preserves authored `plan.json`, writes `plan.expanded.json` and
`assets.lock.json`, and is shared by compose and export digest calculations.
Legacy look grain keeps its original name-derived seed. Existing plans without
asset references retain their existing output and fingerprints.

Authoring uses the same binder and ToolSpecs in all runners. Drafts, limits,
gate evidence and request outcomes survive process restarts. The interactive
runner's repeated resume must not duplicate publication or recharge a completed
task. Crafter failures resolve to the required fallback before checkpoint 1.

## Initial evidence

At base `d8ba1ca`, the focused baseline passed: 96 tests covering the existing LUT
library, configuration and edit schema. Implementation worktree:
`/tmp/editz-v07`, branch `feat/generative-library`.

## Final review

Independent subsystem and integration reviews covered the approved v0.7 scope.
Corrections include shared publication, rejection propagation through overlays and
dependencies, checkpoint repair, owner-scoped use counts, quota/replay recovery,
machine-bound calibration, bounded garbage collection and truthful authoring
provenance. Generated session definitions include the Crafter and visual asset QA.
The owner's approved native camera-cost exception is recorded in spec decision 12;
newly authored processing retains the strict limits.

Frozen source CI and delivery evidence will be attached to the pull request.
