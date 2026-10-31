"""Tier 2 effects and filters in a reel (spec §11.3): the clip is pre-rendered, then fed to compose.

compose builds one ffmpeg graph from the reframed clips. A Tier 2 entry in a clip's effect stack cannot live in that
graph, so the clip's own chain is rendered in steps instead, in stack order:

    reframed clip → timing (speed pieces) + native effects + Tier 1 entries before the first Tier 2 entry  (ffmpeg)
                  → Tier 2 entry (sandbox, chunked, cached by asset hash + params + input stamp)
                  → Tier 1 entries up to the next Tier 2 entry (ffmpeg) → ...

and compose then takes the result as an already timed input (identity timing) with the Tier 1 entries after the
last Tier 2 entry in its graph as usual. Intermediates are lossless (x264 qp 0). Tier 2 transitions and whole-reel
filters are not rendered in reels yet; the Crafter never places one there, and compose refuses a plan that does.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path

from editz.assetlib.models import resolve_params
from editz.raster import ffmpeg_argv, run_bytes
from editz.timeline import Piece

STEP_TIMEOUT = 1800


def is_tier2(asset) -> bool:
    return asset.manifest.engine == "python"


@dataclass
class ClipSteps:
    """How one clip's effect chain is split around its Tier 2 entries."""

    prefix: object  # Effects: native fields + Tier 1 entries before the first Tier 2 entry
    steps: list  # [("tier2", AssetUse) | ("tier1", Effects)]
    suffix: object | None  # Effects: Tier 1 entries after the last Tier 2 entry (compose renders these)


def split_stack(fx, assets) -> ClipSteps | None:
    """None when the clip has no Tier 2 entry (compose renders it exactly as before)."""
    if fx is None or not fx.stack:
        return None
    from editz.edit import Effects
    marks = [j for j, use in enumerate(fx.stack) if is_tier2(assets[use.ref])]
    if not marks:
        return None
    for j in marks:
        use = fx.stack[j]
        if use.keyframes:
            raise ValueError(f"{use.ref}: Tier 2 parameters cannot be keyframed")
    steps = []
    for n, j in enumerate(marks):
        steps.append(("tier2", fx.stack[j]))
        following = fx.stack[j + 1:marks[n + 1]] if n + 1 < len(marks) else []
        if following and n + 1 < len(marks):
            steps.append(("tier1", Effects(stack=list(following))))
    tail = fx.stack[marks[-1] + 1:]
    return ClipSteps(prefix=fx.model_copy(update={"stack": list(fx.stack[:marks[0]])}), steps=steps,
                     suffix=Effects(stack=list(tail)) if tail else None)


def identity_timing(t):
    """A clip that is already timed: every frame once, at the reel rate."""
    return replace(t, fps=t.out_fps, f0=0, f1=t.out_frames, pieces=(Piece(0, t.out_frames, 1.0, "none"),))


def _ffmpeg_pass(source: Path, graph: str, label: str, fps: Fraction, frames: int, out: Path, run) -> Path:
    rate = f"{fps.numerator}/{fps.denominator}"
    cmd = ffmpeg_argv("-threads", "1", "-i", str(source), "-filter_complex_threads", "1", "-filter_complex", graph,
                      "-map", f"[{label}]", "-an", "-frames:v", str(frames), "-r", rate, "-c:v", "libx264",
                      "-preset", "ultrafast", "-qp", "0", "-threads", "1", "-pix_fmt", "yuv420p", str(out))
    code, _, err = run(cmd, STEP_TIMEOUT, None)
    if code != 0 or not out.is_file():
        raise ValueError(f"Tier 2 pre-render pass failed ({code}): {err.strip()[-300:]}")
    return out


def prerender_clip(i, clip_file: Path, t, split: ClipSteps, assets, context, *, work: Path, cache_dir: Path,
                   fx_cfg, cli: str, start_s: float, beats_reel: list[float], bpm, salt: str, caps=None,
                   coefficients=None, run=run_bytes, sandbox_run=None) -> Path:
    """Render clip i through its prefix, Tier 2 and middle Tier 1 steps; returns the timed clip compose takes."""
    from editz.assetlib.rendering import effect_stack
    from editz.compose import clip_graph
    from editz.tier2.runner import FxJob, render_video
    from editz.tier2.sandbox import default_run
    work.mkdir(parents=True, exist_ok=True)
    width, height, frames, fps = context.width, context.height, t.out_frames, Fraction(t.out_fps)
    lines = effect_stack(split.prefix, assets, 0, context, start_s, beats_reel, bpm, salt, caps=caps,
                         coefficients=coefficients)
    current = _ffmpeg_pass(clip_file, clip_graph(0, t, lines), "c0", fps, frames, work / f"c{i}-0.mp4", run)
    for n, (step, item) in enumerate(split.steps, 1):
        out = work / f"c{i}-{n}.mp4"
        if step == "tier2":
            asset = assets[item.ref]
            values = resolve_params(asset.manifest.params, item.params)
            spec = FxJob(kind="filter" if asset.manifest.kind == "filter" else "effect",
                         code=asset.payload()["processor.py"], params=values, fps=fps, seed=context.seed,
                         beats=tuple(beats_reel), clip_start_s=start_s)
            render_video(spec, [current], out, width=width, height=height, frames=frames, fx=fx_cfg, cli=cli,
                         asset_sha256=asset.manifest.content_sha256, cache_dir=cache_dir, repeat=False,
                         timeout=fx_cfg.reel_timeout_s, run=sandbox_run or default_run)
        else:
            lines = effect_stack(item, assets, 0, context, start_s, beats_reel, bpm, salt, caps=caps,
                                 coefficients=coefficients)
            graph = clip_graph(0, identity_timing(t), lines)
            _ffmpeg_pass(current, graph, "c0", fps, frames, out, run)
        current = out
    return current


def tier2_cost(asset):
    """The cost check_plan sums for a Tier 2 use: the measured G9 time from its validation (estimate as floor)."""
    from editz.assetlib.models import CostEstimate
    samples = (getattr(asset, "validation", None) or {}).get("gates", {}).get("G9", {}).get("samples", [])
    measured = [s.get("measured_ms_per_frame_1080") for s in samples if isinstance(s, dict)]
    measured = [m for m in measured if isinstance(m, (int, float)) and math.isfinite(m)]
    cost = asset.manifest.cost
    return CostEstimate(cost_class=4, est_ms_per_frame_1080=cost.est_ms_per_frame_1080,
                        measured_ms_per_frame_1080=max(measured) if measured else cost.measured_ms_per_frame_1080)
