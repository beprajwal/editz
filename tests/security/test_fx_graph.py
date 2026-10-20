from copy import deepcopy
import pytest
from editz.fx.graph import RenderContext, compile_graph, validate_graph


def graph(name='eq', params=None):
    return {'engine': 'graph', 'inputs': 1, 'frames': 'same', 'nodes': [
        {'id': 'a', 'filter': name, 'params': params or {}, 'in': ['in0']}], 'out': 'a'}


@pytest.mark.parametrize('name', ['movie', 'amovie', 'sendcmd', 'asendcmd', 'zmq', 'azmq', 'ladspa', 'lv2',
    'frei0r', 'lut3d', 'haldclut', 'lut1d', 'subtitles', 'ass', 'drawtext', 'ocr', 'dnn_processing', 'vmaf',
    'libvmaf', 'signature', 'metadata', 'testsrc', 'color', 'nullsrc', 'select', 'streamselect', 'concat',
    'trim', 'setpts', 'framerate', 'minterpolate', 'fps', 'loop', "eq;movie=x", 'null'])
def test_filter_allowlist(name):
    with pytest.raises(ValueError):
        validate_graph(graph(name))


@pytest.mark.parametrize('option', ['filename', 'file', 'script', 'model', 'enable', 'eval', 'all_seed', 'ow'])
def test_unknown_and_runtime_owned_options(option):
    with pytest.raises(ValueError):
        validate_graph(graph(params={option: 'bad'}))


@pytest.mark.parametrize('value', ["screen;movie=x", 'screen,negate', '[v]', "screen'", '../x'])
def test_enum_injections(value):
    payload = graph('transpose', {'dir': value})
    with pytest.raises(ValueError):
        validate_graph(payload)


@pytest.mark.parametrize('changes', [
    {'frames': 'more'}, {'inputs': 2}, {'file': 'x'}, {'nodes': []},
])
def test_top_level_contract(changes):
    with pytest.raises(ValueError):
        validate_graph(graph() | changes)


def test_cycles_unreachable_duplicates_and_unconsumed_split():
    p = graph()
    p['nodes'][0]['in'] = ['a']
    with pytest.raises(ValueError):
        validate_graph(p)
    p = graph()
    p['nodes'].append({'id': 'unused', 'filter': 'hflip', 'params': {}, 'in': ['in0']})
    with pytest.raises(ValueError):
        validate_graph(p)
    p = graph('split', {'outputs': 2})
    p['out'] = 'a:0'
    with pytest.raises(ValueError):
        validate_graph(p)
    p = graph('blend', {'all_mode': 'screen'})
    p['nodes'][0]['in'] = ['in0', 'in0']
    with pytest.raises(ValueError):
        validate_graph(p)


@pytest.mark.parametrize('name,params', [
    ('eq', {'brightness': .6}), ('gblur', {'steps': 5}), ('noise', {'strength': 41}),
    ('lagfun', {'decay': 1}), ('tmix', {'frames': 9}), ('tmix', {'weights': [1]*9}),
    ('curves', {'r': [[.5, .1], [.4, .2]]}), ('curves', {'r': '0/0 1/1'}),
    ('split', {'outputs': 5}), ('rotate', {'angle': 4}), ('eq', {'gamma': {'expr': 'time(0)'}}),
    ('gblur', {'sigma': {'expr': 't'}}), ('eq', {'brightness': {'param': 'v', 'bad': 1}}),
])
def test_param_shape_and_bounds(name, params):
    with pytest.raises(ValueError):
        validate_graph(graph(name, params))


@pytest.mark.parametrize('name', ['tmix', 'lagfun'])
def test_temporal_filters_rejected_for_filter_kind(name):
    with pytest.raises(ValueError):
        validate_graph(graph(name), kind='filter')


@pytest.mark.parametrize('label', ["r0];movie=x[v", '0:v', 'bad-name', '[r0]', '../x', 'x'*65])
def test_runtime_label_boundary(label):
    context = RenderContext(width=100, height=100, fps=10, frames=10)
    with pytest.raises(ValueError):
        compile_graph(graph(), {}, context, [label], 'c0', 'fx0')


