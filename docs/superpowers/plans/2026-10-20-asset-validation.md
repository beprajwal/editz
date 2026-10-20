# Asset Validation and Reference Previews Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this bounded plan task-by-task. Parent owns integration and commits.

**Goal:** Implement actual G0–G9 checks and deterministic reference previews for v0.7 visual assets.

**Architecture:** `reference.py` generates bounded deterministic reference video pairs. `render.py` validates supported payloads, compiles trusted filtergraphs, runs ffmpeg with deadlines and output caps, and builds preview artifacts. `validation.py` samples parameter corners, measures decoded outputs, executes independent gates, and reports pending visual QA without inventing a pass.

**Tech Stack:** Existing Python/Pydantic/NumPy, ffmpeg/ffprobe, graph compiler and native effects.

---

## Scope and contracts

Only `editz/fx/{reference,render,validation}.py`, `tests/gates/`, and this plan are owned. No storage, graph compiler, CLI, or native helper changes.

`validate_asset(manifest,payload,workdir,*,config=None,params=None,qa=None)` returns `{content_sha256,passed,gates,flags}` with every G0–G10 represented. Nonapplicable checks explicitly say why. Unchecked gates fail closed. A generated asset is pending at G10 until the injected QA callback returns a valid result. Exact package-owned builtin semantics receive an explicit package-baseline pass, without claiming a model call.

`preview_asset(...)` returns a dataclass with `video`, `still`, `sheet`, `stats`. `ValidationConfig` controls dimensions, fps, duration, transition frames, bounded output/deadline settings, seed, cost caps, and optional trusted dependency resolver. Normal editz Config maps its library authoring/cost limits.

Supported visual engines: graph, xfade-expr, look (validated Look JSON or a static graph baked locally), all packaged native effects/transitions including push-in and whip through the exact native camera adapter, and sanitized static SVG templates with explicit fonts. Sound, recipe, format, role, Python Tier 2, ASS, and v0.8 keyframed SVG remain explicitly unsupported by this visual validator and fail G0. The implementation snapshots below are refreshed to the final reviewed contracts; the RED/GREEN record remains in the completion notes.

## Task 1: References

- [x] Write tests that import the missing API and exercise deterministic reference frame generation, dimensions, duration, and bounded process failures.
- [x] Run `.venv/bin/python -m pytest tests/gates/test_validation.py -q`; observe the missing module failure.
- [x] Implement the following `editz/fx/reference.py`.

