# Asset plan schema implementation plan

> **For agentic workers:** Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Represent library uses and invention requests without accepting ambiguous plans.

**Architecture:** Put reusable strict asset-use models in `assetlib/plan.py`, importing
only the asset models. Extend the existing edit schema additively. Runtime
resolution later checks kind compatibility, parameter bounds and availability.

**Tech Stack:** Python, Pydantic and pytest.

## Task 1: New data types

Files: `editz/assetlib/plan.py`, `tests/library/test_asset_plan.py`.

- [x] Test round-trip of pinned refs and `new:r1`, reject unsafe ref syntax,
  duplicate/non-increasing parameter keyframes, invalid parameter values, and
  a request without a fallback or justification.
- [x] Run the new tests, expecting import failure before implementation.
- [x] Implement these strict models:

```python
class ParamKeyframe(BaseModel):
    model_config = STRICT
    p: Annotated[float, Field(ge=0, le=1)]
    params: Annotated[dict[ParamName, ParamValue], Field(min_length=1, max_length=24)]

class AssetUse(BaseModel):
    model_config = STRICT
    ref: AssetRef | NewRef
    params: Annotated[dict[ParamName, ParamValue], Field(max_length=24)] = {}
    keyframes: Annotated[list[ParamKeyframe], Field(max_length=20)] = []

class AssetRequest(BaseModel):
    model_config = STRICT
    id: RequestId
    kind: Kind
    intent: Annotated[str, Field(min_length=1, max_length=500)]
    where: Annotated[str, Field(max_length=200)] = ""
    constraints: Constraints = Constraints()
    fallback_ref: AssetRef
    justification: Annotated[str, Field(min_length=1, max_length=500)]

class Invention(BaseModel):
    model_config = STRICT
    level: Literal["off", "low", "normal", "bold"]
    why: Annotated[str, Field(min_length=1, max_length=500)]
```

`RequestId` is `[a-z0-9][a-z0-9-]{0,23}` and `NewRef` prepends `new:`.
Validate text for control/bidi characters, increasing progress and finite scalar
values. `asset_uses(plan)` yields uses in transition, effect-stack and reel-filter order.

## Task 2: Extend ReelPlan

- [x] Add tests for asset transition iff rules, stack/filter limits, duplicate
  requests, dangling placeholders, and wrong request kinds at use sites.
- [x] Add `"asset"` and `asset: AssetUse | None` to `Transition`.
- [x] Add a four-item `stack` to `Effects` and include it in `any()`.
- [x] Add three-item `filters`, eight-item `asset_requests` and optional `invention`
  to `ReelPlan`; allow pinned look/graphic references alongside legacy names.
- [x] In existing after validators, require the asset iff type is asset; require
  every placeholder to identify a declared request and its use-site kind.
- [x] Run new tests and existing edit/effects/transitions/graphics schema tests.

No renderer consumes unresolved `new:` refs. Expansion will resolve them or use
the validated fallback before a plan reaches checkpoint 1 or compose.
