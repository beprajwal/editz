# Asset resolution and lock implementation plan

> **For agentic workers:** Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Resolve authored references once and preserve exact asset identity across re-renders.

**Architecture:** A pure `expand_plan` accepts an authored plan, a library resolver,
an optional existing lock and explicit request outcomes. It validates params and
keyframes, pins dependencies, and lowers native transition/push-in assets. An I/O
wrapper writes expanded artifacts without changing authored `plan.json`.

**Tech Stack:** Python, existing strict models, atomic JSON writer and pytest.

## Task 1: Pure resolution

Files: `editz/assetlib/expand.py`, `tests/library/test_expansion.py`.

- [x] Test first resolution, existing-lock reuse, hash mismatch, unavailable refs,
  parameter bounds, nonanimatable keyframes, and explicit fallback resolution.
- [x] Run new tests and confirm the missing module fails.
- [x] Implement:

```python
class AssetLock(BaseModel):
    model_config = STRICT
    version: Literal[1] = 1
    assets: dict[AssetRef, Sha256] = {}
    dependencies: dict[AssetRef, Sha256] = {}

@dataclass
class Expansion:
    plan: ReelPlan
    lock: AssetLock
    assets: dict[str, object]
    provenance: list[dict]
```

For each use, prefer its existing locked hash; reject a disagreement with a hash
already in the authored ref. Resolve through `library.get`. Only an existing lock
permits a tombstoned object; new plans require an offered asset. Check kind,
defaults, parameter bounds and animation flags. Replace uses with full hash refs.
Record dependencies by full pinned ref. Never resolve `new:` without an explicit
outcome or `use_fallbacks=True`.

## Task 2: Native adapters and durable artifacts

- [x] Test that builtin transitions become identical native `Transition` values,
  push-in becomes the native spherical FOV adjustment, and authored plans remain
  unchanged.
- [x] Lower builtin transition uses with `native_transition`, retaining the
  authored frames/beats. Lower push-in into the existing field; reject multiple
  competing push-in definitions. Keep all other stack uses in original order.
- [x] Add `expand_project(project,reel,cfg)` to load/save the existing lock,
  `plan.expanded.json`, and `expansion.json` beside `plan.json`.
- [x] Run pure expansion and existing schema tests; compose/reframe/export will
  share this wrapper in the renderer integration task.
