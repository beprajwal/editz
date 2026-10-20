"""Real lavfi probes. A changed xfade P convention must fail loudly here."""
import random
import hashlib
import shutil
import subprocess

import pytest

from editz.fx.expr import compile_xfade, parse_expr
from editz.fx.graph import RenderContext, compile_graph
from editz.fx.whitelist import WHITELIST

pytestmark = pytest.mark.skipif(shutil.which('ffmpeg') is None, reason='ffmpeg is required for lavfi probes')


def one(name, params):
    return {'engine': 'graph', 'inputs': 1, 'frames': 'same', 'nodes': [
        {'id': 'node', 'filter': name, 'params': params, 'in': ['in0']}], 'out': 'node'}


def render(payload, *, params=None, seed=5, transition=False, rgb=False):
    size, frames, fps = 100, 10, 10
    context = RenderContext(width=size, height=size, fps=fps, frames=frames,
                            seed=seed, kind='transition' if transition else 'effect', pixel_format='yuv420p')
    count = 2 if transition else 1
    labels = [f'r{i}' for i in range(count)]
    lines = compile_graph(payload, params or {}, context, labels, 'out', 'testfx')
    args = ['ffmpeg', '-v', 'error', '-filter_complex_threads', '1']
    for i in range(count):
        source = f'color=c={"black" if i == 0 else "white"}:s={size}x{size}:r={fps}:d=1' if transition else f'testsrc2=s={size}x{size}:r={fps}:d=1'
        args += ['-f', 'lavfi', '-i', source]
    prefix = [f'[{i}:v]format=yuv444p[{label}]' for i, label in enumerate(labels)]
    args += ['-filter_complex', ';'.join(prefix + lines), '-map', '[out]', '-threads', '1', '-pix_fmt', 'rgb24', '-f', 'rawvideo', '-']
    result = subprocess.run(args, capture_output=True, timeout=20)
    assert result.returncode == 0, result.stderr.decode() + '\n' + '\n'.join(lines)
    assert len(result.stdout) == size * size * 3 * frames, f'frame invariant failed for {lines}'
    return result.stdout


CASES = [
    ('eq', {'brightness': {'expr': '0.1*sin(t)'}}),
    ('colorbalance', {'rs': .2}), ('colorchannelmixer', {'rr': .8}),
    ('huesaturation', {'hue': 15, 'saturation': .2}), ('colortemperature', {'temperature': 5000}),
    ('exposure', {'exposure': .2}), ('hue', {'h': {'expr': 't*30'}, 's': 1.1}),
    ('curves', {'r': [[0, 0], [.5, .4], [1, 1]]}),
    ('lutrgb', {'r': {'expr': 'val*.9'}}), ('lutyuv', {'y': {'expr': 'val*.9'}}),
    ('gblur', {'sigma': 1, 'steps': 2}), ('boxblur', {'radius': 2, 'power': 2}),
    ('unsharp', {'radius': 2, 'amount': .5}), ('noise', {'strength': 15}),
    ('vignette', {'angle': {'expr': '.4+.1*sin(t)'}}), ('chromashift', {'cbh': 1}),
    ('rgbashift', {'rh': 1}), ('lagfun', {'decay': .9}), ('tmix', {'frames': 3, 'weights': [1, 2, 1]}),
    ('edgedetect', {'mode': 'colormix'}), ('negate', {}), ('hflip', {}), ('vflip', {}),
    ('transpose', {'dir': 'clock'}), ('rotate', {'angle': {'expr': '.1*sin(t)'}, 'fillcolor': 'black'}),
    ('drawbox', {'x': 10, 'y': 10, 'w': {'expr': '25+25'}, 'h': 50, 'color': 'red'}),
    ('geq', {'lum': {'expr': 'lum*.9'}}), ('geq', {'r': {'expr': 'r*.9'}, 'g': {'expr': 'g'}, 'b': {'expr': 'b'}}),
]


@pytest.mark.parametrize('name,params', CASES)
def test_whitelist_filters_render_with_invariant_dimensions_and_frames(name, params):
    render(one(name, params))


def test_remaining_filter_families_render():
    graph = one('crop', {'w': {'expr': '75'}, 'h': 75})
    graph['nodes'].append({'id': 'scale', 'filter': 'scale', 'params': {'flags': 'bilinear'}, 'in': ['node']})
    graph['out'] = 'scale'
    render(graph)
    for combiner in ('overlay', 'blend'):
        graph = one('split', {'outputs': 2})
        graph['nodes'].append({'id': 'combine', 'filter': combiner, 'params': {}, 'in': ['node:0', 'node:1']})
        graph['out'] = 'combine'
        render(graph)


def test_xfade_progress_convention_and_endpoint_probe():
    graph = one('xfade', {'transition': 'custom', 'expr': {'expr': 'A*(1-p)+B*p'}})
    graph['inputs'] = 2
    graph['nodes'][0]['in'] = ['in0', 'in1']
    data = render(graph, transition=True)
    frame = 100 * 100 * 3
    assert max(data[:frame]) <= 1, 'p=0 must be outgoing A (black)'
    assert min(data[-frame:]) >= 253, 'p=1 must be incoming B (white), within 2 levels of rounding'
    means = [sum(data[i:i+frame]) / frame for i in range(0, len(data), frame)]
    assert means == sorted(means)
    graph['nodes'][0]['params'] = {'transition': 'fade'}
    builtin = render(graph, transition=True)
    assert max(builtin[:frame]) <= 1 and min(builtin[-frame:]) >= 253


@pytest.mark.parametrize('name,params', [
    ('noise', {'strength': 15}),
    ('eq', {'brightness': {'expr': 'random(0)*.1'}}),
])
def test_seeded_noise_and_random_are_deterministic(name, params):
    graph = one(name, params)
    digests = [hashlib.sha256(render(graph, seed=seed)).hexdigest() for seed in (10, 10, 11)]
    assert digests[0] == digests[1]
    assert digests[0] != digests[2]


def test_seeded_valid_expression_generator_roundtrips_and_renders():
    rng = random.Random(171)
    for _ in range(8):
        expression = f'({rng.uniform(-.2,.2):.6f}+sin(t*{rng.randint(1,10)}))*.1'
        parsed = parse_expr(expression)
        assert parse_expr(parsed.canonical).canonical == parsed.canonical
        render(one('eq', {'brightness': {'expr': expression}}))


def test_probe_matrix_covers_every_filter():
    covered = {name for name, _ in CASES} | {'crop', 'scale', 'split', 'overlay', 'blend', 'xfade'}
    assert covered == set(WHITELIST)
