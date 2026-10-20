# Native Camera Preview Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Preview package-owned push-in and whip assets using the same spherical camera and composition functions as native reel rendering.

**Architecture:** A trusted moving reference clip becomes a deterministic 2:1 equirectangular fixture. Native `reframe.render_clip` applies the existing `poses_for`, `effects.apply_push`, `transitions.apply_sweep`, sendcmd and v360 path; native `transitions.join_graph` supplies whip blur and joining. Neutral full-length camera projections become validation references, and native processing timings exclude fixture preparation.

**Tech Stack:** Existing editz reframe/camera/transitions modules, stdlib, Pydantic models, ffmpeg/ffprobe, pytest.

The user approved the underlying design and root assigned this bounded implementation. No additional approval or commits. Other agents own FX rendering/validation and must not be reverted.

## Ownership and API

Create only `editz/assetlib/camera_preview.py`, `tests/library/test_camera_preview.py`, and this plan.

```python
camera_preview(manifest, params, reference_pair, workdir, context, baseline=False,
               *, timeout=30, max_video_bytes=64 * 1024 * 1024, run=run_bytes) -> CameraPreview
```

`CameraPreview` holds `video: Path`, `reference: ReferencePair`, `processing_s: float`, `elapsed_s: float`. The reference pair contains neutral outgoing/incoming spherical projections, so G6 and identity compare the same geometric fixture. `baseline=True` suppresses push, sweep and blur but runs the corresponding projection/join stages for G9 subtraction. All outputs are lossless x264, yuv420p, requested dimensions and frames, at the requested fps and a 1/90000 MP4 timebase.

## Task 1: Native plans and golden poses

- [x] Add failing tests for push-in strength .2 and an eight-frame rightward whip. Derive native paths with FOV 62, outgoing yaw 0 and incoming yaw ±70; verify exact golden values.

```python
assert push_fovs == [62.0, 60.0625, 55.8, 51.5375, 49.6]
assert outgoing_yaws == [2.1875, 8.75, 19.6875, 35.0]
assert incoming_yaws == [35.0, 50.3125, 61.25, 67.8125]
```

- [x] Run `.venv/bin/python -m pytest tests/library/test_camera_preview.py -q`, observe missing module failure.
- [x] Add immutable camera clip/preview result types and a native plan factory. Reject non-package-owned manifests, invalid parameters, mismatched fixture/context and unsupported dimensions/format before launching commands. Build native `ClipInput`/`CameraPath` objects rather than a graph approximation.

## Task 2: Bounded exact rendering

- [x] Add real ffmpeg tests for push-in zero-strength identity, nonzero camera command equality, fixed output frames/size/timebase, whip direction and repeated decoded-frame hashes.
- [x] Add a runner wrapper with one adapter deadline, bounded stderr/stdout, per-file output caps, single-thread lossless encoding and benchmark collection. Use `render_to` for the spherical fixture and final join, and `render_clip` for every projected video.
- [x] Generate the 2:1 sphere by rescaling the provided moving reference A. Both whip sides use that same source. Generate full neutral projections for gate references, then render the native effect or transition. For odd requested preview lengths, native whip duration rounds down to an even span while total fixture frames remain unchanged.
- [x] Run focused real-render tests and verify native scripts equal `sendcmd_script` for the golden poses. The helper must not waive native endpoint differences on short whips.

## Task 3: Integration handoff

- [x] Run `.venv/bin/python -m pytest tests/library/test_camera_preview.py tests/test_camera.py tests/test_effects.py tests/test_transitions.py tests/test_reframe.py -q`.
- [x] Give the gate worker the final callable and exact neutral-reference/baseline semantics. Report actual default-size endpoint probes, durations, deterministic hash evidence and any inherited native limitations. No render/validation edits or commits.

## Verification and integration evidence

- Initial test collection failed for the missing module; implementation then passed all three focused tests.
- `.venv/bin/python -m pytest tests/library/test_camera_preview.py tests/test_camera.py tests/test_effects.py tests/test_transitions.py tests/test_reframe.py -q`: **38 passed**.
- Default 540×960, 30 fps, 30-frame whip probe: right endpoint PSNR 34.72/38.53 dB; left endpoint PSNR 34.67/41.42 dB. Both have 30 frames and timebase 1/90000.
- The gate worker received the final `CameraPreview` callable and return fields. No FX render/validation files were edited.
- Real G9 limitation reported to root and gate owner: at 540×960, push-in over 120 frames measured 6.314 s of native output processing versus 0.933 s for native static-camera baseline (179.37 ms extra/frame normalized to 1080p). Whip over 30 frames measured 1.716 s versus 0.369 s (179.60 ms/frame). These exceed current effect/transition defaults. Baseline already uses the same equirectangular source, native projection and encoding, with movement suppressed; the extra work is the documented per-command v360 remap rebuild.
- An exploratory automatic-filter-thread probe retained deterministic decoded hashes but did not improve those costs materially (181.23 ms push-in, 170.93 ms whip). Production retains fixed threading. No gate waiver or misleading baseline subtraction was introduced.
- Native short whips retain their inherited nonzero endpoint sweep/blur; this adapter does not alter camera poses to manufacture endpoint identity.

Root requested a direct 1080×1920 check to rule out preview normalization overhead. The actual 12-frame runs measured whip 2.988 s native minus 0.915 s static = **172.75 ms/frame**, and push-in 2.603 s minus 0.571 s = **169.33 ms/frame**. Each call completed in under five wall seconds with a 120-second cap. The 540p normalization is not responsible for the cap failure. Adapter delivery is complete; G9 publication of these native assets remains blocked pending an explicit native-compatibility/baseline/cap design decision by root. Current code retains measured failures and has no exception or gate waiver.
