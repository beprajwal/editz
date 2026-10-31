"""Bounded reference renders, decoded measurements, and visual preview artifacts."""
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
import hashlib
import json
import math
import re
import time
from typing import Callable

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from editz.assetlib.canonical import canonical_json, verify_content
from editz.assetlib.models import CostEstimate, Manifest, resolve_params
from editz.fx import RenderContext, compile_graph, compile_xfade, validate_graph
from editz.fx.cost import CostCaps, _coefficients, coefficients_for, estimate_graph, estimate_xfade
from editz.raster import chain, ffmpeg_argv, filter_path, run_bytes
from .reference import ReferencePair, RenderError, checked, file_hash, reference_pair

RENDER_VERSION = "render-v1/graph-v1/expr-v2"


class ValidationConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True, allow_inf_nan=False)
    width: int = Field(default=540, ge=2, le=1080)
    height: int = Field(default=960, ge=2, le=1920)
    fps: float = Field(default=30.0, ge=1, le=60)
    duration: float = Field(default=4.0, gt=0, le=4)
    transition_frames: int = Field(default=30, ge=2, le=30)
    seed: int = Field(default=0, ge=0, le=2147483647)
    timeout_s: float = Field(default=30, gt=0, le=120)
    max_video_bytes: int = Field(default=64 * 1024 * 1024, ge=1024, le=256 * 1024 * 1024)
    max_decode_bytes: int = Field(default=256 * 1024 * 1024, ge=1024, le=1024 * 1024 * 1024)
    cost: CostCaps = Field(default_factory=CostCaps)
    coefficients: dict[str, float] = Field(default_factory=dict)
    dependency_resolver: Callable | None = None
    font_display: Path | None = None
    font_body: Path | None = None
    fonts_dir: Path | None = None
    fx: object | None = None  # [fx] (FxConfig) when Tier 2 is enabled; None: python assets cannot render
    tier2_cli: str | None = None  # the sandbox runtime; None: resolved by tier2_status when first needed
    tier2_run: Callable | None = None  # the sandbox command runner (tests inject a stand-in)

    @model_validator(mode="after")
    def _dimensions(self):
        _coefficients(self.coefficients)
        if self.width % 2 or self.height % 2:
            raise ValueError("preview dimensions must be even")
        if max(round(self.duration * self.fps), self.transition_frames) * self.width * self.height * 3 > self.max_decode_bytes:
            raise ValueError("preview decoded pixels exceed the configured cap")
        return self


def settings(config=None):
    if config is None:
        return ValidationConfig()
    if isinstance(config, ValidationConfig):
        return config
    if hasattr(config, "library"):
        from editz.config import fonts_root, library_root
        authoring = config.library.authoring
        width, height = map(int, authoring.preview_size.split("x"))
        fx = getattr(config, "fx", None)
        return ValidationConfig(width=width, height=height, duration=authoring.max_preview_seconds,
                                timeout_s=authoring.max_render_s_per_preview,
                                cost=CostCaps.model_validate(config.library.cost.model_dump()),
                                coefficients=coefficients_for(library_root(config)),
                                fonts_dir=fonts_root(config), fx=fx if fx is not None and fx.enabled else None)
    return ValidationConfig.model_validate(config)


def context_for(manifest, cfg):
    maximum_frames = min(240, math.floor(4 * cfg.fps + 1e-8))
    frames = (cfg.transition_frames if manifest.kind == "transition" else
              min(maximum_frames, max(2, round(cfg.duration * cfg.fps))))
    if manifest.constraints.min_frames is not None:
        frames = max(frames, manifest.constraints.min_frames)
    if manifest.constraints.max_frames is not None:
        frames = min(frames, manifest.constraints.max_frames)
    if not 2 <= frames <= maximum_frames or frames * cfg.width * cfg.height * 3 > cfg.max_decode_bytes:
        raise RenderError("asset frame constraints exceed preview limits")
    return RenderContext(width=cfg.width, height=cfg.height, fps=cfg.fps, frames=frames,
                         kind="effect" if manifest.kind == "graphic" else manifest.kind,
                         seed=cfg.seed, pixel_format="yuv420p")


