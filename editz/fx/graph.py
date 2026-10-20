"""Validated graph DSL compiled to runtime-owned ffmpeg labels and options."""
from __future__ import annotations

from collections import Counter
import hashlib
import math
import re
from typing import Any, Literal, Mapping

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .expr import IDENTIFIER, TIME_VARS, compile_expr, number, parse_expr
from .whitelist import LOOK_FILTERS, PALETTE, WHITELIST, Option

STRICT = ConfigDict(extra='forbid', strict=True, frozen=True, populate_by_name=True)
_LABEL = re.compile(r'[A-Za-z][A-Za-z0-9_]{0,63}\Z', re.ASCII)
_REF = re.compile(r'([A-Za-z][A-Za-z0-9_]{0,63})(?::([0-3]))?\Z', re.ASCII)
_HEX_COLOR = re.compile(r'#[0-9A-Fa-f]{6}(?:[0-9A-Fa-f]{2})?\Z', re.ASCII)
KINDS = {'effect', 'filter', 'transition', 'look'}


class RenderContext(BaseModel):
    """Trusted renderer facts. Asset payloads cannot override any of these values."""
    model_config = STRICT
    width: int = Field(ge=2, le=16384)
    height: int = Field(ge=2, le=16384)
    fps: float = Field(gt=0, le=240, allow_inf_nan=False)
    duration: float | None = Field(default=None, gt=0, le=1000000, allow_inf_nan=False)
    frames: int | None = Field(default=None, ge=1, le=1000000)
    kind: Literal['effect', 'filter', 'transition', 'look'] = 'effect'
    seed: int = Field(default=0, ge=0, le=2147483647)
    beat_phase: float = Field(default=0, ge=0, le=1000000, allow_inf_nan=False)
    beat_period: float = Field(default=.5, gt=0, le=1000000, allow_inf_nan=False)
    downbeat: float = Field(default=0, ge=0, le=1, allow_inf_nan=False)
    palette: tuple[str, ...] = PALETTE
    pixel_format: Literal['yuv420p', 'yuv422p', 'yuv444p', 'gbrp', 'rgb24', 'rgba', 'gray', 'yuv420p10le', 'yuv444p10le'] | None = None

    @model_validator(mode='after')
    def complete_time(self):
        if self.duration is None and self.frames is None:
            raise ValueError('frames or duration is required')
        if self.frames is None:
            object.__setattr__(self, 'frames', max(1, round(self.duration * self.fps)))
        if self.duration is not None and abs(self.duration * self.fps - self.frames) > .51:
            raise ValueError('duration and frames disagree')
        duration = self.frames / self.fps
        if not math.isfinite(duration) or duration > 1000000:
            raise ValueError('derived duration exceeds runtime bounds')
        object.__setattr__(self, 'duration', duration)
        if any(color not in PALETTE and not _HEX_COLOR.fullmatch(color) for color in self.palette):
            raise ValueError('palette must contain named palette colors or hex RGB/RGBA')
        return self


class Node(BaseModel):
    model_config = STRICT
    id: str = Field(min_length=1, max_length=64, pattern=r'^[A-Za-z][A-Za-z0-9_]*$')
    filter: str = Field(min_length=1, max_length=32)
    params: dict[str, Any] = Field(default_factory=dict, max_length=24)
    inputs: list[str] = Field(alias='in', min_length=1, max_length=2)


class Graph(BaseModel):
    model_config = STRICT
    engine: Literal['graph']
    base: Literal['whip'] | None = Field(
        default=None, description="Transition-only native spherical whip. Graph inputs are the swept, blurred "
        "outgoing/incoming halves padded to the transition span. Camera poses remain native. Use a reference "
        "preview; on=reel requires a trusted spherical context and is currently unavailable.")
    inputs: Literal[1, 2]
    frames: Literal['same']
    nodes: list[Node] = Field(min_length=1, max_length=24)
    out: str = Field(min_length=1, max_length=66)

    @field_validator('inputs', mode='before')
    @classmethod
    def integer_input_count(cls, value):
        if type(value) is not int:
            raise ValueError('inputs must be a literal integer')
        return value


