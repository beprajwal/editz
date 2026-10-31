"""Tier 2 effects and filters in a reel (spec §11.3): the clip is pre-rendered, then fed to compose.

compose builds one ffmpeg graph from the reframed clips. A Tier 2 entry in a clip's effect stack cannot live in that
graph, so the clip's own chain is rendered in steps instead, in stack order:

    reframed clip → timing (speed pieces) + native effects + Tier 1 entries before the first Tier 2 entry  (ffmpeg)
                  → Tier 2 entry (sandbox, chunked, cached by asset hash + params + input stamp)
                  → Tier 1 entries up to the next Tier 2 entry (ffmpeg) → ...

and compose then takes the result as an already timed input (identity timing) with the Tier 1 entries after the
last Tier 2 entry in its graph as usual. Intermediates are lossless (x264 qp 0).

Transitions (#114): compose's join graph splits each transition span into [xa<i>] (the outgoing tail) and [xb<i>]
(the incoming head), `d` frames each, and expects [xf<i>] back. For a Tier 2 transition a first pass renders the
same graph with those two spans as extra lossless outputs; the sandbox turns them into the `d`-frame span, which
the final pass reads as one more input in place of [xf<i>]. Whole-reel filters: compose renders the video with
the Tier 1 filters before the first Tier 2 one, then each later step (sandbox, or ffmpeg for Tier 1 filters in
between) runs over the whole video, and the result is re-encoded with compose's own settings. Every step keeps the
frame count and rate, so the audio built afterwards stays in sync.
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


def pending_transition(i: int) -> tuple[str, ...]:
    """A frame-exact stand-in for a Tier 2 transition's [xf<i>] (replaced before the final pass)."""
    return (f"[xa{i}][xb{i}]blend=all_expr=A[xf{i}]",)


def _span_lines(i: int) -> tuple[str, ...]:
    return (f"[xa{i}]split[xa{i}s][xa{i}p]", f"[xb{i}]split[xb{i}s][xb{i}p]",
            f"[xa{i}p][xb{i}p]blend=all_expr=A[xf{i}]")


def _input_lines(i: int, index: int, fps: Fraction) -> tuple[str, ...]:
    rate = f"{fps.numerator}/{fps.denominator}"
    return (f"[{index}:v]settb={fps.denominator}/{fps.numerator},setpts=N/({rate}*TB)[xf{i}]",
            f"[xa{i}]nullsink", f"[xb{i}]nullsink")


def render_transitions(trs, jobs: dict, graph_for, clip_files: list[Path], *, fps: Fraction, width: int,
                       height: int, assets, work: Path, cache_dir: Path, fx_cfg, cli: str, beats_reel, starts,
                       run=run_bytes, sandbox_run=None):
    """Render every Tier 2 transition span in the sandbox. graph_for(trs) builds compose's video graph.
    Returns (inputs, trs) for the final pass: the clip files plus one rendered span per Tier 2 transition."""
    from editz.tier2.runner import FxJob, render_video
    from editz.tier2.sandbox import default_run
    work.mkdir(parents=True, exist_ok=True)
    probe = [replace(r, graph=_span_lines(r.clip)) if r.clip in jobs else r for r in trs]
    outputs = []
    for i in sorted(jobs):
        outputs += [(f"[xa{i}s]", work / f"xa{i}.mp4"), (f"[xb{i}s]", work / f"xb{i}.mp4")]
    rate = f"{fps.numerator}/{fps.denominator}"
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
           *[a for c in clip_files for a in ("-i", str(c))], "-filter_complex_threads", "1",
           "-filter_complex", graph_for(probe), "-map", "[v]", "-f", "null", "-"]
    for label, path in outputs:
        cmd += ["-map", label, "-an", "-r", rate, "-c:v", "libx264", "-preset", "ultrafast", "-qp", "0",
                "-pix_fmt", "yuv420p", str(path)]
    code, _, err = run(cmd, STEP_TIMEOUT, None)
    if code != 0:
        raise ValueError(f"Tier 2 transition span pass failed ({code}): {err.strip()[-300:]}")
    inputs, final = list(clip_files), []
    for r in trs:
        if r.clip not in jobs:
            final.append(r)
            continue
        job = jobs[r.clip]
        asset = assets[job["use"].ref]
        span = work / f"xf{r.clip}.mp4"
        spec = FxJob(kind="transition", code=asset.payload()["processor.py"],
                     params=resolve_params(asset.manifest.params, job["use"].params), fps=fps,
                     seed=job["context"].seed, beats=tuple(beats_reel),
                     clip_start_s=float(Fraction(starts[r.clip] - r.half) / fps))
        render_video(spec, [work / f"xa{r.clip}.mp4", work / f"xb{r.clip}.mp4"], span, width=width, height=height,
                     frames=r.frames, fx=fx_cfg, cli=cli, asset_sha256=asset.manifest.content_sha256,
                     cache_dir=cache_dir, repeat=False, timeout=fx_cfg.reel_timeout_s,
                     run=sandbox_run or default_run)
        final.append(replace(r, graph=_input_lines(r.clip, len(inputs), fps)))
        inputs.append(span)
    return inputs, final