def _json(payload, name):
    data = payload[name]
    if len(data) > 128 * 1024:
        raise RenderError(f"{name} exceeds the JSON payload cap")
    def pairs(values):
        result = {}
        for key, value in values:
            if key in result:
                raise RenderError(f"duplicate JSON key: {key}")
            result[key] = value
        return result
    def constant(value):
        raise RenderError(f"nonfinite JSON value: {value}")
    return json.loads(data, object_pairs_hook=pairs, parse_constant=constant)


def _graphic_fonts(template, cfg):
    from editz.graphics import GraphicFonts, reel_fonts
    needs_fonts = "<text" in template.svg or "font_" in template.svg or any(
        spec.font is not None for spec in template.spec.params.values())
    if cfg.font_display is not None and cfg.font_body is not None:
        for path in (cfg.font_display, cfg.font_body):
            if not path.is_file() or path.stat().st_size > 20 * 1024 * 1024:
                raise RenderError("preview font file is missing or exceeds its cap")
        return GraphicFonts(cfg.font_display, cfg.font_body)
    if cfg.fonts_dir is not None:
        return reel_fonts(cfg.fonts_dir, None, None)
    if needs_fonts:
        raise RenderError("text graphics require an explicit preview font pair or fonts catalog")
    return None


def _graphic_svg(template, values, fonts, size=None):
    from editz.graphics import Telemetry, canvas, filled_svg, resolve_params as graphic_params
    class ShapeFonts:
        def family(self, role):
            return "editz-preview"
    env = graphic_params(template, values, Telemetry.sample(), fonts or ShapeFonts())
    size = size or canvas(template, env)
    return filled_svg(template, env, size), size


def _bake_graph_cube(parsed, values, cfg, run):
    from editz.lut import cube_text, identity_grid
    context = RenderContext(width=1089, height=33, fps=1., frames=1, kind="look")
    program = compile_graph(parsed, values, context, ["hald"], "baked", "haldpreview")
    graph = ";".join(["[0:v]format=gbrp16le[hald]", *program])
    raw = np.round(identity_grid(33) * 65535).astype("<u2").tobytes()
    baked, _ = checked(ffmpeg_argv("-filter_complex_threads", "1", "-f", "rawvideo", "-pix_fmt", "rgb48le",
                "-s", "1089x33", "-i", "-", "-filter_complex", graph, "-map", "[baked]", "-frames:v", "1",
                "-threads", "1", "-pix_fmt", "rgb48le", "-f", "rawvideo", "-"),
                timeout=cfg.timeout_s, stdin=raw, run=run)
    if len(baked) != len(raw):
        raise RenderError("HALD bake changed the grid dimensions")
    table = np.frombuffer(baked, dtype="<u2").reshape(33, 33, 33, 3) / 65535.
    return cube_text(table, "editz-generated").encode()


def bake_graph_look(manifest, payload, *, config=None, params=None, run=run_bytes):
    """Derive a static cube before authoring freezes and hashes the final payload."""
    from editz.assetlib.canonical import validate_payload
    cfg = settings(config)
    manifest = Manifest.model_validate_json(manifest.model_dump_json())
    validate_payload(payload)
    if manifest.kind != "look" or manifest.engine != "graph":
        raise RenderError("HALD baking requires a graph look")
    if manifest.params or params:
        raise RenderError("baked graph looks do not support tunable parameters")
    if set(payload) not in ({"graph.json"}, {"graph.json", "look.cube"}):
        raise RenderError("graph looks require graph.json and optional generated look.cube")
    parsed = validate_graph(_json(payload, "graph.json"), "look", {})
    return _bake_graph_cube(parsed, {}, cfg, run)


