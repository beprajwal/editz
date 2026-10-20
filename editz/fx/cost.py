"""Conservative Tier 1 cost estimates, measured caps and explicit local calibration."""
from __future__ import annotations

from datetime import datetime, timezone
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import platform
import re
import subprocess
from typing import Literal, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field, field_validator

from editz.assetlib.models import CostEstimate
from .expr import parse_expr
from .graph import Graph, RenderContext, compile_graph, validate_graph, _value
from .whitelist import WHITELIST

REFERENCE_PIXELS = 1080 * 1920
# Milliseconds per 1080x1920 frame before expression weighting. These intentionally
# conservative defaults are replaced only by calibration rendered on this machine.
DEFAULT_COEFFICIENTS = {name: {1: 1.0, 2: 3.0, 3: 5.0, 4: 8.0}[rule.cost_class]
                        for name, rule in WHITELIST.items()}
DEFAULT_COEFFICIENTS['split'] = .05
DEFAULT_COEFFICIENTS['xfade'] = 2.0


class CostCaps(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False, frozen=True)
    transition_ms: float = Field(default=120, gt=0)
    effect_ms: float = Field(default=40, gt=0)
    filter_ms: float = Field(default=40, gt=0)
    reel_filter_ms: float = Field(default=25, gt=0)
    reel_duration_multiplier: float = Field(default=2, gt=0)


class Calibration(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False, frozen=True)
    schema_version: Literal[1] = 1
    coefficients: dict[str, float]
    ffmpeg_version: str
    machine: str
    created_at: str
    width: int = Field(ge=2, le=16384)
    height: int = Field(ge=2, le=16384)
    frames: int = Field(ge=2, le=300)
    fps: float = Field(gt=0, le=240)
    references_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    baseline_ms_per_frame: float = Field(ge=0)

    @field_validator('coefficients')
    @classmethod
    def check_coefficients(cls, values):
        if not values or set(values) - WHITELIST.keys():
            raise ValueError('calibration includes unknown filters or no filters')
        if any(not math.isfinite(v) or v <= 0 for v in values.values()):
            raise ValueError('calibration coefficients must be finite and positive')
        return values


def _coefficients(values):
    merged = DEFAULT_COEFFICIENTS | dict(values or {})
    if set(merged) - WHITELIST.keys() or any(type(v) not in (int, float) or not math.isfinite(v) or v <= 0 for v in merged.values()):
        raise ValueError('cost coefficients must be known, finite and positive')
    return merged


def _machine_id():
    # CPU-family strings are shared by different hosts; copied caches must not
    # replace this host's conservative defaults. Keep hostnames out of reports.
    host = hashlib.sha256(platform.node().encode('utf-8')).hexdigest()
    return f'{platform.system()}-{platform.machine()}-{platform.processor()}-{host}'


@lru_cache(maxsize=1)
def _ffmpeg_version():
    return subprocess.run(['ffmpeg', '-version'], capture_output=True, text=True,
                          timeout=10, check=True).stdout.splitlines()[0]


def coefficients_for(root: Path, overlay: Path | None = None) -> dict[str, float]:
    """Use only a bounded local calibration for this machine and ffmpeg build."""
    for directory in ([overlay, root] if overlay is not None else [root]):
        path = Path(directory) / 'calibration.json'
        if not path.exists() and not path.is_symlink():
            continue
        calibration = load_calibration(path)
        if calibration.machine == _machine_id() and calibration.ffmpeg_version == _ffmpeg_version():
            return dict(calibration.coefficients)
    return {}


def estimate_graph(payload: dict | Graph, params: dict | None = None, context: RenderContext | None = None,
                   *, coefficients: Mapping[str, float] | None = None, kind: str | None = None) -> CostEstimate:
    """Normalized estimate; callers multiply by occupied frames and pixel ratio for wall time."""
    params = params or {}
    context = context or RenderContext(width=1080, height=1920, fps=30, frames=30, kind=kind or 'effect')
    graph = validate_graph(payload, kind or context.kind, {name: {'default': value} for name, value in params.items()})
    # Compilation applies all actual-size bounds before a cost can be reported as valid.
    compile_graph(graph, params, context, [f'costin{i}' for i in range(graph.inputs)], 'costout', 'costfx')
    coeff = _coefficients(coefficients)
    total, cost_class, temporal = 0.0, 1, 1
    for node in graph.nodes:
        rule = WHITELIST[node.filter]
        classification = 4 if node.filter == 'xfade' and 'expr' in node.params else rule.cost_class
        cost_class = max(cost_class, classification)
        weight = 1.0
        for option, value in node.params.items():
            if isinstance(value, dict) and 'expr' in value:
                expression = parse_expr(value['expr'], rule.options[option].expr, params, context.kind)
                weight += expression.pixel_ops / (8 if rule.options[option].expr in {'geq', 'lut', 'xfade', 'blend'} else 200)
        # Temporal convolution cost increases with its actual window.
        if node.filter == 'tmix':
            frames = _value(node.params.get('frames', 3), rule.options['frames'], specs=params,
                            kind=context.kind, params=params, context=context)
            temporal += int(frames) - 1
            weight *= int(frames) / 3
        elif node.filter == 'lagfun':
            decay = _value(node.params.get('decay', .95), rule.options['decay'], specs=params,
                           kind=context.kind, params=params, context=context)
            temporal += math.ceil(math.log(.01) / math.log(decay)) - 1
        total += coeff[node.filter] * weight
    return CostEstimate(cost_class=cost_class, est_ms_per_frame_1080=total, temporal_frames=temporal)


