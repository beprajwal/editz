from copy import deepcopy
import math
import pytest
from editz.fx.graph import RenderContext, compile_graph, validate_graph


def single(name='eq', params=None):
    return {'engine': 'graph', 'inputs': 1, 'frames': 'same', 'nodes': [
        {'id': 'private', 'filter': name, 'params': params or {}, 'in': ['in0']}], 'out': 'private'}


def ctx(**kwargs):
    return RenderContext(**({'width': 100, 'height': 100, 'fps': 10, 'frames': 10} | kwargs))


def compile(payload, params=None, **kwargs):
    return compile_graph(payload, params or {}, ctx(**kwargs), ['r0'], 'c0', 'fx0')


def glow():
    return {'engine': 'graph', 'inputs': 1, 'frames': 'same', 'nodes': [
        {'id': 's', 'filter': 'split', 'params': {'outputs': 2}, 'in': ['in0']},
        {'id': 'b', 'filter': 'gblur', 'params': {'sigma': {'param': 'glow_px', 'scale': 'width'}}, 'in': ['s:1']},
        {'id': 'm', 'filter': 'blend', 'params': {'all_mode': 'screen', 'all_opacity': {'param': 'strength'}}, 'in': ['s:0', 'b']}
    ], 'out': 'm'}


def test_generated_labels_and_frame_eval():
    assert compile(single(params={'brightness': .1})) == ['[r0]eq=brightness=0.1:eval=frame[c0]']
    lines = compile(glow(), {'glow_px': .01, 'strength': .5})
    assert lines[0] == '[r0]split=outputs=2[fx0_0_0][fx0_0_1]'
    assert '[fx0_0_1]gblur=sigma=1' in lines[1]
    assert 'private' not in ''.join(lines)
    assert 'all_opacity=0.5' in lines[-1]


def test_topological_order_independent_of_declaration():
    payload = glow()
    payload['nodes'].reverse()
    assert compile(payload, {'glow_px': .01, 'strength': .5}) == compile(glow(), {'glow_px': .01, 'strength': .5})


def test_runtime_context_derives_frames_and_duration():
    assert RenderContext(width=100, height=100, fps=10, duration=1).frames == 10
    assert ctx().duration == 1
    with pytest.raises(ValueError):
        ctx(duration=2)


def test_parameter_bounds_are_rechecked_after_scaling():
    with pytest.raises(ValueError, match='bounds'):
        compile(single('gblur', {'sigma': {'param': 'v', 'scale': 'width'}}), {'v': .06})
    assert compile(single('gblur', {'sigma': {'param': 'v', 'scale': 'width'}}), {'v': .05})
    with pytest.raises(ValueError):
        compile(single('eq', {'brightness': {'param': 'v'}}), {'v': math.inf})


def test_expression_bounds_are_enforced_in_generated_expression():
    result = compile(single('eq', {'brightness': {'expr': 't*100'}}))[0]
    assert 'clip((t*100),-0.5,0.5)' in result


def test_curves_strict_points_and_seed_injection():
    assert "curves=r='0/0 0.5/0.4 1/1'" in compile(single('curves', {'r': [[0, 0], [.5, .4], [1, 1]]}))[0]
    first = compile(single('noise', {'strength': 10}), seed=12)
    assert first == compile(single('noise', {'strength': 10}), seed=12)
    assert first != compile(single('noise', {'strength': 10}), seed=13)
    assert 'all_seed=' in first[0] and 'c0f=t+u' in first[0]


def test_crop_must_restore_size_and_transpose_needs_square():
    payload = single('crop', {'w': 50, 'h': 50})
    with pytest.raises(ValueError):
        compile(payload)
    payload['nodes'].append({'id': 'restore', 'filter': 'scale', 'params': {'flags': 'bilinear'}, 'in': ['private']})
    payload['out'] = 'restore'
    assert 'scale=w=100:h=100:flags=bilinear' in compile(payload)[-1]
    assert compile(single('transpose', {'dir': 'clock'}))
    with pytest.raises(ValueError, match='square'):
        compile(single('transpose'), height=80)


def test_transition_owns_duration_and_frame_count():
    payload = single('xfade', {'transition': 'custom', 'expr': {'expr': 'A*(1-p)+B*p'}})
    payload['inputs'] = 2
    payload['nodes'][0]['in'] = ['in0', 'in1']
    lines = compile_graph(payload, {}, ctx(kind='transition'), ['r0', 'r1'], 'c0', 'fx0')
    assert 'duration=0.9:offset=0' in lines[0]
    assert '(1-P)' in lines[0]
    assert 'trim=end_frame=10' in lines[0]


def test_geq_rejects_mixed_colour_models():
    with pytest.raises(ValueError):
        compile(single('geq', {'r': {'expr': 'r'}, 'lum': {'expr': 'lum'}}))


def test_param_specs_used_at_g0():
    with pytest.raises(ValueError, match='parameter'):
        validate_graph(single('eq', {'brightness': {'param': 'missing'}}), param_specs={})
    assert validate_graph(single('eq', {'brightness': {'param': 'v'}}), param_specs={'v': {'type': 'float', 'default': .2, 'min': 0, 'max': .4}})


def test_context_revalidates_derived_duration():
    with pytest.raises(ValueError):
        RenderContext(width=100, height=100, fps=1e-12, frames=10)