def prepare_asset(manifest, payload, cfg, params=None):
    manifest = Manifest.model_validate_json(manifest.model_dump_json())
    verify_content(manifest, payload)
    values = resolve_params(manifest.params, params or {})
    from editz.assetlib.builtins import BUILTIN_NAMES, builtin_asset
    trusted = False
    if manifest.name in BUILTIN_NAMES:
        packaged, packaged_payload = builtin_asset(manifest.name)
        trusted = (manifest.engine == "builtin" and manifest.provenance.origin == "builtin"
                   and manifest.content_sha256 == packaged.content_sha256 and payload == packaged_payload)
        if not trusted:
            raise RenderError("built-in asset names are reserved")
    if manifest.requires:
        if cfg.dependency_resolver is None:
            raise RenderError("dependency resolution is required for assets with requires")
        for ref in manifest.requires:
            dependency = cfg.dependency_resolver(ref)
            if getattr(dependency, "status", None) not in {"unreviewed", "kept", "favourite"}:
                raise RenderError("dependency is not an offered asset")
    if manifest.kind not in {"effect", "filter", "transition", "look", "graphic"}:
        raise RenderError(f"unsupported preview kind {manifest.kind}")
    context = context_for(manifest, cfg)
    if manifest.engine == "graph":
        allowed = ({"graph.json"}, {"graph.json", "look.cube"}) if manifest.kind == "look" else ({"graph.json"},)
        if set(payload) not in allowed:
            raise RenderError("graph assets require graph.json; only baked looks can include look.cube")
        if manifest.kind == "look" and manifest.params:
            raise RenderError("baked graph looks do not support tunable parameters")
        parsed = validate_graph(_json(payload, "graph.json"), manifest.kind, manifest.params)
        if parsed.base == "whip" and (context.frames % 2 or context.frames > 30):
            raise RenderError("native whip base requires an even 2..30 frame transition")
        if "look.cube" in payload and payload["look.cube"] != _bake_graph_cube(parsed, values, cfg, run_bytes):
            raise RenderError("supplied cube does not match the locally generated graph look")
        from editz.fx.expr import parse_expr
        from editz.fx.whitelist import WHITELIST
        for node in parsed.nodes:
            for option_name, value in node.params.items():
                option = WHITELIST[node.filter].options[option_name]
                used = ({value["param"]} if isinstance(value, dict) and "param" in value else
                        parse_expr(value["expr"], option.expr, manifest.params, manifest.kind).variables
                        if isinstance(value, dict) and "expr" in value else set())
                for name in used & manifest.params.keys():
                    spec = manifest.params[name]
                    if spec.animatable and (spec.type not in {"int", "number"}
                                            or option.expr not in {"filter", "geq", "blend", "xfade"}):
                        raise RenderError(f"{name} cannot animate the static option {node.filter}.{option_name}")
        estimate = estimate_graph(parsed, values, context, coefficients=cfg.coefficients)
    elif manifest.engine == "xfade-expr":
        if set(payload) != {"expr.json"}:
            raise RenderError("xfade assets require exactly expr.json")
        parsed = _json(payload, "expr.json")
        if set(parsed) not in ({"expr"}, {"engine", "expr"}) or parsed.get("engine", "xfade-expr") != "xfade-expr":
            raise RenderError("xfade payload must contain only engine and expr")
        compile_xfade(parsed["expr"], values, context)
        estimate = estimate_xfade(parsed["expr"], values, context, coefficients=cfg.coefficients)
    elif manifest.engine == "builtin":
        if not trusted:
            raise RenderError("only package-owned builtin assets can use the native renderer")
        parsed = _json(payload, "builtin.json")
        estimate = manifest.cost
    elif manifest.engine == "look":
        from editz.looks import Look
        from editz.lut import parse_cube
        allowed = ({"look.json"}, {"look.json", "look.cube"}, {"look.json", "look.cube", "legacy-entry.json"})
        if set(payload) not in allowed or manifest.params:
            raise RenderError("look assets require Look JSON and optional generated cube; tunables are unsupported")
        _json(payload, "look.json")
        parsed = Look.model_validate_json(payload["look.json"], strict=True)
        canonical_json(parsed.model_dump(mode="json"))
        if "look.cube" in payload:
            table = parse_cube(payload["look.cube"].decode())
        if "legacy-entry.json" in payload:
            from editz.library import Entry
            from editz.lut import sha256_text
            _json(payload, "legacy-entry.json")
            entry = Entry.model_validate_json(payload["legacy-entry.json"], strict=True)
            text = payload["look.cube"].decode().replace("\r\n", "\n").replace("\r", "\n")
            if manifest.provenance.origin != "migrated" or entry.look != parsed:
                raise RenderError("legacy look metadata does not match the migrated Look")
            if entry.cube != f"{parsed.name}.cube" or entry.cube_sha256 != sha256_text(text):
                raise RenderError("legacy cube filename or sha256 does not match its recorded entry")
            if entry.lut_size != table.shape[0]:
                raise RenderError("legacy cube dimensions do not match its recorded LUT size")
        estimate = CostEstimate(cost_class=1, est_ms_per_frame_1080=max(1., manifest.cost.est_ms_per_frame_1080))
    elif manifest.engine == "python":
        parsed = tier2_payload(manifest, payload)
        estimate = CostEstimate(cost_class=4, est_ms_per_frame_1080=max(1., manifest.cost.est_ms_per_frame_1080))
    elif manifest.engine == "svg":
        from editz.graphics import _load
        if set(payload) != {"template.json", "template.svg"}:
            raise RenderError("SVG assets require exactly template.json and template.svg")
        definition = _json(payload, "template.json")
        template = _load(definition["name"], payload["template.svg"].decode(),
                         payload["template.json"].decode(), "user")
        fonts = _graphic_fonts(template, cfg)
        _graphic_svg(template, values, fonts)
        parsed = (template, fonts)
        estimate = CostEstimate(cost_class=1, est_ms_per_frame_1080=max(1., manifest.cost.est_ms_per_frame_1080))
    else:
        raise RenderError(f"unsupported preview engine {manifest.engine}")
    return manifest, values, context, parsed, estimate, trusted


