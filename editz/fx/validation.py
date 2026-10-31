"""Measured G0–G9 validation. G10 remains pending until real visual QA responds."""
from fractions import Fraction
from itertools import permutations, product
from pathlib import Path
import json
import math
import random

import numpy as np

from editz import __version__
from editz.assetlib.canonical import canonical_json
from editz.assetlib.models import CostEstimate, resolve_params
from editz.blackcheck import check_video
from editz.fx.cost import _ffmpeg_version, check_cost
from editz.raster import run_bytes
from .render import (RENDER_VERSION, RenderError, decode_video, make_preview, prepare_asset,
                     render_asset, settings)


def parameter_samples(manifest, supplied=None):
    base = resolve_params(manifest.params, supplied or {})
    numeric = {name: [spec.min, base[name], spec.max] for name, spec in manifest.params.items()
               if spec.type in {"number", "int"}}
    samples = [base]
    names = sorted(numeric)
    if len(names) <= 2:
        samples.extend(base | dict(zip(names, values)) for values in product(*(numeric[name] for name in names)))
    else:
        samples.extend(base | {name: numeric[name][index] for name in names} for index in (0, 2))
        rng = random.Random(manifest.content_sha256)
        # Three fixed extrema/default rows plus six balanced rows. The first
        # three columns are all permutations of the strata, keeping nine unique
        # combinations whenever each parameter has three distinct values.
        rows = list(permutations(range(3)))
        rng.shuffle(rows)
        columns = list(zip(*rows))
        for _ in names[3:]:
            column = [0, 0, 1, 1, 2, 2]
            rng.shuffle(column)
            columns.append(column)
        for row in range(6):
            samples.append(base | {name: numeric[name][columns[column][row]]
                                   for column, name in enumerate(names)})
    unique = {}
    for sample in samples:
        unique.setdefault(canonical_json(sample), sample)
    return list(unique.values())[:9]


def _ssim(a, b):
    a, b = np.asarray(a, dtype=np.float64), np.asarray(b, dtype=np.float64)
    ma, mb = a.mean(), b.mean()
    va, vb = a.var(), b.var()
    covariance = np.mean((a - ma) * (b - mb))
    return float(((2 * ma * mb + 6.5025) * (2 * covariance + 58.5225))
                 / ((ma * ma + mb * mb + 6.5025) * (va + vb + 58.5225)))