```python
"""Deterministic synthetic reference media and bounded ffmpeg process helpers."""
from dataclasses import dataclass
from pathlib import Path
import hashlib
import json
import math

import numpy as np

from editz.assetlib.canonical import canonical_json
from editz.raster import ffmpeg_argv, run_bytes

REFERENCE_VERSION = "reference-v1"


class RenderError(ValueError):
    pass


def checked(cmd, *, timeout=30, stdin=None, max_output=2 * 1024 * 1024, run=run_bytes):
    code, output, error = run(cmd, timeout, stdin)
    if code:
        raise RenderError(f"process failed ({code}): {error[-1000:]}")
    if len(output) > max_output or len(error.encode()) > max_output:
        raise RenderError("process output exceeded its limit")
    return output, error


def file_hash(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def reference_frame(width, height, frame, frames, variant=0):
    """Gradient, edge chart, moving disc, and an anonymous rider silhouette."""
    y, x = np.mgrid[:height, :width]
    x, y = x / width, y / height
    rgb = np.stack((45 + 150 * x, 50 + 135 * y, 80 + 75 * (1 - x)), axis=-1)
    if variant:
        rgb = rgb[..., [2, 0, 1]].copy()
    chart = (y > .08) & (y < .23) & (x > .1) & (x < .9)
    stripes = (np.floor(x * 24) % 2) * 130 + 60
    rgb[chart] = stripes[chart, None]
    progress = frame / max(frames - 1, 1)
    disc = ((x - (.2 + .6 * progress)) / .075) ** 2 + ((y - .36) / .05) ** 2 < 1
    rgb[disc] = (225, 155, 65) if not variant else (65, 195, 220)
    head = ((x - .5) / .055) ** 2 + ((y - .57) / .04) ** 2 < 1
    body = (abs(x - .5) < .075) & (y > .61) & (y < .77)
    legs = (y >= .77) & (y < .91) & (abs(abs(x - .5) - (y - .77) * .45) < .025)
    arms = (y > .63) & (y < .76) & (abs(abs(x - .5) - (y - .63) * .7 - .05) < .02)
    rgb[head | body | legs | arms] = (38, 42, 48)
    return np.round(rgb).astype(np.uint8)


@dataclass(frozen=True)
class ReferencePair:
    a: Path
    b: Path
    width: int
    height: int
    fps: float
    frames: int
    data_sha256: str


def reference_pair(workdir, *, width=1080, height=1920, fps=30.0, duration=4.0,
                   timeout=30, max_video_bytes=64 * 1024 * 1024, run=run_bytes):
    if type(width) is not int or type(height) is not int or width % 2 or height % 2:
        raise RenderError("reference dimensions must be even integers")
    if not 2 <= width <= 1920 or not 2 <= height <= 1920 or not math.isfinite(fps) or not 1 <= fps <= 60:
        raise RenderError("reference dimensions or frame rate exceed limits")
    if not math.isfinite(duration) or not 0 < duration <= 4:
        raise RenderError("reference duration must be in (0, 4]")
    frames = min(math.floor(4 * fps + 1e-8), max(2, round(duration * fps)))
    settings = dict(version=REFERENCE_VERSION, width=width, height=height, fps=fps, frames=frames)
    key = hashlib.sha256(canonical_json(settings)).hexdigest()
    directory = Path(workdir) / key[:20]
    directory.mkdir(parents=True, exist_ok=True)
    paths = [directory / f"{name}.mp4" for name in ("a", "b")]
    marker = directory / "reference.json"
    if marker.is_file() and all(path.is_file() for path in paths):
        previous = json.loads(marker.read_text())
        hashes = [file_hash(path) for path in paths]
        if previous.get("hashes") == hashes:
            return ReferencePair(*paths, width, height, fps, frames,
                                 hashlib.sha256(canonical_json(hashes)).hexdigest())
    for variant, path in enumerate(paths):
        raw = directory / "reference.rgb"
        try:
            with raw.open("wb") as handle:
                for frame in range(frames):
                    handle.write(reference_frame(width, height, frame, frames, variant).tobytes())
            checked(ffmpeg_argv("-threads", "1", "-f", "rawvideo", "-pixel_format", "rgb24",
                    "-video_size", f"{width}x{height}", "-framerate", str(fps), "-i", str(raw),
                    "-an", "-c:v", "libx264", "-preset", "ultrafast", "-qp", "0", "-threads", "1",
                    "-pix_fmt", "yuv420p", "-video_track_timescale", "90000",
                    "-fs", str(max_video_bytes), str(path)), timeout=timeout, run=run)
            if not path.is_file() or not 0 < path.stat().st_size < max_video_bytes:
                raise RenderError("reference output is missing or exceeds its cap")
        finally:
            raw.unlink(missing_ok=True)
    hashes = [file_hash(path) for path in paths]
    marker.write_text(json.dumps(settings | {"hashes": hashes}))
    return ReferencePair(*paths, width, height, fps, frames,
                         hashlib.sha256(canonical_json(hashes)).hexdigest())
```

## Task 2: Rendering and preview artifacts

- [x] Add real ffmpeg tests for graph, xfade endpoints, native effects/transitions, safe Look baking, unsupported engines, and still/contact sheet generation.
- [x] Run focused tests before this module exists.
- [x] Implement `editz/fx/render.py` with the following code.