TIER2_REASON_MAX = 300


def tier2_payload(manifest, payload):
    """G0 for a Tier 2 asset: exactly processor.py + tier2.json, a stated reason, and the static AST check."""
    from editz.tier2.astcheck import Tier2StaticError, check_processor
    if manifest.kind not in {"effect", "filter", "transition"}:
        raise RenderError("Tier 2 processors are effects, filters or transitions")
    if set(payload) != {"processor.py", "tier2.json"}:
        raise RenderError("Tier 2 assets require exactly processor.py and tier2.json")
    meta = _json(payload, "tier2.json")
    reason = meta.get("reason") if isinstance(meta, dict) else None
    if (not isinstance(meta, dict) or set(meta) != {"api", "reason"} or meta["api"] != 1 or not isinstance(reason, str)
            or not reason.strip() or len(reason) > TIER2_REASON_MAX):
        raise RenderError("tier2.json must be {api: 1, reason: why Tier 1 cannot express this, at most 300 chars}")
    try:
        check_processor(payload["processor.py"], manifest.kind)
    except Tier2StaticError as exc:
        raise RenderError(f"Tier 2 static check: {exc}") from None
    return {"code": payload["processor.py"], "reason": reason}


def tier2_runtime(cfg):
    """(fx config, runtime cli, runner) for a Tier 2 render, or a structured 'unavailable' failure."""
    from editz.tier2.runner import Tier2Failure
    from editz.tier2.sandbox import default_run, tier2_status
    if cfg.fx is None:
        raise Tier2Failure("G1", "unavailable", "Tier 2 is off: set [fx] enabled = true or pass `editz run --tier2`")
    cli = cfg.tier2_cli
    if cli is None:
        status = tier2_status(cfg.fx)
        if not status.available:
            raise Tier2Failure("G1", "unavailable", f"Tier 2 asset needs a working sandbox: {status.reason}")
        cli = status.cli
    return cfg.fx, cli, cfg.tier2_run or default_run


def _beat_grid(context):
    period = context.beat_period
    first = -context.beat_phase * period
    count = int(math.ceil((context.duration or context.frames / context.fps) / period)) + 2
    return tuple(round(first + k * period, 9) for k in range(count))


def _render_tier2(manifest, parsed, values, context, refs, directory, cfg):
    from editz.tier2.runner import FxJob, decode_frames, encode_frames, run_once
    fx, cli, sandbox_run = tier2_runtime(cfg)
    fps = Fraction(context.fps).limit_denominator(1001)
    inputs = [refs.a, refs.b] if manifest.kind == "transition" else [refs.a]
    frames = [decode_frames(path, context.width, context.height, context.frames, fps, timeout=cfg.timeout_s)
              for path in inputs]
    spec = FxJob(kind=manifest.kind, code=parsed["code"], params=values, fps=fps, seed=context.seed,
                 beats=_beat_grid(context))
    start = time.monotonic()
    result = run_once(spec, frames[0], frames[1] if len(frames) == 2 else None, fx=fx, cli=cli,
                      timeout=fx.timeout_s, run=sandbox_run)
    video = encode_frames(result.frames, fps, directory / "clip.mp4", timeout=cfg.timeout_s,
                          max_bytes=cfg.max_video_bytes)
    return video, time.monotonic() - start, result


@dataclass(frozen=True)
class Rendered:
    video: Path
    stats: dict
    context: RenderContext
    reference: object