def frame_stats(frames):
    means, clipped, similarity = [], [], []
    finite = True
    previous = None
    for frame in frames:
        image = np.asarray(frame, dtype=np.float32)
        finite = finite and bool(np.isfinite(image).all())
        means.append(float(np.mean(image @ np.array([.2126, .7152, .0722], dtype=np.float32))))
        # RGB→YUV420→RGB rounding can decode clipped white as 253 on FFmpeg 6.
        # Include two endpoint levels; the 98% output/50% input limits stay strict.
        clipped.append(float(np.mean(np.all(image <= 2, axis=-1) | np.all(image >= 253, axis=-1))))
        small = image[::max(1, image.shape[0]//96), ::max(1, image.shape[1]//64)]
        if previous is not None:
            similarity.append(_ssim(previous, small))
        previous = small
    return {"finite": finite, "luma": means, "clipped": clipped, "temporal_ssim": similarity}


def numeric_gate(output, references):
    if not output["finite"]:
        return {"passed": False, "reason": "nonfinite decoded samples"}
    offending = []
    for index, share in enumerate(output["clipped"]):
        baseline = max(ref["clipped"][min(index, len(ref["clipped"])-1)] for ref in references)
        if share >= .98 and baseline < .5:
            offending.append(index)
    return {"passed": not offending, "clipped_frames": offending,
            "maximum_clipped_share": max(output["clipped"], default=0)}


def flicker_gate(output, references, flash_window=None, *, intentional_frames=()):
    delta = np.abs(np.diff(output["luma"]))
    baseline = np.concatenate([np.abs(np.diff(ref["luma"])) for ref in references])
    limit = max(12., 4 * float(np.percentile(baseline, 95))) if baseline.size else 12.
    ssim_jump = np.abs(np.diff(output["temporal_ssim"]))
    reference_jump = np.concatenate([np.abs(np.diff(ref["temporal_ssim"])) for ref in references])
    ssim_limit = max(.35, 4 * float(np.percentile(reference_jump, 95))) if reference_jump.size else .35
    def outside(index, span=1):
        count = max(len(output["luma"])-1, 1)
        start, end = max(0, index-span) / count, index / count
        return flash_window is None or end < flash_window[0] or start > flash_window[1]
    intentional = set(intentional_frames)
    luma_spikes = [i+1 for i, value in enumerate(delta) if value > limit and outside(i+1)]
    ssim_spikes = [i+2 for i, value in enumerate(ssim_jump) if value > ssim_limit and outside(i+2, 2)]
    luma_bad = [index for index in luma_spikes if index not in intentional]
    ssim_bad = [index for index in ssim_spikes if index not in intentional and index-1 not in intentional]
    return {"passed": not luma_bad and not ssim_bad, "luma_limit": limit, "ssim_jump_limit": ssim_limit,
            "maximum_luma_delta": float(max(delta, default=0)), "luma_frames": luma_bad, "ssim_frames": ssim_bad,
            "intentional_frames": sorted(intentional), "waived_luma_frames": sorted(set(luma_spikes) & intentional),
            "waived_ssim_frames": [index for index in ssim_spikes if index not in ssim_bad]}


def _native_intent(manifest, context, trusted):
    """Known package timing only; authored equivalents retain ordinary limits."""
    if not trusted or manifest.engine != "builtin":
        return set()
    if manifest.name == "flash":
        from editz.effects import FLASH_S
        return set(range(1, min(context.frames, math.ceil(FLASH_S * context.fps) + 1)))
    if manifest.name == "vignette-pulse":
        frames = {1}
        for beat in range(1, math.ceil(context.duration / context.beat_period)):
            index = math.ceil(beat * context.beat_period * context.fps - 1e-8)
            frames.update((index, index + 1))
        return {index for index in frames if index < context.frames}
    return set()


def _psnr(a, b):
    mse = float(np.mean((np.asarray(a, dtype=np.float64) - np.asarray(b, dtype=np.float64)) ** 2))
    return 999. if mse == 0 else 10 * math.log10(255**2 / mse)


def frame_gate(probe, context):
    expected = {"width": context.width, "height": context.height, "pix_fmt": "yuv420p",
                "frames": context.frames, "fps": context.fps, "time_base": "1/90000"}
    actual = {"width": probe["width"], "height": probe["height"], "pix_fmt": probe["pix_fmt"],
              "frames": int(probe["nb_read_frames"]), "fps": float(Fraction(probe["avg_frame_rate"])),
              "time_base": str(Fraction(probe["time_base"]))}
    return {"passed": actual == expected, "expected": expected, "actual": actual}


def black_gate(output, references):
    baseline_edges = {(item["t"], item["side"]) for ref in references for item in ref["edges"]}
    edges = [item for item in output["edges"] if (item["t"], item["side"]) not in baseline_edges]
    baseline_spans = [span for ref in references for span in ref["black"]]
    spans = [span for span in output["black"]
             if not any(start <= span[0] and span[1] <= end for start, end in baseline_spans)]
    excess = output["edge_hits"] > sum(ref["edge_hits"] for ref in references)
    return {"passed": not edges and not spans and not excess, "new_black_spans": spans,
            "new_black_edges": edges, "edge_hits": output["edge_hits"]}


def _failure(exc):
    """A Tier 2 failure keeps its structured form (gate, error_class, message, traceback_tail) in the report."""
    result = getattr(exc, "result", None)
    return {"failure": result()} if callable(result) and getattr(exc, "error_class", None) else {}


FULL_SIZE = (1080, 1920)
FULL_SIZE_FRAMES = 12


def _tier2_full_size_cost(manifest, payload, workdir, cfg, samples, g9):
    """G9 for Tier 2 at the size the caps are written for (#115). A preview-size measurement scaled by the pixel
    ratio underestimates processors whose kernels grow with the frame (a blur radius in px@1080), so the costliest
    sample is also run on a short 1080x1920 span and every G9 sample is held to the larger of the two."""
    worst = max(range(len(samples)), key=lambda i: g9[i].get("measured_ms_per_frame_1080") or 0)
    full = cfg.model_copy(update={"width": FULL_SIZE[0], "height": FULL_SIZE[1],
                                  "duration": FULL_SIZE_FRAMES / cfg.fps, "transition_frames": FULL_SIZE_FRAMES,
                                  "max_decode_bytes": max(cfg.max_decode_bytes,
                                                          FULL_SIZE_FRAMES * FULL_SIZE[0] * FULL_SIZE[1] * 3)})
    try:
        rendered = render_asset(manifest, payload, workdir, config=full, params=samples[worst])
        measured_full = float(rendered.stats["tier2"]["ms_per_frame"])
    except Exception as exc:
        for value in g9:
            value.update(passed=False, reason=f"full-size cost probe failed: {str(exc)[:500]}", **_failure(exc))
        return
    kind = "effect" if manifest.kind == "graphic" else manifest.kind
    for value in g9:
        scaled = value.get("measured_ms_per_frame_1080") or 0.
        estimate = CostEstimate.model_validate({**{k: value[k] for k in ("cost_class", "est_ms_per_frame_1080",
                                                                         "temporal_frames") if k in value},
                                                "measured_ms_per_frame_1080": max(scaled, measured_full)})
        value.update(estimate.model_dump(), preview_scaled_ms_per_frame_1080=scaled,
                     full_size_ms_per_frame_1080=measured_full, full_size_params=samples[worst])
        value.pop("reason", None)
        try:
            check_cost(estimate, kind, cfg.cost)
            value["passed"] = True
        except ValueError as exc:
            value.update(passed=False, reason=f"{exc} (measured at 1080x1920)" if measured_full > scaled else str(exc))


def validate_asset(manifest, payload, workdir: Path, *, config=None, params=None, qa=None):
    if manifest.kind == "sound":  # rendered in-process and gated numerically (editz.fx.sound)
        from editz.fx.sound import validate_sound
        return validate_sound(manifest, payload, workdir, config=config, params=params)
    cfg = settings(config)
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    gates = {f"G{i}": {"passed": False, "status": "not-run", "reason": "prerequisite failed"} for i in range(11)}
    gates["G10"] = {"passed": False, "status": "pending", "reason": "visual QA has not run"}
    report = {"content_sha256": manifest.content_sha256, "passed": False, "gates": gates, "flags": [],
              "editz_version": __version__, "ffmpeg_version": None, "render_version": RENDER_VERSION}
    preview = None
    try:
        report["ffmpeg_version"] = _ffmpeg_version()
        samples = parameter_samples(manifest, params)
        prepared = [prepare_asset(manifest, payload, cfg, values) for values in samples]
        trusted = all(item[-1] for item in prepared)
        gates["G0"] = {"passed": True, "samples": samples}
        if manifest.engine == "python":
            report["tier2"] = {"reason": prepared[0][3]["reason"]}  # G10 sees why Tier 1 was not enough
    except Exception as exc:
        gates["G0"] = {"passed": False, "reason": str(exc)[:2000]}
        if manifest.engine == "python":
            gates["G0"]["failure"] = {"gate": "G0", "error_class": "ast", "message": str(exc)[:600],
                                      "traceback_tail": []}
        (workdir / "validation.json").write_text(json.dumps(report, indent=2))
        return report
    gates["G8"] = {"passed": True, "skipped": "not-applicable", "reason": "visual assets have no audio or timeline macro"}
    if trusted:
        gates["G10"] = {"passed": True, "status": "package-baseline",
                        "reason": "exact package-owned native primitive; no model review claimed"}
    results = {f"G{i}": [] for i in (1, 2, 3, 4, 5, 6, 7, 9)}
    bounded_run = lambda cmd, timeout, stdin: run_bytes(cmd, min(timeout, cfg.timeout_s), stdin)
    for index, values in enumerate(samples):
        sample_dir = workdir / f"sample-{index}"
        try:
            rendered = render_asset(manifest, payload, sample_dir, config=cfg, params=values)
            output, probe, digest = decode_video(rendered.video, cfg)
            if preview is None:
                preview = make_preview(rendered, cfg)
            results["G1"].append({"passed": True, "elapsed_s": rendered.stats["elapsed_s"], "bytes": rendered.stats["bytes"]})
        except Exception as exc:
            results["G1"].append({"passed": False, "reason": str(exc)[:2000], **_failure(exc)})
            for key in results:
                if key != "G1":
                    results[key].append({"passed": False, "status": "not-run", "reason": "render/decode failed"})
            continue
        try:
            refs = [rendered.reference.a] + ([rendered.reference.b] if manifest.kind == "transition" else [])
            reference_frames = [decode_video(path, cfg)[0] for path in refs]
            source_stats = [frame_stats(frames) for frames in reference_frames]
            output_stats = frame_stats(output)
            results["G2"].append(frame_gate(probe, rendered.context))
            source_black = [check_video(path, cfg.fps, (cfg.width, cfg.height), run=bounded_run) for path in refs]
            output_black = check_video(rendered.video, cfg.fps, (cfg.width, cfg.height), run=bounded_run)
            results["G3"].append(black_gate(output_black, source_black))
            results["G4"].append(numeric_gate(output_stats, source_stats))
            flicker_sources = source_stats
            if manifest.kind == "transition":
                half = rendered.context.frames // 2
                timeline = (reference_frames[int(i >= half)][i] for i in range(rendered.context.frames))
                flicker_sources = [frame_stats(timeline)]
            intentional = _native_intent(manifest, rendered.context, trusted)
            flicker = flicker_gate(output_stats, flicker_sources,
                                   manifest.constraints.flash_window if manifest.kind == "transition" else None,
                                   intentional_frames=intentional)
            if intentional:
                flicker.update(exception=f"package-native-{manifest.name}",
                               reason="verified package timing; measured spikes retained, off-intent spikes still fail")
            results["G5"].append(flicker)
            if manifest.kind == "transition":
                if "flash" in manifest.tags:
                    endpoint = {"passed": True, "skipped": "declared-flash", "reason": "explicit flash tag waives endpoints"}
                else:
                    scores = [_psnr(output[0], reference_frames[0][0]), _psnr(output[-1], reference_frames[1][-1])]
                    endpoint = {"passed": min(scores) >= 30, "psnr_db": scores, "minimum_db": 30}
            elif manifest.kind == "effect" and manifest.constraints.identity_at:
                identity = render_asset(manifest, payload, sample_dir / "identity", config=cfg,
                                        params=values | manifest.constraints.identity_at)
                identity_frames = decode_video(identity.video, cfg)[0]
                scores = [_psnr(a, b) for a, b in zip(identity_frames, reference_frames[0])]
                endpoint = {"passed": len(identity_frames) == len(reference_frames[0]) and min(scores) >= 30,
                            "minimum_psnr_db": min(scores), "minimum_db": 30}
            else:
                endpoint = {"passed": True, "skipped": "not-applicable", "reason": "no transition or declared identity parameters"}
            results["G6"].append(endpoint)
            repeat = render_asset(manifest, payload, sample_dir / "repeat", config=cfg, params=values)
            repeat_digest = decode_video(repeat.video, cfg)[2]
            g7 = {"passed": digest == repeat_digest, "first_sha256": digest, "second_sha256": repeat_digest}
            if not g7["passed"] and manifest.engine == "python":
                g7["failure"] = {"gate": "G7", "error_class": "nondeterministic", "traceback_tail": [],
                                 "message": "two sandbox runs on the same input differ; seed randomness with ctx.rng"}
            results["G7"].append(g7)
            baseline = render_asset(manifest, payload, sample_dir / "baseline", config=cfg, params=values, baseline=True)
            extra_s = max(0., rendered.stats["processing_s"] - baseline.stats["processing_s"])
            measured = extra_s * 1000 / rendered.context.frames * (1080 * 1920 / (cfg.width * cfg.height))
            estimate = CostEstimate.model_validate(rendered.stats["estimate"]).model_copy(update={
                "est_ms_per_frame_1080": max(manifest.cost.est_ms_per_frame_1080, rendered.stats["estimate"]["est_ms_per_frame_1080"]),
                "measured_ms_per_frame_1080": measured})
            try:
                check_cost(estimate, "effect" if manifest.kind == "graphic" else manifest.kind, cfg.cost)
                cost_result = {"passed": True, **estimate.model_dump()}
            except ValueError as exc:
                cost_result = {"passed": False, "reason": str(exc), **estimate.model_dump()}
            if rendered.stats.get("native_base") == "whip":
                cost_result.update(
                    native_base="whip",
                    native_camera_processing_s=rendered.stats["native_camera_processing_s"],
                    native_baseline_processing_s=baseline.stats["native_camera_processing_s"],
                    graph_processing_s=rendered.stats["processing_s"],
                    baseline_graph_processing_s=baseline.stats["processing_s"],
                    total_processing_s=rendered.stats["total_processing_s"],
                    native_ms_per_frame_1080=max(rendered.stats["native_camera_processing_s"],
                                                 baseline.stats["native_camera_processing_s"]) *
                    1000 / rendered.context.frames * (1080 * 1920 / (cfg.width * cfg.height)),
                )
            if trusted and manifest.engine == "builtin" and manifest.name in {"push-in", "whip"}:
                cost_result.update(budget_passed=cost_result["passed"],
                                   budget_reason=cost_result.get("reason", "within configured filter budget"),
                                   passed=True, status="native-camera-baseline",
                                   reason="existing native reframe operation; measured filter-budget result retained")
            results["G9"].append(cost_result)
        except Exception as exc:
            for key in results:
                if key != "G1" and len(results[key]) <= index:
                    results[key].append({"passed": False, "reason": str(exc)[:2000], **_failure(exc)})
    if manifest.engine == "python" and len(results["G9"]) == len(samples) and all(
            "measured_ms_per_frame_1080" in value for value in results["G9"]):
        _tier2_full_size_cost(manifest, payload, workdir / "full-size", cfg, samples, results["G9"])
    for key, values in results.items():
        gates[key] = {"passed": len(values) == len(samples) and all(value["passed"] for value in values), "samples": values}
    if preview is not None:
        report["preview"] = {"video": str(preview.video), "still": str(preview.still), "sheet": str(preview.sheet)}
    if qa is not None and preview is not None and all(gates[f"G{i}"]["passed"] for i in range(10)):
        from editz.agents.interactive import AwaitingAgent, AwaitingCheckpoint
        from editz.agents.usage import BudgetExceeded
        (workdir / "validation.json").write_text(json.dumps(report, indent=2, allow_nan=False))
        try:
            result = qa(manifest, preview, report)
            if not isinstance(result, dict) or type(result.get("passed")) is not bool:
                raise ValueError("QA callback must return a boolean passed field")
            if len(canonical_json(result)) > 64 * 1024:
                raise ValueError("QA callback result exceeds its size cap")
            if "skipped" in result:
                if result["skipped"] != "budget" or result.get("budget_exhausted") is not True:
                    raise ValueError("only an explicit exhausted QA budget can skip visual review")
                report["flags"].append("qa-skipped")
            gates["G10"] = result
        except (AwaitingAgent, AwaitingCheckpoint, BudgetExceeded):
            raise
        except Exception as exc:
            gates["G10"] = {"passed": False, "reason": str(exc)[:2000]}
    report["passed"] = all(gate["passed"] for gate in gates.values())
    (workdir / "validation.json").write_text(json.dumps(report, indent=2, allow_nan=False))
    return report