def estimate_xfade(expr: str, params: dict | None = None, context: RenderContext | None = None,
                   *, coefficients: Mapping[str, float] | None = None) -> CostEstimate:
    params = params or {}
    expression = parse_expr(expr, 'xfade', params, 'transition')
    cost = _coefficients(coefficients)['xfade'] * (1 + expression.pixel_ops / 8)
    return CostEstimate(cost_class=4, est_ms_per_frame_1080=cost)


def _caps(value):
    if value is None:
        return CostCaps()
    if isinstance(value, CostCaps):
        return value
    return CostCaps.model_validate(value.model_dump() if hasattr(value, 'model_dump') else value)


def _cost(value):
    return value if isinstance(value, CostEstimate) else CostEstimate.model_validate(value)


def check_cost(estimate: CostEstimate | dict, kind: str, caps: CostCaps | None = None,
               *, whole_reel: bool = False) -> CostEstimate:
    estimate, caps = _cost(estimate), _caps(caps)
    if kind not in {'transition', 'effect', 'filter', 'look'}:
        raise ValueError('unsupported cost kind')
    cap = caps.reel_filter_ms if whole_reel else {
        'transition': caps.transition_ms, 'effect': caps.effect_ms, 'filter': caps.filter_ms, 'look': caps.filter_ms,
    }[kind]
    for source, value in [('estimated', estimate.est_ms_per_frame_1080), ('measured', estimate.measured_ms_per_frame_1080)]:
        if value is not None and value > cap:
            raise ValueError(f'{source} cost {value:.3f} ms/frame exceeds {cap:.3f} ms/frame cap')
    return estimate


def plan_cost(uses: Sequence[tuple[CostEstimate | dict, int]], *, reel_duration: float,
              width: int = 1080, height: int = 1920, caps: CostCaps | None = None) -> float:
    """Sum extra wall seconds using the larger estimate/measurement for each occupied span."""
    caps = _caps(caps)
    if type(reel_duration) not in (int, float) or not math.isfinite(reel_duration) or reel_duration <= 0:
        raise ValueError('reel duration must be finite and positive')
    if type(width) is not int or type(height) is not int or not 2 <= width <= 16384 or not 2 <= height <= 16384:
        raise ValueError('invalid reel dimensions')
    total = 0.0
    for estimate, frames in uses:
        estimate = _cost(estimate)
        if type(frames) is not int or frames < 0:
            raise ValueError('occupied frame count must be a nonnegative integer')
        per_frame = max(estimate.est_ms_per_frame_1080, estimate.measured_ms_per_frame_1080 or 0)
        total += per_frame * frames * (width * height / REFERENCE_PIXELS) / 1000
    if total > caps.reel_duration_multiplier * reel_duration:
        raise ValueError(f'extra reel cost {total:.3f}s exceeds {caps.reel_duration_multiplier:g}× duration budget')
    return total


sum_plan_cost = plan_cost