@dataclass(frozen=True)
class Preview:
    video: Path
    still: Path
    sheet: Path
    stats: dict


def _lines(manifest, payload, values, context, parsed, directory, run, cfg):
    inputs = 2 if manifest.kind == "transition" else 1
    prefixes = [f"[{i}:v]settb=1/{context.fps:g},setpts=PTS-STARTPTS,format=yuv444p[r{i}]" for i in range(inputs)]
    if manifest.engine == "graph" and manifest.kind == "look":
        cube = directory / "generated.cube"
        cube.write_bytes(payload.get("look.cube") or _bake_graph_cube(parsed, values, cfg, run))
        lines = [f"[r0]lut3d=file={filter_path(cube)},format=yuv420p[out]"]
    elif manifest.engine == "graph":
        lines = compile_graph(parsed, values, context, [f"r{i}" for i in range(inputs)], "out", "preview")
    elif manifest.engine == "svg":
        from editz.edit import Graphic
        from editz.graphics import _interp_params, render_png
        template, fonts = parsed
        # v2 (#87): a keyframed template renders one PNG per frame (on one canvas), else a single PNG
        times = [i / context.fps for i in range(context.frames + 1)] if template.spec.keyframes else [0.0]
        stub = Graphic(template="preview", start_s=0, end_s=1)
        envs = [_interp_params(stub, t, values, template.spec.keyframes) for t in times]
        sized = [_graphic_svg(template, env, fonts) for env in envs]
        size = tuple(max(c) for c in zip(*(sz for _, sz in sized)))
        zoom = min(context.width / 1080, context.width / size[0], context.height / size[1])
        total = 0
        for i, env in enumerate(envs):
            svg, _ = _graphic_svg(template, env, fonts, size)
            if fonts is not None:
                png = render_png(svg, zoom, fonts)
            else:
                import resvg_py
                png = bytes(resvg_py.svg_to_bytes(svg_string=svg, zoom=zoom, skip_system_fonts=True))
            total += len(png)
            if total > cfg.max_video_bytes:
                raise RenderError("graphic PNG exceeds its cap")
            (directory / ("graphic.png" if len(envs) == 1 else f"graphic-{i:05d}.png")).write_bytes(png)
        lines = ["[1:v]format=rgba[graphic]",
                 "[r0][graphic]overlay=x=(main_w-overlay_w)/2:y=(main_h-overlay_h)/2:shortest=1,format=yuv420p[out]"]
    elif manifest.engine == "xfade-expr":
        expr = compile_xfade(parsed["expr"], values, context)
        lines = [f"[r0][r1]xfade=transition=custom:duration={(context.frames-1)/context.fps:.9f}:offset=0:"
                 f"expr='{expr}',trim=end_frame={context.frames},format=yuv420p[out]"]
    elif manifest.engine == "builtin":
        from editz.assetlib.builtins import native_effect, native_transition
        from editz.assetlib.plan import AssetUse
        use = AssetUse(ref=f"{manifest.name}@1#{manifest.content_sha256}", params=values)
        if manifest.kind == "effect":
            from editz.effects import chain as native_chain
            lines = native_chain(native_effect(use), 0, 0, [0., .5, 1., 1.5, 2., 2.5, 3., 3.5], 120.,
                                 context.width, str(context.seed)) or ["[r0]null[c0]"]
            lines += ["[c0]format=yuv420p[out]"]
        else:
            from editz.transitions import Resolved, xfade_name
            transition = native_transition(use)
            if transition.type == "cut":
                half = context.frames // 2
                lines = [f"[r0]trim=end_frame={half},setpts=PTS-STARTPTS[a]",
                         f"[r1]trim=start_frame={half}:end_frame={context.frames},setpts=PTS-STARTPTS[b]",
                         "[a][b]concat=n=2:v=1:a=0,format=yuv420p[out]"]
            else:
                name = xfade_name(Resolved(1, transition.type, context.frames, transition.direction))
                lines = [f"[r0][r1]xfade=transition={name}:duration={(context.frames-1)/context.fps:.9f}:offset=0,"
                         f"trim=end_frame={context.frames},format=yuv420p[out]"]
    else:
        from editz.looks import colour_filter, finish_filter, look_seed
        from editz.lut import bake_table, cube_text, parse_cube
        bounded = lambda cmd, timeout, stdin: run(cmd, min(timeout, cfg.timeout_s), stdin)
        cube = directory / "generated.cube"
        if "legacy-entry.json" in payload:
            cube.write_bytes(payload["look.cube"])
            seed = look_seed(parsed.name)
        else:
            table = bake_table(colour_filter(parsed.colour), run=bounded)
            if "look.cube" in payload and not np.allclose(parse_cube(payload["look.cube"].decode()), table, atol=0.000002, rtol=0):
                raise RenderError("supplied cube does not match the locally generated Look")
            cube.write_text(cube_text(table, "editz-generated"))
            seed = context.seed
        filters = chain(f"lut3d=file={filter_path(cube)}", finish_filter(parsed.finish, seed), "format=yuv420p")
        lines = [f"[r0]{filters}[out]"]
    return prefixes + lines


