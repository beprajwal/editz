# Built-in asset adapters implementation plan

> **For agentic workers:** Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Expose the existing transitions/effects as immutable library assets without changing their output.

**Architecture:** Package-owned descriptors select existing native primitives;
they contain no agent-provided filter strings. Hash the descriptor and manifest
semantics. Expansion lowers transitions and spherical push-in to native fields.
Other effects compile through the existing `effects.chain`, with trusted renamed
labels for stack composition.

**Tech Stack:** Python, Pydantic, existing ffmpeg filter builders, pytest.

## Task 1: Descriptors and identity

Files: `editz/assetlib/builtins.py`, `tests/library/test_builtins.py`.

- [x] Add tests for all eleven names, repeatable hashes, reserved names, parameter
  bounds, and rejection of unknown primitives.
- [x] Run the new test module; expect a missing-module failure.
- [x] Implement `builtin_asset(name)` returning `(Manifest, payload)`. Payload is
  `{"builtin.json": canonical_json({"primitive": name})}`; manifest version is 1,
  origin/engine are builtin, creation time fixed at 2026-10-20 UTC.
- [x] Declare cut/dissolve/slide/zoom/blur/whip transitions; effect descriptors
  are push-in/vignette-pulse/flash/glow/grain. Parameters use the exact existing
  bounds: push-in 0–.3, glow 0–.6, grain integer 0–30.

## Task 2: Preserve existing filters

- [x] Golden-test `native_transition(use)` against each native transition and
  `native_effect(use)`/`builtin_chain()` against `effects.chain` for each effect.
- [x] Use `resolve_params` before creating native models; reject keyframes until
  a primitive has an explicit animation implementation.
- [x] Implement `native_transition` as validated `Transition(type=primitive,
  direction=params.get("direction", "left"))`. Caller retains frames/beats.
- [x] Implement `native_effect` by mapping the descriptor to the corresponding
  `Effects` field. Construct one effect at a time, preserving stack order.
- [x] Run the golden tests with existing `test_effects.py` and `test_transitions.py`.

Builtin identity is verified against package-owned descriptor bytes; a manifest
whose origin merely says builtin does not acquire this trust.