def split_filters(filters, assets):
    """(Tier 1 filters compose renders in its graph, the steps after them) for the reel-level filter list."""
    marks = [j for j, use in enumerate(filters) if is_tier2(assets[use.ref])]
    if not marks:
        return list(filters), []
    for j in marks:
        if filters[j].keyframes:
            raise ValueError(f"{filters[j].ref}: Tier 2 parameters cannot be keyframed")
    steps, run_ = [], []
    for use in filters[marks[0]:]:
        if is_tier2(assets[use.ref]):
            if run_:
                steps.append(("tier1", run_))
                run_ = []
            steps.append(("tier2", use))
        else:
            run_.append(use)
    if run_:
        steps.append(("tier1", run_))
    return list(filters[:marks[0]]), steps


def post_filters(video: Path, steps, context, *, frames: int, fps: Fraction, assets, work: Path, cache_dir: Path,
                 fx_cfg, cli: str, beats_reel, encode: list[str], caps=None, coefficients=None, run=run_bytes,
                 sandbox_run=None) -> None:
    """Run the reel-level steps after the first Tier 2 filter over the whole composed video, then put the result
    back in place of `video`, re-encoded with compose's settings (`encode`), at the same frame count and rate."""
    from editz.assetlib.rendering import compile_program
    from editz.tier2.runner import FxJob, render_video
    from editz.tier2.sandbox import default_run
    work.mkdir(parents=True, exist_ok=True)
    current = video
    rate = f"{fps.numerator}/{fps.denominator}"
    for n, (step, item) in enumerate(steps, 1):
        out = work / f"reel-{n}.mp4"
        if step == "tier2":
            asset = assets[item.ref]
            spec = FxJob(kind="filter", code=asset.payload()["processor.py"],
                         params=resolve_params(asset.manifest.params, item.params), fps=fps, seed=context.seed,
                         beats=tuple(beats_reel))
            render_video(spec, [current], out, width=context.width, height=context.height, frames=frames, fx=fx_cfg,
                         cli=cli, asset_sha256=asset.manifest.content_sha256, cache_dir=cache_dir, repeat=False,
                         timeout=fx_cfg.reel_timeout_s, run=sandbox_run or default_run)
        else:
            lines = [f"[0:v]settb={fps.denominator}/{fps.numerator},setpts=N/({rate}*TB)[pf0]"]
            for k, use in enumerate(item):
                lines += compile_program(assets[use.ref], use, context, [f"pf{k}"],
                                         f"pf{k + 1}" if k + 1 < len(item) else "pv", f"prf{n}_{k}", caps=caps,
                                         whole_reel=True, coefficients=coefficients)
            _ffmpeg_pass(current, ";".join(lines), "pv", fps, frames, out, run)
        current = out
    final = work / "reel-final.mp4"
    cmd = ffmpeg_argv("-i", str(current), "-an", "-frames:v", str(frames), "-r", rate, *encode, str(final))
    code, _, err = run(cmd, STEP_TIMEOUT, None)
    if code != 0 or not final.is_file():
        raise ValueError(f"re-encoding the Tier 2 filtered reel failed ({code}): {err.strip()[-300:]}")
    final.replace(video)