def render_asset(manifest, payload, workdir, *, config=None, params=None, run=run_bytes, baseline=False, reference=None):
    cfg = settings(config)
    manifest, values, context, parsed, estimate, trusted = prepare_asset(manifest, payload, cfg, params)
    refs = reference or reference_pair(Path(workdir) / "references", width=context.width, height=context.height,
                          fps=context.fps, duration=context.frames/context.fps,
                          timeout=cfg.timeout_s, max_video_bytes=cfg.max_video_bytes, run=run)
    fonts = parsed[1] if manifest.engine == "svg" else None
    camera_primitive = manifest.engine == "builtin" and parsed["primitive"] in {"push-in", "whip"}
    whip_base = manifest.engine == "graph" and parsed.base == "whip"
    compiler = RENDER_VERSION
    if camera_primitive or whip_base:
        from editz.assetlib.camera_preview import CAMERA_PREVIEW_VERSION, camera_preview
        compiler += "/" + CAMERA_PREVIEW_VERSION
    if whip_base:
        compiler += "/whip-base-v1"
    key = hashlib.sha256(canonical_json({"content": manifest.content_sha256, "params": values,
                       "compiler": compiler, "reference": refs.data_sha256,
                       "context": context.model_dump(mode="json"), "baseline": baseline,
                       "fonts": [file_hash(fonts.display), file_hash(fonts.body)] if fonts else []})).hexdigest()
    directory = Path(workdir) / key[:24]
    directory.mkdir(parents=True, exist_ok=True)
    if camera_primitive:
        camera = camera_preview(manifest, values, refs, directory / CAMERA_PREVIEW_VERSION, context,
                                baseline=baseline, timeout=cfg.timeout_s,
                                max_video_bytes=cfg.max_video_bytes, run=run)
        stats = {"key": key, "params": values, "elapsed_s": camera.elapsed_s,
                 "processing_s": camera.processing_s, "estimate": estimate.model_dump(),
                 "trusted_builtin": trusted, "bytes": camera.video.stat().st_size,
                 "camera_compiler": CAMERA_PREVIEW_VERSION}
        return Rendered(camera.video, stats, context, camera.reference)
    video = directory / "clip.mp4"
    if manifest.engine == "python" and not baseline:
        video, elapsed, result = _render_tier2(manifest, parsed, values, context, refs, directory, cfg)
        stats = {"key": key, "params": values, "elapsed_s": elapsed,
                 "processing_s": result.ms_per_frame * context.frames / 1000, "estimate": estimate.model_dump(),
                 "trusted_builtin": False, "bytes": video.stat().st_size,
                 "tier2": {"ms_per_frame": result.ms_per_frame, "sha256": result.sha256, "log": result.log}}
        return Rendered(video, stats, context, refs)
    camera = None
    if whip_base:
        from editz.assetlib.builtins import builtin_asset
        native, _ = builtin_asset("whip")
        # Direction belongs to the native transition, never to graph parameters.
        # Preview uses the package default; reel expansion preserves plan direction.
        camera = camera_preview(native, {}, refs, directory / CAMERA_PREVIEW_VERSION, context,
                                timeout=cfg.timeout_s, max_video_bytes=cfg.max_video_bytes, run=run)
        refs = ReferencePair(camera.video, camera.video, context.width, context.height, context.fps,
                             context.frames, file_hash(camera.video))
        half = context.frames // 2
        lines = ["[0:v]format=yuv420p[out]"] if baseline else [
            "[0:v]split[wa][wb]",
            f"[wa]trim=end_frame={half},setpts=PTS-STARTPTS,tpad=stop_mode=clone:stop={half},"
            f"settb=1/{context.fps:g},setpts=N/({context.fps:g}*TB)[r0]",
            f"[wb]trim=start_frame={half}:end_frame={context.frames},setpts=PTS-STARTPTS,"
            f"tpad=start_mode=clone:start={half},settb=1/{context.fps:g},setpts=N/({context.fps:g}*TB)[r1]",
            *compile_graph(parsed, values, context, ["r0", "r1"], "out", "preview"),
        ]
    else:
        lines = ["[0:v]format=yuv420p[out]"] if baseline else _lines(manifest, payload, values, context, parsed, directory, run, cfg)
    args = ffmpeg_argv("-loglevel", "info", "-benchmark", "-filter_complex_threads", "1", "-threads", "1", "-i", str(refs.a))
    if manifest.kind == "transition" and not baseline and not whip_base:
        args += ["-threads", "1", "-i", str(refs.b)]
    elif manifest.engine == "svg" and not baseline:
        if (directory / "graphic.png").exists():
            args += ["-loop", "1", "-framerate", str(context.fps), "-i", str(directory / "graphic.png")]
        else:
            args += ["-framerate", str(context.fps), "-i", str(directory / "graphic-%05d.png")]
    args += ["-filter_complex", ";".join(lines), "-map", "[out]", "-an", "-frames:v", str(context.frames + 1),
             "-c:v", "libx264", "-preset", "ultrafast", "-qp", "0", "-threads", "1",
             "-pix_fmt", "yuv420p", "-video_track_timescale", "90000", "-fs", str(cfg.max_video_bytes), str(video)]
    start = time.monotonic()
    timeout = cfg.timeout_s - camera.elapsed_s if camera else cfg.timeout_s
    if timeout <= 0:
        raise RenderError("native whip extension exceeded its wall-clock timeout")
    _, error = checked(args, timeout=timeout, run=run)
    elapsed = time.monotonic() - start
    if not video.is_file() or not 0 < video.stat().st_size < cfg.max_video_bytes:
        raise RenderError("render output is missing or exceeds its cap")
    match = re.search(r"bench:.*rtime=([0-9.]+)s", error)
    if match is None:
        raise RenderError("ffmpeg omitted processing-time measurement")
    stats = {"key": key, "params": values, "elapsed_s": elapsed, "processing_s": float(match[1]),
             "estimate": estimate.model_dump(), "trusted_builtin": trusted, "bytes": video.stat().st_size}
    if camera:
        # G9 compares only authored postprocessing with its neutral equivalent.
        # Native remapping work is measured and reported separately, just as it is
        # for a native whip in the final reel; authored estimates remain strict.
        stats.update(elapsed_s=elapsed + camera.elapsed_s, camera_compiler=CAMERA_PREVIEW_VERSION,
                     native_camera_processing_s=camera.processing_s,
                     total_processing_s=camera.processing_s + float(match[1]), native_base="whip")
    return Rendered(video, stats, context, refs)


