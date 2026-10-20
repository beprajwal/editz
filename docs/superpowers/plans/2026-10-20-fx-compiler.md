# FX Compiler Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Deliver the bounded Tier 1 expression language, graph compiler and static cost checks in spec §§6–7 and §15, without accepting filtergraph syntax from assets.

**Architecture:** A recursive-descent parser produces immutable expression nodes. A closed option table validates graph nodes and topology before the compiler substitutes runtime constants and generates labels. Static costs are additive and independent of storage, CLI and composition.

**Tech Stack:** Python 3.12, stdlib, Pydantic 2, pytest, ffmpeg synthetic probes.

This is an assigned, isolated implementation in `/tmp/editz-v07`; execution and scope are already approved. No commits or changes outside the assigned files.

## File ownership

- `editz/fx/expr.py`: immutable AST, parser, context tables, canonical serialization, runtime substitution, seeded random initialization.
- `editz/fx/whitelist.py`: closed filter and option definitions, finite numeric checks, bounds, enums and expression contexts.
- `editz/fx/graph.py`: RenderContext and graph models, static topology validation, safe compilation, generated labels and frame/size preservation.
- `editz/fx/cost.py`: CostEstimate, CostCaps, estimates, measured/estimated cap checks, plan sum and calibration cache.
- `editz/fx/__init__.py`: public entry points.
- `tests/fx/`: parser, graph, cost and real ffmpeg tests.
- `tests/security/test_fx_*.py`: denied syntax, variable, option, graph and bounds attacks.

## Task 1: Bounded expression AST

- [x] Write and run failing tests for canonical round trips, contexts, numeric/function caps and denied syntax.

```python
from editz.fx.expr import parse_expr

def test_roundtrip():
    expr = parse_expr(" sin(t) + 2^3 ")
    assert parse_expr(expr.canonical).canonical == expr.canonical
    assert expr.node_count == 6
```

Run `/Users/prajwalrajbasnet/projects/mine/editz/.venv/bin/python -m pytest tests/fx/test_expr.py tests/security/test_fx_expr.py -q`; initially fail because the module does not exist.

- [x] Implement recursive descent with explicit precedence, literal/identifier tokens, immutable nodes, exact function arities and literal slots. Reject non-ASCII grammar, forbidden punctuation, >2,000 characters, >200 nodes, >24 depth, non-finite or >1e6 literals. Reject unknown variables before emission. Runtime compilation replaces params, beat constants, progress and seeds; no `eval` or supplied syntax bypass.

Public contract:
```python
parse_expr(source: str, context: str = "filter", params=None, kind="effect") -> Expression
compile_expr(source, params, context, expression_context="filter") -> str
compile_xfade(expr, params, context) -> str
```

- [x] Run parser/security tests and verify roundtrip and seeded output stability.

## Task 2: Closed graph DSL

- [x] Add failing tests for the glow split graph, forward edges, duplicate pads, unreachable nodes, cycles, prohibited filters/options, dynamic option bounds, crop/scale and transpose invariance.

```python
from editz.fx.graph import RenderContext, compile_graph

def test_generated_labels():
    payload = {"engine":"graph","inputs":1,"frames":"same", "nodes":[
        {"id":"private","filter":"eq","params":{"brightness":0.1},"in":["in0"]}],"out":"private"}
    lines = compile_graph(payload, {}, RenderContext(width=64,height=64,fps=10,frames=10), ["r0"], "c0", "fx0")
    assert lines == ["[r0]eq=brightness=0.1:eval=frame[c0]"]
```

Run the FX graph and security suites; observe missing module failure.

- [x] Implement strict Pydantic models; reject extra keys; all consumed pads exactly once, split outputs explicit and bounded, all nodes reachable, topological ordering. Require effect/filter one input and transition two. Require `frames='same'`. Allow only the whitelist options and typed literals, parameter references/scales and permitted expressions. Check finite numeric bounds after reference/scaling. Restrict look recipes, temporal filters, square transpose and immediate crop/scale restoration.
- [x] Compile labels from topological indexes, validate runtime label/namespace identifiers, quote only compiler-generated expressions, inject seeds and filter-owned eval/geometry/framesync options. The xfade filter receives runtime duration/offset and output trimming to the owned frame count.
- [x] Run graph/security tests and ffmpeg renders for each whitelist filter family; check dimensions, frame count and deterministic bytes.