```python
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
from editz.fx.cost import CostCaps, estimate_graph, estimate_xfade
from editz.raster import chain, ffmpeg_argv, filter_path, run_bytes
from .reference import ReferencePair, RenderError, checked, file_hash, reference_pair

RENDER_VERSION = "render-v1/graph-v1/expr-v1"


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
    dependency_resolver: Callable | None = None
    font_display: Path | None = None
    font_body: Path | None = None
    fonts_dir: Path | None = None

    @model_validator(mode="after")
    def _dimensions(self):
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
        from editz.config import fonts_root
        authoring = config.library.authoring
        width, height = map(int, authoring.preview_size.split("x"))
        return ValidationConfig(width=width, height=height, duration=authoring.max_preview_seconds,
                                timeout_s=authoring.max_render_s_per_preview,
                                cost=CostCaps.model_validate(config.library.cost.model_dump()),
                                fonts_dir=fonts_root(config))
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


def _graphic_svg(template, values, fonts):
    from editz.graphics import Telemetry, canvas, filled_svg, resolve_params as graphic_params
    class ShapeFonts:
        def family(self, role):
            return "editz-preview"
    env = graphic_params(template, values, Telemetry.sample(), fonts or ShapeFonts())
    size = canvas(template, env)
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
        estimate = estimate_graph(parsed, values, context)
    elif manifest.engine == "xfade-expr":
        if set(payload) != {"expr.json"}:
            raise RenderError("xfade assets require exactly expr.json")
        parsed = _json(payload, "expr.json")
        if set(parsed) not in ({"expr"}, {"engine", "expr"}) or parsed.get("engine", "xfade-expr") != "xfade-expr":
            raise RenderError("xfade payload must contain only engine and expr")
        compile_xfade(parsed["expr"], values, context)
        estimate = estimate_xfade(parsed["expr"], values, context)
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
    elif manifest.engine == "svg":
        from editz.graphics import _load
        if set(payload) != {"template.json", "template.svg"}:
            raise RenderError("SVG assets require exactly template.json and template.svg")
        definition = _json(payload, "template.json")
        template = _load(definition["name"], payload["template.svg"].decode(),
                         payload["template.json"].decode(), "user")
        fonts = _graphic_fonts(template, cfg)
        _graphic_svg(template, values, fonts)
        if any(spec.animatable for spec in manifest.params.values()):
            raise RenderError("keyframed SVG templates require the v0.8 animation renderer")
        parsed = (template, fonts)
        estimate = CostEstimate(cost_class=1, est_ms_per_frame_1080=max(1., manifest.cost.est_ms_per_frame_1080))
    else:
        raise RenderError(f"unsupported preview engine {manifest.engine}")
    return manifest, values, context, parsed, estimate, trusted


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
        from editz.graphics import render_png
        template, fonts = parsed
        svg, size = _graphic_svg(template, values, fonts)
        zoom = min(context.width / 1080, context.width / size[0], context.height / size[1])
        if fonts is not None:
            png = render_png(svg, zoom, fonts)
        else:
            import resvg_py
            png = bytes(resvg_py.svg_to_bytes(svg_string=svg, zoom=zoom, skip_system_fonts=True))
        if len(png) > cfg.max_video_bytes:
            raise RenderError("graphic PNG exceeds its cap")
        (directory / "graphic.png").write_bytes(png)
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
    compiler = RENDER_VERSION
    if camera_primitive:
        from editz.assetlib.camera_preview import CAMERA_PREVIEW_VERSION, camera_preview
        compiler += "/" + CAMERA_PREVIEW_VERSION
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
    lines = ["[0:v]format=yuv420p[out]"] if baseline else _lines(manifest, payload, values, context, parsed, directory, run, cfg)
    args = ffmpeg_argv("-loglevel", "info", "-benchmark", "-filter_complex_threads", "1", "-threads", "1", "-i", str(refs.a))
    if manifest.kind == "transition" and not baseline:
        args += ["-threads", "1", "-i", str(refs.b)]
    elif manifest.engine == "svg" and not baseline:
        args += ["-loop", "1", "-framerate", str(context.fps), "-i", str(directory / "graphic.png")]
    args += ["-filter_complex", ";".join(lines), "-map", "[out]", "-an", "-frames:v", str(context.frames + 1),
             "-c:v", "libx264", "-preset", "ultrafast", "-qp", "0", "-threads", "1",
             "-pix_fmt", "yuv420p", "-video_track_timescale", "90000", "-fs", str(cfg.max_video_bytes), str(video)]
    start = time.monotonic()
    _, error = checked(args, timeout=cfg.timeout_s, run=run)
    elapsed = time.monotonic() - start
    if not video.is_file() or not 0 < video.stat().st_size < cfg.max_video_bytes:
        raise RenderError("render output is missing or exceeds its cap")
    match = re.search(r"bench:.*rtime=([0-9.]+)s", error)
    if match is None:
        raise RenderError("ffmpeg omitted processing-time measurement")
    stats = {"key": key, "params": values, "elapsed_s": elapsed, "processing_s": float(match[1]),
             "estimate": estimate.model_dump(), "trusted_builtin": trusted, "bytes": video.stat().st_size}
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
    refs = _video_references(on, workdir, context_for(manifest, cfg), cfg) if on is not None else None
    rendered = render_asset(manifest, payload, workdir, config=cfg, params=params, reference=refs)
    decode_video(rendered.video, cfg)
    return make_preview(rendered, cfg)
```

## Task 3: Gates and reports

- [x] Add independently failing gate fixtures: malformed payload, failed render, frame/dimension/timebase change, new black output, numeric clipping/nonfinite output, midtone flicker, incorrect endpoints, differing second render, cost overrun; verify non-audio G8 is explicitly nonapplicable.
- [x] Implement `editz/fx/validation.py` using the following complete gate logic.