def probe_video(path, cfg, run=run_bytes):
    raw, _ = checked(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames",
                      "-show_entries", "stream=width,height,pix_fmt,time_base,avg_frame_rate,nb_read_frames",
                      "-of", "json", str(path)], timeout=cfg.timeout_s, run=run)
    streams = json.loads(raw).get("streams", [])
    if len(streams) != 1:
        raise RenderError("expected exactly one video stream")
    return streams[0]


def decode_video(path, cfg, run=run_bytes):
    probe = probe_video(path, cfg, run)
    width, height = int(probe["width"]), int(probe["height"])
    frames = int(probe["nb_read_frames"])
    if not 0 < frames * width * height * 3 <= cfg.max_decode_bytes:
        raise RenderError("decoded video exceeds its cap or has no frames")
    raw = Path(path).with_suffix(".rgb")
    try:
        checked(ffmpeg_argv("-threads", "1", "-i", str(path), "-an", "-threads", "1",
                           "-pix_fmt", "rgb24", "-f", "rawvideo", "-fs", str(cfg.max_decode_bytes + 1), str(raw)),
                timeout=cfg.timeout_s, run=run)
        if raw.stat().st_size != frames * width * height * 3:
            raise RenderError("decoded video byte count disagrees with stream metadata")
        return np.memmap(raw, dtype=np.uint8, mode="r", shape=(frames, height, width, 3)), probe, file_hash(raw)
    finally:
        # POSIX mappings retain the bytes while each gate uses them; the large
        # scratch file no longer persists through the remaining sample renders.
        raw.unlink(missing_ok=True)


