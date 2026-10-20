# Native Whip Graph Extensions Implementation Plan

> **For agentic workers:** Execute this bounded approved plan inline with TDD. Do not commit; the parent owns integration and independent review.

**Goal:** Allow a transition graph to extend the native spherical whip without changing camera motion, edit timing, or ordinary native rendering.

**Architecture:** `Graph.base="whip"` delegates camera movement to the existing whip. Verified expansion derives `Transition.base`, which propagates through `Resolved`. The join applies the native blur, pads the swept outgoing/incoming half-spans to the graph's fixed duration, and replaces exactly that duration. Validation uses the real native spherical preview as both source and baseline; authored graph cost remains capped.

**Tech Stack:** Python/Pydantic, the existing graph compiler, FFmpeg, pytest.

---

## Task 1: Schema and trusted runtime marker

- [ ] Add failing tests in `tests/fx/test_whip_base.py` for accepted two-input transition base, rejected false bases and other kinds, and strict xfade expression payloads.
- [ ] Add `base: Literal["whip"] | None = None` to `editz/fx/graph.py::Graph`; reject a non-transition base in `validate_graph`.
- [ ] Add the same optional marker to `editz/edit.py::Transition`, valid only for asset transitions with horizontal direction; enforce same-source in the existing reel validator.
- [ ] Derive and validate the marker from graph bytes in `editz/assetlib/expand.py`; reject supplied hints that disagree with verified payloads.
- [ ] Propagate through `editz/transitions.py::resolve`, using whip's quarter-beat default, and let the existing sweep calculation see the base. Extend only the early guard in `editz/reframe.py::clip_sweeps`.

## Task 2: Exact timeline and graph cost

- [ ] Add failing real FFmpeg tests in `tests/library/test_whip_asset.py`: modified pixels confined to the transition span, unchanged frame count and cut positions, native pose equality, adjacent mixed transitions.
- [ ] Extend `Resolved` with the optional marker and include it in `as_dict` only when present.
- [ ] Extend `join_graph` only for authored whip bases. Preserve every ordinary native branch. Feed two padded swept halves to the existing compiled graph, preserving the prefix and suffix exactly.
- [ ] Have `transition_program` require the resolved marker to match the verified graph, and keep normal strict cost checks.
- [ ] Report the package-owned native baseline separately in `check_plan_cost`; never exempt the authored graph's estimate or measurement.

## Task 3: Real preview and gates

- [ ] Add failing real preview tests comparing native `.cmd` pose scripts, native baseline pixels, deterministic output, and successful G0–G9 with G10 still pending.
- [ ] In `editz/fx/render.py`, delegate base whip to `camera_preview` using the exact package manifest and fixed native direction. Apply the authored graph to the native blurred halves.
- [ ] The baseline uses the same native sweep and neutral postprocess; reference frames are the real swept sequence. Keep native camera processing visible separately, and let G9 compare only matching work.
- [ ] Add excessive authored cost and forged builtin-origin regressions; existing trusted native exception must never apply to graph extensions.

## Verification

Run `.venv/bin/python -m pytest tests/fx/test_whip_base.py tests/library/test_whip_asset.py -q` after each RED/GREEN cycle. Then run the existing transition, graph, rendering, expansion, camera-preview and gate suites. Parent owns full-suite integration and independent review. No commits.