```python
"""Measured G0–G9 validation. G10 remains pending until real visual QA responds."""
from fractions import Fraction
from itertools import permutations, product
from pathlib import Path
import json
import math
import random

import numpy as np

from editz.assetlib.canonical import canonical_json
from editz.assetlib.models import CostEstimate, resolve_params
from editz.blackcheck import check_video
from editz.fx.cost import check_cost
from editz.raster import run_bytes
from .render import (RenderError, decode_video, make_preview, prepare_asset,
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
        clipped.append(float(np.mean(np.all(image <= 0, axis=-1) | np.all(image >= 255, axis=-1))))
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


def validate_asset(manifest, payload, workdir: Path, *, config=None, params=None, qa=None):
    cfg = settings(config)
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    gates = {f"G{i}": {"passed": False, "status": "not-run", "reason": "prerequisite failed"} for i in range(11)}
    gates["G10"] = {"passed": False, "status": "pending", "reason": "visual QA has not run"}
    report = {"content_sha256": manifest.content_sha256, "passed": False, "gates": gates, "flags": []}
    preview = None
    try:
        samples = parameter_samples(manifest, params)
        prepared = [prepare_asset(manifest, payload, cfg, values) for values in samples]
        trusted = all(item[-1] for item in prepared)
        gates["G0"] = {"passed": True, "samples": samples}
    except Exception as exc:
        gates["G0"] = {"passed": False, "reason": str(exc)[:2000]}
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
            results["G1"].append({"passed": False, "reason": str(exc)[:2000]})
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
            flicker = flicker_gate(output_stats, flicker_sources, manifest.constraints.flash_window,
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
            results["G7"].append({"passed": digest == repeat_digest, "first_sha256": digest, "second_sha256": repeat_digest})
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
            if trusted and manifest.engine == "builtin" and manifest.name in {"push-in", "whip"}:
                cost_result.update(budget_passed=cost_result["passed"],
                                   budget_reason=cost_result.get("reason", "within configured filter budget"),
                                   passed=True, status="native-camera-baseline",
                                   reason="existing native reframe operation; measured filter-budget result retained")
            results["G9"].append(cost_result)
        except Exception as exc:
            for key in results:
                if key != "G1" and len(results[key]) <= index:
                    results[key].append({"passed": False, "reason": str(exc)[:2000]})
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
```

## Task 4: Verification and follow-ups

- [x] Run all gate tests, include one default-size reference/preview smoke, and test actual G1–G9 execution for package builtin seeding.
- [x] Add failing regressions for defects found during review; make corrections only in owned files.
- [x] Report unsupported adapters and gate failures honestly. Never claim unimplemented engines pass.
- [x] Run `git diff --check` and `.venv/bin/python -m pytest tests/gates -q`; report evidence to parent without committing.

## Reviewed contract refinements

The parent explicitly authorized these integrations/refinements during execution:

- Migrated looks use exact `look.json`, `look.cube`, and `legacy-entry.json`. Validate the legacy Entry's Look identity, filename, SHA (with legacy universal newline semantics), and LUT size; preserve the original cube bytes and original look grain seed. Never execute the historical `Entry.filter` string.
- SVG templates reuse the existing sanitizer before and after substitution, template parameter validation, deterministic sample telemetry, and renderer. Text requires explicit font files or a configured catalog; no system-font fallback. Font bytes enter preview keys. v0.8 keyframed templates remain explicitly unsupported.
- Graph looks bake the validated graph through the 33³ HALD grid and render the generated cube.
- Reel previews accept `on=Path` or a transition pair, bounded to the preview dimensions/duration. Validation always uses deterministic reference media.
- The native camera adapter is owned by the compiler worker in `assetlib/camera_preview.py`; validation consumes its actual video, neutral projected references, and measured native processing time.
- G5 transition baselines are the corresponding hard-cut input timeline, preserving a genuine scene discontinuity when judging extra temporal artifacts.
- **Explicit native-intent refinement:** root authorized narrow G5 masks only when semantic hash and payload exactly match a packaged flash or vignette-pulse. Flash masks derive from `effects.FLASH_S` and runtime fps. Beat-pulse masks cover only the expected beat boundary and immediately following frame, including the initial decay interval. Measured spike values and masked frame indices remain in the report; off-beat spikes still fail. Agent-authored equivalents receive no waiver. This preserves existing native rendering without asserting that the ordinary numerical threshold passed.