def make_preview(rendered, cfg, run=run_bytes):
    still, sheet = rendered.video.with_name("still.png"), rendered.video.with_name("sheet.png")
    frames = int(probe_video(rendered.video, cfg, run)["nb_read_frames"])
    indices = sorted({round(i * (frames - 1) / 8) for i in range(9)})
    select = "+".join(f"eq(n,{index})" for index in indices)
    thumb_w = min(180, cfg.width)
    thumb_h = max(2, round(thumb_w * cfg.height / cfg.width))
    for target, vf in ((still, f"select='eq(n,{frames//2})'"),
                       (sheet, f"select='{select}',scale={thumb_w}:{thumb_h},tpad=stop_mode=clone:stop=9,tile=3x3")):
        checked(ffmpeg_argv("-threads", "1", "-i", str(rendered.video), "-vf", vf, "-frames:v", "1",
                           "-threads", "1", "-fs", str(cfg.max_video_bytes), str(target)),
                timeout=cfg.timeout_s, run=run)
        if not target.is_file() or not 0 < target.stat().st_size < cfg.max_video_bytes:
            raise RenderError("preview PNG is missing or exceeds its cap")
    return Preview(rendered.video, still, sheet, rendered.stats)


def _video_references(on, workdir, context, cfg):
    paths = (on,) if isinstance(on, (str, Path)) else tuple(on)
    needed = 2 if context.kind == "transition" else 1
    if len(paths) != needed:
        raise RenderError("transition previews need two input videos" if needed == 2 else "preview needs one input video")
    directory = Path(workdir) / "reel-reference"
    directory.mkdir(parents=True, exist_ok=True)
    outputs = []
    for index, path in enumerate(paths):
        target = directory / f"{index}.mp4"
        filters = (f"fps={context.fps:g},scale={context.width}:{context.height}:force_original_aspect_ratio=increase,"
                   f"crop={context.width}:{context.height},tpad=stop_mode=clone:stop={context.frames},"
                   f"trim=end_frame={context.frames},setpts=PTS-STARTPTS,format=yuv420p")
        checked(ffmpeg_argv("-threads", "1", "-i", str(Path(path)), "-an", "-vf", filters,
                           "-frames:v", str(context.frames), "-c:v", "libx264", "-preset", "ultrafast",
                           "-qp", "0", "-threads", "1", "-video_track_timescale", "90000",
                           "-fs", str(cfg.max_video_bytes), str(target)), timeout=cfg.timeout_s)
        if not target.is_file() or not 0 < target.stat().st_size < cfg.max_video_bytes:
            raise RenderError("reel preview reference is missing or exceeds its cap")
        outputs.append(target)
    if len(outputs) == 1:
        outputs.append(outputs[0])
    digest = hashlib.sha256(canonical_json([file_hash(path) for path in outputs])).hexdigest()
    return ReferencePair(*outputs, context.width, context.height, context.fps, context.frames, digest)


def preview_asset(manifest, payload, workdir, *, config=None, params=None, on=None):
    cfg = settings(config)
    if on is not None and manifest.engine == "graph":
        parsed = prepare_asset(manifest, payload, cfg, params)[3]
        if parsed.base == "whip":
            raise RenderError("on=reel for a whip base requires trusted spherical camera context; "
                              "use on=reference for the native sweep preview")
    refs = _video_references(on, workdir, context_for(manifest, cfg), cfg) if on is not None else None
    rendered = render_asset(manifest, payload, workdir, config=cfg, params=params, reference=refs)
    digest = decode_video(rendered.video, cfg)[2]
    if manifest.engine == "python":
        # Every Tier 2 preview runs twice in fresh containers (G7); a processor that differs is rejected.
        from editz.tier2.runner import Tier2Failure
        repeat = render_asset(manifest, payload, Path(workdir) / "repeat", config=cfg, params=params,
                              reference=rendered.reference)
        if decode_video(repeat.video, cfg)[2] != digest:
            raise Tier2Failure("G7", "nondeterministic", "two preview renders of the same input differ; seed "
                                                         "randomness with ctx.rng and avoid unseeded generators")
        rendered.stats["tier2"]["runs"] = 2
    return make_preview(rendered, cfg)
