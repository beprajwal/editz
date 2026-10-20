# Library Store and Search Implementation Plan

> **For agentic workers:** Execute inline using the approved bounded assignment and test-driven-development. No commits; other workers own models, compiler, config and CLI.

**Goal:** Publish verified immutable assets, replay owner reviews, resolve dependencies and overlays, and offer deterministic SQL-filtered search.

**Architecture:** `store.py` owns safe filesystem operations, locking and immutable object publication. `reviews.py` replays append-only decisions; `resolve.py` handles dependency and overlay rules; `index.py` builds a disposable SQLite FTS cache from authoritative objects/reviews. The public `Library` facade delegates to these modules.

**Tech Stack:** Python 3.12, pathlib/os/fcntl/sqlite3, existing strict Pydantic asset models and canonical hashing.

## Files and test cycle

- `editz/assetlib/store.py`, `tests/library/test_store.py`: publish/get/list/inspect; validate every gate and hash; atomic manifest-last publication; monotonic refs repair; reserved names; path/size guards and concurrent writes.
- `editz/assetlib/reviews.py`, `tests/library/test_reviews.py`: append fsynced records; per-version and name-wide rejection; corruption refuses reuse; tombstone/restore and lock-aware GC.
- `editz/assetlib/resolve.py`, `tests/library/test_resolve.py`: explicit overlay pins, ambiguity errors, pinned dependency kind/depth/cycle checks, rejection propagation.
- `editz/assetlib/index.py`, `tests/library/test_index.py`: FTS text search with quoted tokens, deterministic score/ref ordering, SQL availability filtering, rebuild after object/review changes.

- [x] Write tests using a tiny graph payload and validation records bound to `content_sha256`; observe missing-store failures.
- [x] Implement safe IO, publication and read verification. Re-run `test_store.py` until passing.
- [x] Write and observe failing review/recovery/dependency/overlay tests; implement only owned modules, then rerun.
- [x] Write and observe failing search/GC/security/concurrency tests; implement and rerun.
- [x] Run all owned tests and model tests, inspect diff, report demonstrated behavior and any remaining gaps.

Test command:

```sh
/Users/prajwalrajbasnet/projects/mine/editz/.venv/bin/python -m pytest tests/library/test_store.py tests/library/test_reviews.py tests/library/test_resolve.py tests/library/test_index.py -q
```

Validation fixtures require each G0–G9 to contain `passed: true`, and G10 to pass normally or explicitly skip for budget with `qa-skipped`. `inspect()` may expose rejected/deleted records; ordinary `get()` must refuse them. `allow_deleted=True` requires an explicitly hash-pinned reference and reads retained trash only.

## Verification and integration boundaries

- `/tmp/editz-v07/.venv/bin/python -m pytest tests/library -q`: 278 passed after implementation.
- Owned store/review/resolve/index tests exercise concurrent publishers, rename interruption, integrity checks, caps, hostile files, rejection propagation, pins, trash, retention, SQL filtering, FTS escaping and cache corruption.
- `Library.pin_dependencies()` must precede hashing and gate evaluation. `publish()` requires matching successful G0–G10, with only explicit budget-skipped G10 accepted.
- `seed_builtin(name, validation=None)` stays explicit; without a supplied real report it lazily calls `editz.fx.validation.validate_asset`. That external validator is owned by the integration task.
- `record_use(ref, export_id)` is for approved exports only, called after checkpoint 2 approval.
- Near-copy visual comparison and LUT distance decisions remain with validation/migration. No fake render gates or implicit builtin validation are supplied by this layer.
