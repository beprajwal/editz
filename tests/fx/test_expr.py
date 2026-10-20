import pytest

from editz.fx.expr import parse_expr, compile_xfade, compile_expr


def context(**kwargs):
    from editz.fx.graph import RenderContext
    return RenderContext(width=1920, height=1080, fps=30, frames=30, **kwargs)


def test_roundtrip_and_weight():
    expr = parse_expr(' sin(t) + 2^3 ')
    assert parse_expr(expr.canonical).canonical == expr.canonical
    assert expr.node_count == 6
    assert expr.pixel_ops > expr.node_count


def test_numeric_forms_unary_and_precedence():
    assert parse_expr('-.2 + 1e-2 * 3').canonical == '((-0.2)+(0.01*3))'
    assert parse_expr('2^3^2').canonical == '(2^(3^2))'


@pytest.mark.parametrize('text', ['if(t,1,0)', 'if(t,1)', 'ifnot(t,1,0)', 'atan2(1,2)',
                                  'between(t,0,1)', 'clip(t,0,1)', 'st(0,1)+ld(0)', 'random(9)'])
def test_allowed_arities(text):
    assert parse_expr(text).canonical


def test_contexts_and_parameters():
    assert parse_expr('a0(X,Y)*p+b3(X,Y)*(1-p)', 'xfade').node_count > 0
    assert parse_expr('r+g+b+lum+N+T', 'geq').node_count > 0
    assert parse_expr('val/clipval*maxval', 'lut').node_count > 0
    assert compile_expr('gain*t', {'gain': .2}, context()) == '(0.2*t)'


def test_progress_and_beats_compile_to_runtime_owned_values():
    value = compile_xfade('A*(1-p)+B*p', {}, context(kind='transition'))
    assert value == '((A*(1-(1-P)))+(B*(1-P)))'
    assert compile_expr('beat_period+beat_phase+downbeat+clip_p', {}, context()) == '(((0.5+0)+0)+clip((t/1),0,1))'


def test_seeded_random_initialization_is_compiler_owned():
    a = compile_expr('random(0)+random(9)', {}, context(seed=12))
    assert 'st(0,' in a and 'st(9,' in a
    assert a == compile_expr('random(0)+random(9)', {}, context(seed=12))
    assert a != compile_expr('random(0)+random(9)', {}, context(seed=13))


def test_seed_initialization_has_visible_range_with_ffmpeg6_random():
    import re
    samples = []
    for seed in range(32):
        compiled = compile_expr('random(0)', {}, context(seed=seed))
        state = int(re.match(r'st\(0,(\d+)\)', compiled)[1])
        assert int(float(state)) == state
        # FFmpeg 6's first random() advances a 64-bit LCG from the double in st().
        # Small seeds make every first sample round to the same 8-bit brightness.
        value = ((state * 1664525 + 1013904223) & ((1 << 64) - 1)) / ((1 << 64) - 1)
        samples.append(value)
    assert max(samples) - min(samples) > .5
    assert len({round(value * .1 * 255) for value in samples}) >= 8


def test_boundaries():
    assert parse_expr('1000000').canonical == '1000000'
    def balanced(count):
        if count == 1:
            return '1'
        return f'({balanced(count//2)}+{balanced(count-count//2)})'
    assert parse_expr(balanced(100)).node_count == 199
    with pytest.raises(ValueError):
        parse_expr(balanced(101))


def test_deep_valid_tree_reparses_its_canonical_form():
    source = '1'
    for _ in range(22):
        source += '+1'
    parsed = parse_expr(source)
    assert parse_expr(parsed.canonical).canonical == parsed.canonical


def test_unused_enum_parameter_does_not_enter_expression():
    assert compile_expr('gain*t', {'gain': .2, 'mode': 'screen'}, context()) == '(0.2*t)'


def test_near_limit_accepted_expression_roundtrips_and_compiles_as_ast():
    literal = '0.10000000000000002'
    source = '+'.join('*'.join([literal] * 10) for _ in range(9))
    parsed = parse_expr(source)
    assert len(parsed.canonical) <= 2000
    assert parse_expr(parsed.canonical).root == parsed.root
    assert compile_expr(parsed, {}, context()) == parsed.canonical


def test_source_that_expands_past_canonical_limit_is_rejected_at_parse():
    literal = '0.10000000000000002'
    source = '+'.join('*'.join([literal] * 10) for _ in range(10))
    assert len(source) == 1999
    with pytest.raises(ValueError, match='canonical.*2000'):
        parse_expr(source)