def _finite(value):
    number(value)
    return value


def _spec_dict(value):
    return value.model_dump() if hasattr(value, 'model_dump') else value


def _bounds(option: Option, context: RenderContext | None):
    lo, hi = option.minimum, option.maximum
    if option.min_scale:
        lo = lo * getattr(context, option.min_scale) if context else None
    if option.max_scale:
        hi = hi * getattr(context, option.max_scale) if context else None
    return lo, hi


def _numeric(value, option, context):
    value = _finite(value)
    lo, hi = _bounds(option, context)
    if (lo is not None and value < lo) or (hi is not None and value > hi):
        raise ValueError(f'value {value} outside bounds {lo}..{hi}')
    if option.integer and int(value) != value:
        raise ValueError('option requires an integer')
    return value


def _value(value, option, *, specs, kind, params=None, context=None):
    """Validate typed values, resolving refs only after runtime scale is known."""
    if isinstance(value, dict):
        if set(value) == {'expr'}:
            if option.expr is None or not isinstance(value['expr'], str):
                raise ValueError('option does not accept expressions')
            expression = parse_expr(value['expr'], option.expr, specs, kind)
            for name in expression.variables & (specs or {}).keys():
                specification = _spec_dict(specs[name])
                default = specification.get('default') if isinstance(specification, dict) else specification
                _finite(default)
            if option.expr == 'geq' and expression.node_count > 120:
                raise ValueError('geq exceeds 120 expression nodes')
            return value
        if set(value) not in ({'param'}, {'param', 'scale'}):
            raise ValueError('expected typed parameter reference or expression')
        name = value['param']
        if not isinstance(name, str) or not IDENTIFIER.fullmatch(name):
            raise ValueError('invalid parameter name')
        if specs is not None and name not in specs:
            raise ValueError(f'unknown parameter {name}')
        scale = value.get('scale')
        if scale is not None and scale not in {'width', 'height', 'fps', 'beat'}:
            raise ValueError('invalid parameter scale')
        if scale is not None and option.shape != 'number':
            raise ValueError('only numeric parameters can be scaled')
        if params is None:
            if specs is not None:
                spec = _spec_dict(specs[name])
                if not isinstance(spec, dict):
                    raise ValueError('invalid parameter specification')
                for key in ('default', 'min', 'max'):
                    if spec.get(key) is None:
                        continue
                    if scale is None:
                        _value(spec[key], option, specs=None, kind=kind)
                    else:
                        numeric = _finite(spec[key])
                        if ((option.min_scale == scale and numeric < option.minimum)
                                or (option.max_scale == scale and numeric > option.maximum)):
                            raise ValueError('scaled parameter outside relative option bounds')
                for choice in spec.get('choices', []):
                    _value(choice, option, specs=None, kind=kind)
            return value
        if name not in params:
            raise ValueError(f'missing parameter {name}')
        resolved = params[name]
        if type(resolved) not in (int, float, str, bool):
            raise ValueError('runtime parameter must be a scalar literal')
        if scale:
            multiplier = context.beat_period if scale == 'beat' else getattr(context, scale)
            resolved = _finite(resolved) * multiplier
        return _value(resolved, option, specs=None, kind=kind, context=context)
    if option.shape == 'enum':
        if not isinstance(value, str) or value not in option.choices:
            raise ValueError('value is not an allowed enum')
    elif option.shape == 'color':
        if not isinstance(value, str) or (value not in PALETTE and not _HEX_COLOR.fullmatch(value)):
            raise ValueError('invalid palette color')
        if context is not None and value not in context.palette:
            raise ValueError('color is not in runtime palette')
    elif option.shape == 'points':
        if not isinstance(value, list) or not 2 <= len(value) <= 8:
            raise ValueError('curves require 2..8 points')
        previous = -1
        for point in value:
            if not isinstance(point, list) or len(point) != 2:
                raise ValueError('curve point must be [x,y]')
            x, y = map(_finite, point)
            if not 0 <= x <= 1 or not 0 <= y <= 1 or x <= previous:
                raise ValueError('curve points must increase in x within 0..1')
            previous = x
    elif option.shape == 'weights':
        if not isinstance(value, list) or not 2 <= len(value) <= 8:
            raise ValueError('tmix accepts 2..8 weights')
        if any(_finite(weight) < 0 for weight in value) or sum(value) <= 0:
            raise ValueError('tmix weights must be nonnegative with a positive sum')
    else:
        _numeric(value, option, context)
    return value


