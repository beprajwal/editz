import pytest
from editz.fx.expr import parse_expr


@pytest.mark.parametrize('text', [
    "movie=x", "1;movie=x", "1,2", "[v]", "'t'", '1\\,2', 'ｔ', '𝟙',
    '__import__(1)', 'time(0)', 'print(1)', 'while(1,1)', 'root(1,1)', 'taylor(1,1)',
    'sqr(1)', 'sin()', 'sin(1,2)', 'atan2(1)', 'if(1)', 'st(t,1)', 'ld(10)',
    'random(-1)', 'random(1+1)', 'nan', 'inf', '1e309', '1000001', '1M',
    '1<2', '1**2', 't.foo', '1\x00', '1\nmovie', '1' * 2001,
    '(' * 25 + '1' + ')' * 25, '+'.join(['1'] * 101),
])
def test_expression_rejects_hostile_or_unbounded_input(text):
    with pytest.raises(ValueError):
        parse_expr(text)


@pytest.mark.parametrize('text,ctx', [('A', 'filter'), ('X', 'filter'), ('P', 'xfade'),
                                     ('t', 'lut'), ('a0(X,Y)', 'geq'), ('r(X,Y)', 'xfade')])
def test_context_is_closed(text, ctx):
    with pytest.raises(ValueError):
        parse_expr(text, ctx)


@pytest.mark.parametrize('text', ['t', 'n', 'clip_p', 'beat_phase', 'p'])
def test_whole_reel_filter_cannot_vary_over_time(text):
    with pytest.raises(ValueError):
        parse_expr(text, kind='filter')


def test_huge_python_integer_parameter_is_validation_error():
    from editz.fx.expr import compile_expr
    from editz.fx.graph import RenderContext
    with pytest.raises(ValueError):
        compile_expr('gain', {'gain': 10**1000}, RenderContext(width=100, height=100, fps=10, frames=10))


@pytest.mark.parametrize('kind', ['filter', 'look'])
@pytest.mark.parametrize('source', ['st(0,ld(0)+0.01)', 'st(0,0.1)', 'ld(0)', 'random(0)'])
def test_stateless_kinds_reject_stateful_expression_calls(kind, source):
    with pytest.raises(ValueError, match='not allowed'):
        parse_expr(source, kind=kind)
