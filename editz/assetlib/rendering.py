"""Compile verified library assets into renderer-owned timeline slots."""
from __future__ import annotations

import copy
from dataclasses import replace
import json
import re

from editz import effects
from editz.assetlib.builtins import builtin_asset, native_effect
from editz.assetlib.models import CostEstimate, resolve_params
from editz.fx.cost import check_cost, estimate_graph, estimate_xfade, plan_cost
from editz.fx.expr import number, parse_expr
from editz.fx.graph import RenderContext, compile_graph, validate_graph
from editz.fx.whitelist import WHITELIST


def _json(payload, path):
    if path not in payload:
        raise ValueError(f"asset is missing {path}")
    def pairs(items):
        out = {}
        for key, value in items:
            if key in out:
                raise ValueError(f"duplicate payload key {key}")
            out[key] = value
        return out
    return json.loads(payload[path], object_pairs_hook=pairs,
                      parse_constant=lambda value: (_ for _ in ()).throw(ValueError(f"invalid {value}")))


def _curve(name, use, values, context, expr_context):
    if expr_context in ("geometry", "lut") or expr_context is None:
        raise ValueError(f"{name} cannot animate this static filter option")
    progress = {
        "filter": f"clip(n/{max(1, context.frames - 1)},0,1)",
        "geq": "clip_p", "blend": "clip_p", "xfade": "p",
    }[expr_context]
    points = [(k.p, k.params[name]) for k in use.keyframes if name in k.params]
    if points[0][0] > 0:
        points.insert(0, (0., values[name]))
    if points[-1][0] < 1:
        points.append((1., points[-1][1]))
    # Piecewise linear splines as slope changes keep generated trees shallow.
    out = number(points[0][1])
    last_slope = 0.
    for (p0, v0), (p1, v1) in zip(points, points[1:]):
        slope = (v1 - v0) / (p1 - p0)
        delta = slope - last_slope
        if delta:
            out += f"+({number(delta)}*max(0,{progress}-{number(p0)}))"
        last_slope = slope
    return f"({out})"


def animated_graph(graph, use, specs, values, context):
    """Substitute numeric keyframes, then send the result through the same parser."""
    changed = {name for frame in use.keyframes for name in frame.params}
    if not changed:
        return graph
    for name in changed:
        spec = specs[name]
        if not spec.animatable or spec.type not in ("int", "number"):
            raise ValueError(f"{name} is not an animatable numeric parameter")
    for keyframe in use.keyframes:
        resolve_params(specs, keyframe.params)
    graph = copy.deepcopy(graph)
    for node in graph["nodes"]:
        for key, value in list(node["params"].items()):
            option = WHITELIST[node["filter"]].options[key]
            if isinstance(value, dict) and "param" in value and value["param"] in changed:
                expr = _curve(value["param"], use, values, context, option.expr)
                if value.get("scale"):
                    scale = value["scale"]
                    factor = context.beat_period if scale == "beat" else getattr(context, scale)
                    expr = f"({expr}*{number(factor)})"
                node["params"][key] = {"expr": expr}
            elif isinstance(value, dict) and "expr" in value:
                ast = parse_expr(value["expr"], option.expr, specs, context.kind)
                replacements = {name: _curve(name, use, values, context, option.expr)
                                for name in changed & ast.variables}
                node["params"][key] = {"expr": ast.root.emit(replacements)}
    return graph