def _reference(reference: str, nodes: Mapping[str, Node], inputs: int):
    if not isinstance(reference, str) or not (match := _REF.fullmatch(reference)):
        raise ValueError('invalid graph reference')
    name, pad_text = match.groups()
    if name.startswith('in') and name[2:].isdigit():
        if pad_text is not None or int(name[2:]) >= inputs or name != f'in{int(name[2:])}':
            raise ValueError('invalid input reference')
        return name
    if name not in nodes:
        raise ValueError('unknown graph reference')
    source = nodes[name]
    if source.filter == 'split':
        count = source.params['outputs']
        if pad_text is None or int(pad_text) >= count:
            raise ValueError('split needs an explicit valid output pad')
        return f'{name}:{int(pad_text)}'
    if pad_text is not None:
        raise ValueError('only split has numbered pads')
    return name


def validate_graph(payload: dict | Graph, kind: str = 'effect', param_specs=None) -> Graph:
    if kind not in KINDS:
        raise ValueError('unsupported graph kind')
    graph = Graph.model_validate(payload.model_dump(by_alias=True) if isinstance(payload, Graph) else payload)
    if graph.base is not None and kind != 'transition':
        raise ValueError('a native graph base is allowed only for transitions')
    if graph.inputs != (2 if kind == 'transition' else 1):
        raise ValueError('graph has the wrong number of inputs for its kind')
    nodes = {node.id: node for node in graph.nodes}
    if len(nodes) != len(graph.nodes) or any(re.fullmatch(r'in\d+', name) for name in nodes):
        raise ValueError('duplicate or reserved node id')
    for node in graph.nodes:
        if node.filter not in WHITELIST or (kind == 'look' and node.filter not in LOOK_FILTERS):
            raise ValueError(f'filter {node.filter} is not allowed')
        rule = WHITELIST[node.filter]
        if set(node.params) - rule.options.keys():
            raise ValueError(f'unknown or runtime-owned options for {node.filter}')
        if len(node.inputs) != rule.inputs:
            raise ValueError('wrong filter input arity')
        if node.filter == 'noise' and kind in {'filter', 'look'}:
            raise ValueError('temporal noise is not allowed for stateless filters or looks')
        if node.filter in {'tmix', 'lagfun'} and kind != 'effect':
            raise ValueError('temporal filters are allowed for effects only')
        if node.filter == 'xfade' and kind != 'transition':
            raise ValueError('xfade is allowed only for transitions')
        for key, option in rule.options.items():
            if option.required and key not in node.params:
                raise ValueError(f'missing {node.filter}.{key}')
        for key, value in node.params.items():
            _value(value, rule.options[key], specs=param_specs, kind=kind)
        if node.filter == 'split' and type(node.params.get('outputs')) is not int:
            raise ValueError('split outputs must be a literal integer')
        if node.filter == 'xfade':
            if (node.params.get('transition', 'fade') == 'custom') != ('expr' in node.params):
                raise ValueError('custom xfade requires expr and built-in xfade forbids it')
        if node.filter == 'geq':
            expressions = [parse_expr(value['expr'], 'geq', param_specs, kind)
                           for value in node.params.values() if isinstance(value, dict) and 'expr' in value]
            total_nodes = sum(expression.node_count for expression in expressions) + len(node.params) - len(expressions)
            if total_nodes > 120:
                raise ValueError('geq exceeds 120 total expression nodes')
            channels = node.params.keys()
            if not channels or (set(channels) & {'r', 'g', 'b'} and set(channels) & {'lum', 'cb', 'cr'}):
                raise ValueError('geq needs exactly one color model')
            if set(channels) & {'cb', 'cr'} and 'lum' not in channels:
                raise ValueError('geq chroma needs lum')
            incompatible_samplers = {'lum'} if set(channels) & {'r', 'g', 'b'} else {'r', 'g', 'b'}
            if any(expression.variables & incompatible_samplers for expression in expressions):
                raise ValueError('geq sampler does not match the selected color model')
    consumed = Counter()
    for node in graph.nodes:
        consumed.update(_reference(ref, nodes, graph.inputs) for ref in node.inputs)
    output = _reference(graph.out, nodes, graph.inputs)
    consumed[output] += 1
    expected = {f'in{i}' for i in range(graph.inputs)}
    for node in graph.nodes:
        expected.update({f'{node.id}:{i}' for i in range(node.params['outputs'])} if node.filter == 'split' else {node.id})
    if set(consumed) != expected or any(count != 1 for count in consumed.values()):
        raise ValueError('every input/output pad must be consumed exactly once; use split for fan-out')
    ordered, visited, visiting = [], set(), set()

    def visit(name):
        name = name.split(':')[0]
        if name not in nodes or name in visited:
            return
        if name in visiting:
            raise ValueError('graph must be acyclic')
        visiting.add(name)
        for ref in nodes[name].inputs:
            visit(ref)
        visiting.remove(name)
        visited.add(name)
        ordered.append(nodes[name])

    visit(graph.out)
    if visited != set(nodes):
        raise ValueError('every graph node must reach the output')
    consumers = {ref: node for node in graph.nodes for ref in node.inputs}
    for node in graph.nodes:
        if node.filter == 'crop' and (node.id not in consumers or consumers[node.id].filter != 'scale'):
            raise ValueError('crop must be immediately paired with scale to restore input size')
        if node.filter == 'scale' and nodes.get(node.inputs[0], None) is None:
            raise ValueError('scale must immediately follow crop')
        if node.filter == 'scale' and nodes[node.inputs[0]].filter != 'crop':
            raise ValueError('scale must immediately follow crop')
    return graph.model_copy(update={'nodes': ordered})


