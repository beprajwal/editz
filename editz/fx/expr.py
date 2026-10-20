"""Bounded, closed expression language. Asset text is never Python or raw lavfi syntax."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import math
import re
from typing import Mapping

MAX_LENGTH = 2000
MAX_NODES = 200
MAX_DEPTH = 24
MAX_NUMBER = 1_000_000

_UNARY = 'abs acos asin atan ceil cos cosh exp floor gauss isinf isnan log not round sgn sin sinh sqrt squish tan tanh trunc'
_BINARY = 'atan2 bitand bitor eq gcd gt gte hypot lt lte max min mod pow'
ARITIES = {**{name: (1,) for name in _UNARY.split()}, **{name: (2,) for name in _BINARY.split()},
           'between': (3,), 'clip': (3,), 'lerp': (3,), 'if': (2, 3), 'ifnot': (2, 3),
           'st': (2,), 'ld': (1,), 'random': (1,)}
SAMPLERS = {f'{prefix}{i}' for prefix in 'ab' for i in range(4)}
BEAT_VARS = {'beat_phase', 'beat_period', 'downbeat', 'clip_p'}
VARIABLES = {
    'filter': {'t', 'n'},
    'geometry': set(),
    'xfade': {'X', 'Y', 'W', 'H', 'PLANE', 'A', 'B', 'p'},
    'geq': {'X', 'Y', 'W', 'H', 'N', 'T', 'p', 'r', 'g', 'b', 'lum'},
    'lut': {'val', 'clipval', 'maxval'},
    # Blend is a two-input pixel expression, but has a different ffmpeg variable table.
    'blend': {'X', 'Y', 'W', 'H', 'A', 'B', 'N', 'T', 'p'},
}
TIME_VARS = {'t', 'n', 'N', 'T', 'p', 'clip_p', 'beat_phase', 'downbeat'}
IDENTIFIER = re.compile(r'[A-Za-z][A-Za-z0-9_]{0,63}\Z', re.ASCII)
_TOKEN = re.compile(r'\s*(?:(\d+(?:\.\d*)?|\.\d+)(?:([eE][+-]?\d+))?|([A-Za-z][A-Za-z0-9_]*)|([+*/^(),-]))', re.ASCII)


def number(value: object) -> str:
    """Canonical finite numeric token; booleans and string coercions are forbidden."""
    if type(value) not in (int, float) or abs(value) > MAX_NUMBER or not math.isfinite(value):
        raise ValueError('numeric value must be finite and within ±1000000')
    if value == 0:
        return '0'
    return str(int(value)) if value == int(value) else repr(float(value))


@dataclass(frozen=True)
class Node:
    op: str
    value: str
    args: tuple[Node, ...] = ()

    @property
    def node_count(self) -> int:
        return 1 + sum(a.node_count for a in self.args)

    @property
    def depth(self) -> int:
        return 1 + max((a.depth for a in self.args), default=0)

    @property
    def pixel_ops(self) -> int:
        weight = 6 if self.value in SAMPLERS else 4 if self.value in {
            'sin', 'cos', 'tan', 'asin', 'acos', 'atan', 'atan2', 'sinh', 'cosh', 'tanh', 'pow', '^'
        } else 1
        return weight + sum(a.pixel_ops for a in self.args)

    def emit(self, replacements: Mapping[str, str] | None = None) -> str:
        replacements = replacements or {}
        if self.op == 'name':
            return replacements.get(self.value, self.value)
        if self.op == 'number':
            return self.value
        if self.op == 'unary':
            return f'(-{self.args[0].emit(replacements)})'
        if self.op == 'binary':
            return f'({self.args[0].emit(replacements)}{self.value}{self.args[1].emit(replacements)})'
        return f"{self.value}({','.join(a.emit(replacements) for a in self.args)})"

    def walk(self):
        yield self
        for arg in self.args:
            yield from arg.walk()


@dataclass(frozen=True)
class Expression:
    root: Node
    context: str

    @property
    def canonical(self) -> str:
        return self.root.emit()

    @property
    def node_count(self) -> int:
        return self.root.node_count

    @property
    def pixel_ops(self) -> int:
        return self.root.pixel_ops

    @property
    def variables(self) -> frozenset[str]:
        return frozenset(n.value for n in self.root.walk() if n.op == 'name')


class _Parser:
    def __init__(self, source: str, context: str, params, kind: str):
        if not isinstance(source, str) or not source or len(source) > MAX_LENGTH or not source.isascii():
            raise ValueError('expression must be 1..2000 ASCII characters')
        if context not in VARIABLES:
            raise ValueError('unknown expression context')
        names = set(params or ())
        reserved = set().union(*VARIABLES.values(), BEAT_VARS, ARITIES, SAMPLERS)
        if any(not isinstance(n, str) or not IDENTIFIER.fullmatch(n) or n in reserved for n in names):
            raise ValueError('invalid or reserved parameter name')
        self.variables = VARIABLES[context] | (BEAT_VARS if context != 'lut' else set()) | names
        if kind in {'filter', 'look'} or context == 'geometry':
            self.variables -= TIME_VARS
        self.functions = ARITIES | ({name: (2,) for name in SAMPLERS} if context == 'xfade' else {})
        if kind in {'filter', 'look'}:
            self.functions = {name: arity for name, arity in self.functions.items()
                              if name not in {'st', 'ld', 'random'}}
        self.tokens: list[tuple[str, str]] = []
        pos = 0
        while pos < len(source):
            if source[pos:].isspace():
                break
            match = _TOKEN.match(source, pos)
            if match is None:
                raise ValueError(f'invalid expression token at {pos}')
            literal, exponent, name, punctuation = match.groups()
            if literal is not None:
                self.tokens.append(('number', number(float(literal + (exponent or '')))))
            elif name:
                self.tokens.append(('name', name))
            else:
                self.tokens.append((punctuation, punctuation))
            pos = match.end()
        nesting = 0
        for token, _ in self.tokens:
            nesting += (token == '(') - (token == ')')
            if nesting > MAX_DEPTH:
                raise ValueError('expression exceeds depth limit')
        self.tokens.append(('end', ''))
        self.i = 0
        self.count = 0

    def peek(self) -> str:
        return self.tokens[self.i][0]

    def take(self, token: str) -> tuple[str, str]:
        if self.peek() != token:
            raise ValueError(f'expected {token} in expression')
        item = self.tokens[self.i]
        self.i += 1
        return item

    def make(self, op: str, value: str, *args: Node) -> Node:
        self.count += 1
        result = Node(op, value, tuple(args))
        if self.count > MAX_NODES or result.depth > MAX_DEPTH:
            raise ValueError('expression exceeds node/depth limit')
        return result

    def expression(self, minimum: int = 0, nesting: int = 0) -> Node:
        if nesting >= MAX_DEPTH * 3:
            raise ValueError('expression exceeds depth limit')
        token = self.peek()
        if token == '-':
            self.take('-')
            left = self.make('unary', '-', self.expression(30, nesting + 1))
        elif token == '(':
            self.take('(')
            left = self.expression(0, nesting + 1)
            self.take(')')
        elif token == 'number':
            left = self.make('number', self.take('number')[1])
        elif token == 'name':
            name = self.take('name')[1]
            if self.peek() == '(':
                if name not in self.functions:
                    raise ValueError(f'function {name} is not allowed')
                self.take('(')
                args = []
                if self.peek() != ')':
                    args.append(self.expression(0, nesting + 1))
                    while self.peek() == ',':
                        self.take(',')
                        args.append(self.expression(0, nesting + 1))
                self.take(')')
                if len(args) not in self.functions[name]:
                    raise ValueError(f'invalid arity for {name}')
                if name in {'st', 'ld', 'random'}:
                    slot = args[0]
                    if slot.op != 'number' or not slot.value.isdigit() or not 0 <= int(slot.value) <= 9:
                        raise ValueError('state/random slot must be a literal integer in 0..9')
                left = self.make('call', name, *args)
            else:
                if name not in self.variables:
                    raise ValueError(f'variable {name} is not allowed in this context')
                left = self.make('name', name)
        else:
            raise ValueError('expected numeric expression')
        precedence = {'+': 10, '-': 10, '*': 20, '/': 20, '^': 30}
        while self.peek() in precedence and precedence[self.peek()] >= minimum:
            op = self.peek()
            self.take(op)
            level = precedence[op]
            right = self.expression(level if op == '^' else level + 1, nesting + 1)
            left = self.make('binary', op, left, right)
        return left


def parse_expr(source: str, context: str = 'filter', params=None, kind: str = 'effect') -> Expression:
    parser = _Parser(source, context, params, kind)
    root = parser.expression()
    parser.take('end')
    expression = Expression(root, context)
    # Parentheses introduced by canonical serialization count toward the contract
    # too: every accepted expression must reparse and compile from its AST.
    if len(expression.canonical) > MAX_LENGTH:
        raise ValueError('canonical expression exceeds 2000 characters')
    return expression


def _seed(seed: int, slot: int) -> int:
    # FFmpeg 6's 64-bit LCG produces near-zero first samples from 31-bit seeds.
    # Use the full integer precision of its double state for visible seeded variation.
    return int(hashlib.sha256(f'{seed}:{slot}'.encode()).hexdigest()[:16], 16) & ((1 << 53) - 1)


def compile_expr(source: str | Expression, params: Mapping[str, float], context,
                 expression_context: str = 'filter') -> str:
    """Emit only parsed nodes plus trusted runtime substitutions; result needs lavfi quoting."""
    text = source.canonical if isinstance(source, Expression) else source
    expression = parse_expr(text, expression_context, params, kind=context.kind)
    replacements = {name: number(params[name]) for name in expression.variables if name in params}
    replacements.update({name: number(getattr(context, name)) for name in ('beat_phase', 'beat_period', 'downbeat')})
    time = 't' if expression_context == 'filter' else 'T'
    progress = f'clip(({time}/{number(context.duration)}),0,1)'
    if expression_context == 'xfade':
        progress = '(1-P)'
    elif expression_context in {'geq', 'blend'}:
        progress = f'clip((N/{max(1, context.frames - 1)}),0,1)'
    replacements['clip_p'] = progress
    replacements['p'] = progress
    # geq exposes sample functions, not scalar r/g/b/lum constants.
    if expression_context == 'geq':
        replacements.update({name: f'{name}(X,Y)' for name in ('r', 'g', 'b', 'lum')})
    emitted = expression.root.emit(replacements)
    slots = sorted({int(node.args[0].value) for node in expression.root.walk() if node.op == 'call' and node.value == 'random'})
    if slots:
        if type(context.seed) is not int:
            raise ValueError('random requires an explicit deterministic integer seed')
        emitted = ';'.join([f'st({slot},{_seed(context.seed, slot)})' for slot in slots] + [emitted])
    return emitted


def compile_xfade(expr: str, params: Mapping[str, float], context) -> str:
    """editz progress increases A→B; ffmpeg xfade P decreases 1→0 (probe-tested)."""
    return compile_expr(expr, params, context, 'xfade')