def _reference(name, context):
    """Trusted synthetic reference for every whitelist entry, including split/fan-in pairs."""
    choices = {
        'eq': {'brightness': .1}, 'colorbalance': {'rs': .1}, 'colorchannelmixer': {'rr': .9},
        'huesaturation': {'saturation': .1}, 'colortemperature': {'temperature': 5000},
        'exposure': {'exposure': .2}, 'hue': {'h': 10}, 'curves': {'r': [[0, 0], [.5, .4], [1, 1]]},
        'lutrgb': {'r': {'expr': 'val*.9'}}, 'lutyuv': {'y': {'expr': 'val*.9'}},
        'gblur': {'sigma': max(.1, context.width * .01)}, 'boxblur': {'radius': max(0, min(2, int(context.width * .03)))},
        'unsharp': {'radius': 1, 'amount': .5}, 'noise': {'strength': 10}, 'vignette': {'angle': .4},
        'chromashift': {'cbh': 1}, 'rgbashift': {'rh': 1}, 'lagfun': {'decay': .9},
        'tmix': {'frames': 3}, 'edgedetect': {'mode': 'colormix'}, 'negate': {}, 'hflip': {}, 'vflip': {},
        'transpose': {'dir': 'clock'}, 'rotate': {'angle': .1},
        'crop': {'w': context.width // 2, 'h': context.height // 2}, 'scale': {'flags': 'bilinear'},
        'split': {'outputs': 2}, 'blend': {'all_mode': 'screen'}, 'overlay': {},
        'geq': {'lum': {'expr': 'lum*.9'}}, 'xfade': {'transition': 'fade'},
        'drawbox': {'x': 0, 'y': 0, 'w': 30, 'h': 30, 'color': 'red'},
    }
    if name == 'transpose' and context.width != context.height:
        # Transpose's contract is square input. Calibration uses a square reference,
        # retaining the original pixel count by normalizing its measured dimensions.
        context = context.model_copy(update={'height': context.width})
    nodes = [{'id': 'n', 'filter': name, 'params': choices[name], 'in': ['in0']}]
    out, inputs = 'n', 1
    if name in {'crop', 'scale'}:
        nodes = [{'id': 'crop', 'filter': 'crop', 'params': choices['crop'], 'in': ['in0']},
                 {'id': 'scale', 'filter': 'scale', 'params': choices['scale'], 'in': ['crop']}]
        out = 'scale'
    elif name in {'split', 'blend', 'overlay'}:
        nodes = [{'id': 'split', 'filter': 'split', 'params': choices['split'], 'in': ['in0']},
                 {'id': 'join', 'filter': 'overlay' if name == 'overlay' else 'blend',
                  'params': choices['overlay' if name == 'overlay' else 'blend'], 'in': ['split:0', 'split:1']}]
        out = 'join'
    elif name == 'xfade':
        inputs = 2
        nodes[0]['in'] = ['in0', 'in1']
        context = context.model_copy(update={'kind': 'transition'})
    return {'engine': 'graph', 'inputs': inputs, 'frames': 'same', 'nodes': nodes, 'out': out}, context


def _benchmark(lines, context, count, timeout_s):
    args = ['ffmpeg', '-hide_banner', '-nostdin', '-v', 'info', '-benchmark', '-filter_complex_threads', '1']
    for _ in range(count):
        args += ['-f', 'lavfi', '-i', f'testsrc2=s={context.width}x{context.height}:r={context.fps}:d={context.duration}']
    prefixes = [f'[{i}:v]format=yuv444p[in{i}]' for i in range(count)]
    args += ['-filter_complex', ';'.join(prefixes + lines), '-map', '[out]', '-frames:v', str(context.frames),
             '-threads', '1', '-f', 'null', '-']
    result = subprocess.run(args, capture_output=True, timeout=timeout_s)
    if result.returncode:
        raise ValueError(f'calibration ffmpeg failed: {result.stderr.decode(errors="replace")[-1500:]}')
    match = re.search(rb'bench: utime=([0-9.]+)s stime=([0-9.]+)s rtime=([0-9.]+)s', result.stderr)
    if match is None:
        raise ValueError('ffmpeg did not report measured benchmark time')
    # rtime is reported by ffmpeg for processing, excluding process startup.
    return float(match[3]) * 1000 / context.frames


def calibrate(path: Path, *, filters: Sequence[str] | None = None, width=540, height=960,
              frames=30, fps=30, timeout_s=30) -> Calibration:
    """Render real references and atomically write measured coefficients to an explicit path."""
    if not isinstance(path, Path):
        path = Path(path)
    names = list(WHITELIST) if filters is None else list(filters)
    if not names or len(set(names)) != len(names) or set(names) - WHITELIST.keys():
        raise ValueError('calibration filters must be unique whitelist entries')
    if type(frames) is not int or not 2 <= frames <= 300 or not math.isfinite(timeout_s) or not 0 < timeout_s <= 600:
        raise ValueError('invalid calibration frame or timeout bounds')
    context = RenderContext(width=width, height=height, frames=frames, fps=fps)
    version = _ffmpeg_version()
    baseline = _benchmark(['[in0]null[out]'], context, 1, timeout_s)
    coefficients, references = {}, []
    for name in names:
        graph, render_context = _reference(name, context)
        labels = [f'in{i}' for i in range(graph['inputs'])]
        lines = compile_graph(graph, {}, render_context, labels, 'out', 'calfx')
        measured = _benchmark(lines, render_context, graph['inputs'], timeout_s)
        references.append({'filter': name, 'graph': graph, 'context': render_context.model_dump()})
        # Paired references conservatively include their helper nodes' cost.
        coefficients[name] = max(.001, measured - baseline) * REFERENCE_PIXELS / (render_context.width * render_context.height)
    result = Calibration(coefficients=coefficients, ffmpeg_version=version, machine=_machine_id(),
                         created_at=datetime.now(timezone.utc).isoformat(), width=width, height=height, frames=frames, fps=float(fps),
                         references_sha256=hashlib.sha256(json.dumps(references, sort_keys=True, separators=(',', ':')).encode()).hexdigest(),
                         baseline_ms_per_frame=baseline)
    path.parent.mkdir(parents=True, exist_ok=True)
    # NamedTemporaryFile avoids a predictable staging path and preserves any unrelated file.
    import os
    import tempfile
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, prefix='.fx-calibration-', delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(result.model_dump_json(indent=2) + '\n')
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return result


def load_calibration(path: Path) -> Calibration:
    from editz.assetlib.store import _read
    data = _read(Path(path), 100_000)
    return Calibration.model_validate_json(data)