def program(asset, use, context, *, coefficients=None):
    """Return one validated graph and its recomputed estimate."""
    manifest = asset.manifest
    if manifest.kind != context.kind:
        raise ValueError(f"{use.ref}: expected {context.kind}, got {manifest.kind}")
    bounds = manifest.constraints
    if ((bounds.min_frames is not None and context.frames < bounds.min_frames) or
            (bounds.max_frames is not None and context.frames > bounds.max_frames)):
        raise ValueError(f"{use.ref}: span violates asset frame constraints")
    values = resolve_params(manifest.params, use.params)
    if manifest.engine == "python":
        raise ValueError(f"{use.ref}: a Tier 2 asset is rendered by the sandbox, never inside the filter graph")
    payload = asset.payload()
    if manifest.engine == "graph":
        graph = validate_graph(_json(payload, "graph.json"), context.kind, manifest.params).model_dump(by_alias=True)
        graph = animated_graph(graph, use, manifest.params, values, context)
        estimate = estimate_graph(graph, values, context, coefficients=coefficients)
    elif manifest.engine == "xfade-expr" and context.kind == "transition":
        definition = _json(payload, "expr.json")
        if not isinstance(definition, dict) or set(definition) - {"engine", "expr"} or definition.get("engine", "xfade-expr") != "xfade-expr":
            raise ValueError("invalid xfade expression payload")
        expr = definition.get("expr")
        ast = parse_expr(expr, "xfade", manifest.params, "transition")
        expr = ast.root.emit({name: _curve(name, use, values, context, "xfade")
                              for name in ast.variables if any(name in k.params for k in use.keyframes)})
        graph = {"engine": "graph", "inputs": 2, "frames": "same", "nodes": [{
            "id": "cross", "filter": "xfade", "params": {"transition": "custom", "expr": {"expr": expr}},
            "in": ["in0", "in1"]}], "out": "cross"}
        estimate = estimate_xfade(expr, values, context, coefficients=coefficients)
    else:
        raise ValueError(f"{use.ref}: unsupported {context.kind} engine {manifest.engine}")
    # Measured publication cost remains an additional lower bound on the estimate.
    estimate = estimate.model_copy(update={"measured_ms_per_frame_1080": manifest.cost.measured_ms_per_frame_1080})
    return graph, values, estimate


def compile_program(asset, use, context, inputs, output, namespace, *, caps=None, whole_reel=False, coefficients=None):
    graph, values, estimate = program(asset, use, context, coefficients=coefficients)
    check_cost(estimate, context.kind, caps, whole_reel=whole_reel)
    return compile_graph(graph, values, context, inputs, output, namespace)


def _native_lines(fx, i, source, output, namespace, start, beats, bpm, width, salt):
    lines = effects.chain(fx, i, start, beats, bpm, width, salt)
    if not lines:
        return [f"[{source}]null[{output}]"]
    labels = {f"r{i}": source, f"c{i}": output}
    def renamed(match):
        key = match[1]
        return f"[{labels.get(key, namespace + '_' + key)}]"
    return [re.sub(r"\[([A-Za-z][A-Za-z0-9_]*)\]", renamed, line) for line in lines]


def effect_stack(fx, assets, i, context, start, beats, bpm, salt, *, caps=None, coefficients=None):
    """Existing effects first, then the ordered stack, ending at the usual clip label."""
    if fx is None or not fx.stack:
        return effects.chain(fx, i, start, beats, bpm, context.width, salt)
    lines = _native_lines(fx, i, f"r{i}", f"as{i}_0", f"al{i}", start, beats, bpm, context.width, salt)
    for j, use in enumerate(fx.stack):
        source, output = f"as{i}_{j}", f"as{i}_{j + 1}" if j + 1 < len(fx.stack) else f"c{i}"
        asset = assets[use.ref]
        if asset.manifest.engine == "builtin":
            check_cost(asset.manifest.cost, "effect", caps)
            native = native_effect(use)
            if native.push_in:
                raise ValueError("native push-in must be expanded before reframe")
            lines += _native_lines(native, i, source, output, f"an{i}_{j}", start, beats, bpm, context.width, salt)
        else:
            lines += compile_program(asset, use, context, [source], output, f"ac{i}_{j}", caps=caps,
                                     coefficients=coefficients)
    return lines


def transition_program(resolved, asset, use, context, *, caps=None, coefficients=None):
    context = context.model_copy(update={"frames": resolved.frames, "duration": resolved.frames / context.fps})
    i = resolved.clip
    graph, values, estimate = program(asset, use, context, coefficients=coefficients)
    if graph.get("base") != resolved.base:
        raise ValueError(f"{use.ref}: resolved base disagrees with its verified graph")
    check_cost(estimate, context.kind, caps)
    lines = compile_graph(graph, values, context, [f"xa{i}", f"xb{i}"], f"xf{i}", f"at{i}")
    return replace(resolved, asset=use.ref, graph=tuple(lines))


