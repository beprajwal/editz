# Library Migration Implementation Plan

> **For agentic workers:** Execute this bounded assignment inline with test-driven-development. No commits; other workers own renderer, storage and validators.

**Goal:** Copy verified legacy looks and graphic templates into the immutable library while preserving existing rendering and leaving source files intact.

**Architecture:** `migrate.py` takes secure source snapshots, builds origin=migrated manifests, calls the real validator before publishing, and returns explicit legacy-name aliases and broken-entry diagnostics. Look and graphics adapters expose stored bytes through existing legacy types. A LUT-distance helper proposes reuse to authoring callers without silently changing a migrated look's grain seed.

**Tech Stack:** Python, existing Pydantic Look/Entry/TemplateSpec models, NumPy LUT tables, asset store and canonical hashing.

**Owned files:** `editz/assetlib/migrate.py`, `tests/library/test_migrate.py`, this plan.

- [x] Write failing tests for idempotent migrations, unchanged legacy files and preserved seeded looks.
- [x] Implement secure snapshots and look adapters using `look.json`, `look.cube`, and original `legacy-entry.json` bytes.
- [x] Write failing tests for graphic template v1 bytes, metadata/defaults and ref aliases; implement the graphics adapter.
- [x] Test and implement reserved/long/colliding names, malformed/symlink source rejection, validation/G10 failure, and deterministic LUT-distance matching.
- [x] Run owned tests plus existing legacy library/graphics tests and report remaining integration boundaries.

Test command:

```sh
/tmp/editz-v07/.venv/bin/python -m pytest tests/library/test_migrate.py tests/test_library.py tests/test_graphics.py -q
```

Public API: `migrate(library, luts_dir=None, graphics_dir=None, *, validator=None, qa=None, workdir=None) -> MigrationReport`; `resolved_look(asset) -> ResolvedLook(entry, cube, seed_name)`; `augment_graphics(legacy_library, assets_by_ref) -> legacy Library`; `load_graphics(user_dir, assets_by_ref)`; `find_duplicate_look(library, table, finish, threshold) -> (StoredAsset, distance) | None`.

## Verification

`/tmp/editz-v07/.venv/bin/python -m pytest tests/library/test_migrate.py tests/test_library.py tests/test_graphics.py -q`: 41 passed.

Migration adapter tests inject explicit gate reports; the default path calls the real validator and never fabricates G10. The validation worker is adding its migrated-LUT branch and exact graphic-payload support. Full measured migration smoke remains an integration check after that branch lands.