def _serialize(value, option: Option, params, context):
    if isinstance(value, dict):
        emitted = compile_expr(value['expr'], params, context, option.expr)
        lo, hi = _bounds(option, context)
        if lo is not None and hi is not None:
            emitted = f'clip({emitted},{number(lo)},{number(hi)})'
        return f"'{emitted}'"
    if option.shape in {'enum', 'color'}:
        return value
    if option.shape == 'points':
        return "'" + ' '.join(f'{number(x)}/{number(y)}' for x, y in value) + "'"
    if option.shape == 'weights':
        return "'" + ' '.join(number(v) for v in value) + "'"
    return number(value)


def compile_graph(payload: dict | Graph, params: dict, context: RenderContext,
                  input_labels: list[str], output_label: str, namespace: str) -> list[str]:
    """Return safe filtergraph lines; join with ';' and pass argv directly to ffmpeg."""
    if not isinstance(context, RenderContext):
        raise ValueError('context must be a runtime RenderContext')
    if any(not isinstance(label, str) or not _LABEL.fullmatch(label) for label in [*input_labels, output_label, namespace]):
        raise ValueError('invalid runtime label or namespace')
    if len(namespace) > 48 or len(set(input_labels + [output_label])) != len(input_labels) + 1:
        raise ValueError('runtime labels must be unique and namespace at most 48 characters')
    graph = validate_graph(payload, context.kind, {key: {'default': value} for key, value in params.items()})
    if len(input_labels) != graph.inputs:
        raise ValueError('runtime input label count does not match graph')
    labels = {f'in{i}': label for i, label in enumerate(input_labels)}
    for i, node in enumerate(graph.nodes):
        pads = range(node.params['outputs']) if node.filter == 'split' else (None,)
        for pad in pads:
            ref = node.id if pad is None else f'{node.id}:{pad}'
            labels[ref] = output_label if ref == graph.out else f'{namespace}_{i}' + (f'_{pad}' if pad is not None else '')
    if len(set(labels.values())) != len(labels):
        raise ValueError('generated namespace collides with runtime labels')
    lines = []
    for node in graph.nodes:
        rule = WHITELIST[node.filter]
        values = {key: _value(value, rule.options[key], specs=params, kind=context.kind, params=params, context=context)
                  for key, value in node.params.items()}
        if node.filter == 'transpose' and context.width != context.height:
            raise ValueError('transpose requires square input')
        if node.filter == 'tmix' and 'weights' in values and len(values['weights']) != values.get('frames', 3):
            raise ValueError('tmix weights must match frames')
        options = {key: _serialize(value, rule.options[key], params, context) for key, value in sorted(values.items())}
        name = node.filter
        if name in {'eq', 'vignette'}:
            options['eval'] = 'frame'
        if name == 'noise':
            strength = options.pop('strength', '0')
            options.pop('flags', None)
            # Same seed derivation as effects.seed_for, without importing the composition subsystem.
            seed = int(hashlib.sha256(str(context.seed).encode()).hexdigest()[:8], 16) % 2147483647
            options = {'c0s': strength, 'c0f': 't+u', 'all_seed': str(seed)}
        if name == 'boxblur':
            radius = int(values.get('radius', min(2, int(context.width * .03))))
            options = {'luma_radius': str(radius), 'luma_power': options.get('power', '2'), 'chroma_radius': '0'}
        if name == 'unsharp':
            radius = int(values.get('radius', min(2, int(context.width * .03))))
            if not 1 <= radius <= 11:
                raise ValueError('unsharp radius must be 1..11 for ffmpeg matrix bounds')
            options = {'luma_msize_x': str(radius * 2 + 1), 'luma_msize_y': str(radius * 2 + 1),
                       'luma_amount': options.get('amount', '1')}
        if name == 'rotate':
            options.update(ow=str(context.width), oh=str(context.height))
        if name == 'scale':
            options = {'w': str(context.width), 'h': str(context.height), **options}
        if name == 'crop':
            options['exact'] = '1'
        if name in {'blend', 'overlay'}:
            options.update(shortest='1', repeatlast='0')
        if name == 'overlay':
            options.update(eval='frame', format='auto')
        if name == 'xfade':
            options.update(duration=number(max(1, context.frames - 1) / context.fps), offset='0')
        if name == 'geq':
            rgb = bool(set(values) & {'r', 'g', 'b'})
            for channel in ('r', 'g', 'b') if rgb else ('lum', 'cb', 'cr'):
                options.setdefault(channel, f"'{channel}(X,Y)'")
        expression = name + ('=' + ':'.join(f'{key}={value}' for key, value in options.items()) if options else '')
        if name == 'xfade':
            expression += f',trim=end_frame={context.frames}'
        if node.id == graph.out and context.pixel_format:
            expression += f',format={context.pixel_format}'
        outputs = [labels[f'{node.id}:{i}'] for i in range(node.params['outputs'])] if name == 'split' else [labels[node.id]]
        lines.append(''.join(f'[{labels[ref]}]' for ref in node.inputs) + expression + ''.join(f'[{ref}]' for ref in outputs))
    return lines