def assets_by_ref(expansion):
    return {f"{a.manifest.name}@{a.manifest.version}#{a.manifest.content_sha256}": a
            for a in expansion.assets.values()}


def check_plan_cost(expansion, timings, transitions, contexts, caps, *, coefficients=None):
    """Count each authored use, including primitives lowered during expansion."""
    uses, camera_exceptions = [], []
    camera_seconds = 0.
    timed = {t.clip_id: (t, context) for t, context in zip(timings, contexts)}
    spans = {expansion.plan.clips[r.clip].id: r.frames for r in transitions}
    total = sum(t.out_frames for t in timings)
    for location, asset in expansion.assets.items():
        kind = asset.manifest.kind
        if kind not in ("transition", "effect", "filter"):
            continue
        if location.startswith("clip:"):
            cid = location.split(":")[1]
            timing, context = timed[cid]
            frames = spans.get(cid, 0) if kind == "transition" else timing.out_frames
        else:
            frames = total
            context = contexts[0]
        if frames == 0:  # A native cut occupies no extra frames.
            continue
        context = context.model_copy(update={"kind": kind, "frames": frames, "duration": frames / context.fps})
        graph = None
        if asset.manifest.engine == "builtin":
            estimate = asset.manifest.cost
        elif asset.manifest.engine == "python":
            from editz.tier2.reel import tier2_cost
            estimate = tier2_cost(asset)
        else:
            graph, _, estimate = program(asset, expansion.uses[location], context, coefficients=coefficients)
        manifest = asset.manifest
        if (manifest.engine == "builtin" and manifest.name in ("push-in", "whip") and
                manifest.content_sha256 == builtin_asset(manifest.name)[0].content_sha256):
            # These package-owned camera moves retain the existing v360 renderer.
            # Its measured remapping overhead is not new filter work. The owner
            # approved this compatibility exception; authored copies stay capped.
            seconds = max(estimate.est_ms_per_frame_1080, estimate.measured_ms_per_frame_1080 or 0.) * \
                frames * context.width * context.height / (1000 * 1080 * 1920)
            camera_seconds += seconds
            camera_exceptions.append({"location": location, "ref": asset.ref, "extra_s": seconds,
                                      **estimate.model_dump(mode="json"),
                                      "reason": "existing native camera renderer"})
            continue
        if graph is not None and graph.get("base") == "whip":
            native, _ = builtin_asset("whip")
            samples = getattr(asset, "validation", {}).get("gates", {}).get("G9", {}).get("samples", [])
            measurements = [sample["native_ms_per_frame_1080"] for sample in samples
                            if sample.get("passed") is True and sample.get("native_base") == "whip"
                            and sample.get("native_ms_per_frame_1080") is not None]
            native_cost = CostEstimate.model_validate(native.cost.model_dump() | {
                "measured_ms_per_frame_1080": max(measurements) if measurements else None})
            seconds = max(native_cost.est_ms_per_frame_1080, native_cost.measured_ms_per_frame_1080 or 0.) * \
                frames * context.width * context.height / (1000 * 1080 * 1920)
            camera_seconds += seconds
            camera_exceptions.append({"location": location, "ref": f"whip@1#{native.content_sha256}",
                                      "base": "whip", "asset": asset.ref, "extra_s": seconds,
                                      **native_cost.model_dump(mode="json"),
                                      "measurement": "validated" if measurements else "estimated",
                                      "reason": "existing native camera renderer; authored graph remains capped"})
        check_cost(estimate, kind, caps, whole_reel=kind == "filter")
        uses.append((estimate, frames))
    first = contexts[0]
    return {"filter_extra_s": plan_cost(uses, reel_duration=total / first.fps, width=first.width,
                                       height=first.height, caps=caps),
            "native_camera_extra_s": camera_seconds, "camera_exceptions": camera_exceptions}