def test_agent_ids_never_enter_generated_labels():
    p = graph()
    p['nodes'][0]['id'] = 'movie'
    p['out'] = 'movie'
    context = RenderContext(width=100, height=100, fps=10, frames=10)
    assert 'movie' not in ''.join(compile_graph(p, {}, context, ['r0'], 'c0', 'fx0'))


def test_geq_total_nodes_bounded_across_channels():
    expr = '+'.join(['lum'] * 21)
    with pytest.raises(ValueError, match='120'):
        validate_graph(graph('geq', {channel: {'expr': expr} for channel in ('lum', 'cb', 'cr')}))


def test_input_arity_boolean_is_not_an_integer():
    payload = graph()
    payload['inputs'] = True
    with pytest.raises(ValueError):
        validate_graph(payload)


def test_runtime_references_cannot_contain_other_typed_values():
    context = RenderContext(width=100, height=100, fps=10, frames=10)
    with pytest.raises(ValueError):
        compile_graph(graph('eq', {'brightness': {'param': 'gain'}}),
                      {'gain': {'expr': 'time(0)'}}, context, ['r0'], 'c0', 'fx0')


def test_scale_references_have_same_numeric_bounds_when_scaled_to_frames():
    context = RenderContext(width=100, height=100, fps=10, frames=10)
    with pytest.raises(ValueError):
        compile_graph(graph('tmix', {'frames': {'param': 'f', 'scale': 'fps'}}),
                      {'f': 1}, context, ['r0'], 'c0', 'fx0')


def test_param_spec_corners_must_obey_unscaled_bounds():
    with pytest.raises(ValueError, match='bounds'):
        validate_graph(graph('eq', {'brightness': {'param': 'gain'}}),
                       param_specs={'gain': {'type': 'number', 'default': .1, 'min': 0, 'max': .9}})


def test_enum_parameter_cannot_hide_forbidden_choice_in_manifest():
    with pytest.raises(ValueError, match='enum'):
        validate_graph(graph('transpose', {'dir': {'param': 'direction'}}),
                       param_specs={'direction': {'default': 'clock', 'choices': ['clock', 'clock;movie=x']}})


def test_scaled_width_parameter_range_rejected_at_g0_when_bound_known():
    with pytest.raises(ValueError, match='bounds'):
        validate_graph(graph('gblur', {'sigma': {'param': 'sigma', 'scale': 'width'}}),
                       param_specs={'sigma': {'type': 'number', 'default': .01, 'min': .01, 'max': .06}})


def test_expression_parameters_must_be_numeric_at_g0():
    with pytest.raises(ValueError):
        validate_graph(graph('eq', {'brightness': {'expr': 'gain*t'}}),
                       param_specs={'gain': {'type': 'text', 'default': '0.1'}})


@pytest.mark.parametrize('kind', ['filter', 'look'])
def test_stateless_graphs_reject_stateful_brightness(kind):
    with pytest.raises(ValueError, match='not allowed'):
        validate_graph(graph('eq', {'brightness': {'expr': 'st(0,ld(0)+0.01)'}}), kind=kind)


@pytest.mark.parametrize('kind', ['filter', 'look'])
def test_stateless_graphs_reject_temporal_noise(kind):
    with pytest.raises(ValueError):
        validate_graph(graph('noise', {'strength': 10}), kind=kind)


@pytest.mark.parametrize('params', [
    {'lum': {'expr': 'r'}},
    {'lum': {'expr': 'lum'}, 'cb': {'expr': 'g'}},
    {'lum': {'expr': 'clip(b,0,255)'}},
    {'r': {'expr': 'lum'}},
    {'r': {'expr': 'r'}, 'g': {'expr': 'max(lum,0)'}},
])
def test_geq_rejects_samplers_from_other_color_model(params):
    with pytest.raises(ValueError, match='sampler.*color model'):
        validate_graph(graph('geq', params))