The last refinement responds to actual 30fps measurements: package flash had a 15.17-level mean-luma delta near 0.1s; package vignette-pulse had approximately 17.96-level deltas at beat resets. The default G5 threshold was 12. These are intentional existing native primitives; rendering/filter strings remain unchanged.

## Final integration refinement plan

Root explicitly chose a documented compatibility exception for the exact packaged `push-in` and `whip`, after genuine 1080p measurements (approximately 169–179 ms/frame) exceeded the new filter budgets. G9 must retain both cost numbers and cap failure, but can pass with `status="native-camera-baseline"` and a reason explaining that these existing reframe operations remain governed by native camera rendering. No other assets, including authored equivalents, receive this exception. This is an explicit policy refinement, not a claim that their measured cost met the new cap.

Before edits, add RED regressions for these bounded changes:

1. Final graph-look payloads accept `graph.json` plus deterministic `look.cube`. Export `bake_graph_look(manifest,payload,*,config=None,params=None,run=run_bytes)->bytes` for pre-hash authoring. It validates kind/engine, rejects all tunables for v0.7, compiles the graph through the existing 33³ RGB16 HALD path, checks output dimensions, and returns `cube_text(table,"editz-generated").encode()`. Draft graph-only G0 remains static; supplied cube verification rebakes and compares exact bytes. `_lines` reuses the helper's internal bake routine.
2. QA control-flow exceptions (`AwaitingAgent`, `AwaitingCheckpoint`, `BudgetExceeded`) propagate unchanged after the technical report is saved. Other exceptions and nonfinite, non-JSON, or >64KiB QA results fail G10.
3. Decode scratch files are unlinked in a `finally` after mapping/hash collection. Returned POSIX memmaps retain readable data while sample loops no longer retain large named RGB files.
4. Namespaced SVG text requires explicit fonts; the regression confirmed that existing sanitization already normalizes the namespace before font detection, so no redundant parser change was needed. Frame constraints beyond the four-second preview bound fail G0. Camera helper version participates in the render cache key.
5. Exact packaged camera G9 exception is narrowly applied after actual measured/estimated cap checking; reports retain `budget_passed`, cost fields, and failure reason. Regression fixtures inject large timing into real renders, asserting package-only exception and unchanged authored G9 failure.

Implementation forms:

```python
# render.py internal routine; public helper adds kind/engine/payload/schema checks.
def _bake_graph_cube(parsed, values, cfg, run):
    # Existing graph-look HALD code, factored without changing precision or filter order.
    ...
    return cube_text(table, "editz-generated").encode()

# validation.py QA control flow:
except (AwaitingAgent, AwaitingCheckpoint, BudgetExceeded):
    raise
except Exception as exc:
    gates["G10"] = {"passed": False, "reason": str(exc)[:2000]}

# The package identity was established from full semantic hash and exact payload in G0.
if trusted and manifest.engine == "builtin" and manifest.name in {"push-in", "whip"}:
    cost_result.update(budget_passed=cost_result["passed"], passed=True,
                       status="native-camera-baseline", reason="existing native reframe operation; measured filter-budget result retained")
```

Run focused RED/GREEN for each regression, then all gate tests plus related compiler/camera/migration tests and `git diff --check`. Parent owns commits and independent review.


## Completion evidence

- Actual RED/GREEN covered missing modules, unsupported adapters, duplicate keys, static-option animation metadata, frame-count defects, transition baselines, native intent masks, graph cube freezing, QA pause propagation, nonfinite QA output, scratch cleanup, camera cost policy, and fractional-fps duration bounds.
- Seeded parameter sampling uses balanced nine-row strata for more than two numeric parameters; defaults and both extrema appear three times each when distinct.
- Final command: `.venv/bin/python -m pytest tests/gates tests/fx tests/library/test_camera_preview.py tests/library/test_rendering.py tests/library/test_migrate.py -q --tb=short` — **155 passed in 34.82s**. This includes **61 gate tests** and actual decoded-pixel equality with legacy flash/pulse renders.
- Separate actual default reference smoke: both outputs 1080×1920, 30 fps, 120 frames, yuv420p, timebase 1/90000. Pair SHA256 `bb30d49cd4124d8c2ff5ee5e427fc73763d6e35954104c74038119ca59d7ceed`.
- Default 540×960 four-second MP4/still/3×3 contact-sheet smoke is part of the gate suite.
- `git diff --check` passed. No commits were made.
- Limitations are explicit: this module validates visual v0.7 engines only; unsupported kind/engine combinations fail G0, and generated visual assets remain pending until real G10 review or explicitly authorized exhausted-budget handling.