## Task 3: Static cost caps

- [x] Write failing tests for additive estimates, expression weight, temporal lookback, measured cap failures and total reel budget.

```python
from editz.fx.cost import CostCaps, check_cost

def test_measurement_also_checked():
    import pytest
    with pytest.raises(ValueError, match="cost"):
        check_cost({"cost_class":1,"est_ms_per_frame_1080":1,"measured_ms_per_frame_1080":41,"temporal_frames":1}, "effect", CostCaps())
```

- [x] Implement typed finite positive costs, per-filter defaults, context-normalized estimates, configurable transition/effect/filter/reel caps, and summed occupied-frame wall time. Provide explicit-path calibration cache loading/saving only with actual measurements; storage/CLI integration belongs to the parent.
- [x] Run cost tests then the full assigned suite.

## Task 4: Final verification

- [x] Probe real ffmpeg custom xfade on distinguishable synthetic frames; verify public progress 0 starts with A and approaches B at 1. Verify p never reaches ffmpeg.
- [x] Render whitelist representatives with tiny generated sources, fixed frames, dimensions and repeated seeded outputs.
- [x] Run `/Users/prajwalrajbasnet/projects/mine/editz/.venv/bin/python -m pytest tests/fx tests/security/test_fx_expr.py tests/security/test_fx_graph.py -q`.
- [x] Inspect changed files and report API, passing/failing evidence, integration boundaries and any unsupported spec cases. No commits, CLI, storage, compose or config changes.

## Execution evidence (2026-10-20)

- Parser and graph suites first failed because their modules were missing, then passed. Added regression tests were observed red before each targeted fix.
- Final assigned suite: `200 passed` from `.venv/bin/python -m pytest tests/fx tests/security/test_fx_expr.py tests/security/test_fx_graph.py -q`.
- Actual ffmpeg tests cover all 33 whitelist filter families, deterministic noise/random, graph frame/size invariance, AST round trips and the xfade progress convention.
- A separate full `calibrate(Path('/tmp/editz-fx-calibration-verification.json'), width=100, height=100, frames=10, fps=10)` rendered all 33 whitelist entries and recorded positive measured coefficients with reference digest `79e24babac370e3dc369b79830dec09e74e3589fcaa022aaff97ed7bfe0b10ae`.
- `CostEstimate` is shared from `editz.assetlib.models`; CostCaps mirrors the root configuration attribute names. Calibration cache records ffmpeg version, machine, dimensions, frames, measured baseline and a reference hash. Paired filters include their helper costs conservatively.
- Static numeric literals/parameter references reject out-of-bound values; dynamic expression-capable options are clamped in generated syntax. Crop dimensions and drawbox geometry use a static expression context because ffmpeg does not expose frame time there.
- Runtime caller must pass `pixel_format` when G2 requires a specific output format. The reference/gate worker has this contract. Root confirmed retaining current SHA-based noise seed mapping; builtin adapters preserve legacy chain behavior independently.
- CLI/config/store/compose and validation gates remain with their assigned owners. Independent review requested from root; all four slots were occupied during implementation. No commits made.

## Independent review corrections

- Reproduced the stateless-kind bypass with `st(0,ld(0)+0.01)`: `filter`/`look` expression contexts now deny `st`, `ld` and `random`, and their graph validation rejects temporal noise. Effects retain the seeded stateful behavior.
- Reproduced geq expressions selecting incompatible sample functions: RGB output expressions now reject `lum`, while YUV output expressions reject `r`/`g`/`b`. These errors are caught at G0.
- Reproduced the 1,999-character source whose 199-node canonical AST expanded to 2,197 characters. Parse now applies the 2,000-character cap to canonical emission as well, rejecting it at G0. A near-limit accepted expression is tested for identical AST round-trip and `compile_expr(Expression)` success.
- Each reported failure was observed red before its corresponding fix. Final assigned suite after review corrections: **219 passed**, including existing real ffmpeg probes for every whitelist filter family.
