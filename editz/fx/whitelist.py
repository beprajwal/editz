"""Tier 1 whitelist v1: the only asset-controlled filters/options accepted by G0."""
from dataclasses import dataclass
import math


@dataclass(frozen=True)
class Option:
    minimum: float | None = None
    maximum: float | None = None
    expr: str | None = None
    integer: bool = False
    choices: tuple[str, ...] = ()
    shape: str = 'number'
    min_scale: str | None = None
    max_scale: str | None = None
    required: bool = False


@dataclass(frozen=True)
class Filter:
    options: dict[str, Option]
    cost_class: int = 1
    inputs: int = 1


def num(lo=None, hi=None, *, expr=None, integer=False, min_scale=None, max_scale=None, required=False):
    return Option(lo, hi, expr, integer, min_scale=min_scale, max_scale=max_scale, required=required)


def enum(*values):
    return Option(choices=values, shape='enum')


BLEND_MODES = tuple('addition addition128 grainmerge and average burn darken difference difference128 grainextract divide dodge exclusion extremity freeze glow hardlight hardmix heat lighten linearlight multiply multiply128 negation normal or overlay phoenix pinlight reflect screen softlight subtract vividlight xor softdifference geometric harmonic bleach stain interpolate hardoverlay'.split())
XFADE_TRANSITIONS = tuple('fade wipeleft wiperight wipeup wipedown slideleft slideright slideup slidedown circlecrop rectcrop distance fadeblack fadewhite radial smoothleft smoothright smoothup smoothdown circleopen circleclose vertopen vertclose horzopen horzclose dissolve pixelize diagtl diagtr diagbl diagbr hlslice hrslice vuslice vdslice hblur fadegrays wipetl wipetr wipebl wipebr squeezeh squeezev zoomin fadefast fadeslow hlwind hrwind vuwind vdwind coverleft coverright coverup coverdown revealleft revealright revealup revealdown custom'.split())
PALETTE = ('black', 'white', 'red', 'green', 'blue', 'yellow', 'cyan', 'magenta', 'transparent')
_COLOR = Option(shape='color')
_CHANNEL = num(-1, 1)
_SHIFT = num(-.02, .02, integer=True, min_scale='width', max_scale='width')
_GEOM_X = num(-1, 1, expr='filter', min_scale='width', max_scale='width')
_GEOM_Y = num(-1, 1, expr='filter', min_scale='height', max_scale='height')

WHITELIST = {
    'eq': Filter({'brightness': num(-.5, .5, expr='filter'), 'contrast': num(.5, 2, expr='filter'),
                  'saturation': num(0, 3, expr='filter'), 'gamma': num(.5, 2, expr='filter')}),
    'colorbalance': Filter({f'{c}{band}': _CHANNEL for c in 'rgb' for band in 'smh'}),
    'colorchannelmixer': Filter({f'{a}{b}': _CHANNEL for a in 'rgba' for b in 'rgba'}),
    'huesaturation': Filter({'hue': num(-180, 180), 'saturation': _CHANNEL, 'intensity': _CHANNEL,
                             'rw': num(0, 1), 'gw': num(0, 1), 'bw': num(0, 1)}),
    'colortemperature': Filter({'temperature': num(2000, 12000), 'mix': num(0, 1), 'pl': num(0, 1)}),
    'exposure': Filter({'exposure': num(-2, 2), 'black': _CHANNEL}),
    'hue': Filter({'h': num(-180, 180, expr='filter'), 's': num(0, 3, expr='filter')}),
    'curves': Filter({key: Option(shape='points') for key in ('r', 'g', 'b', 'master')}),
    'lutrgb': Filter({key: num(0, 65535, expr='lut') for key in 'rgb'}),
    'lutyuv': Filter({key: num(0, 65535, expr='lut') for key in 'yuv'}),
    'gblur': Filter({'sigma': num(.1, .05, max_scale='width'), 'steps': num(1, 4, integer=True)}, 2),
    'boxblur': Filter({'radius': num(0, .03, integer=True, max_scale='width'), 'power': num(1, 4, integer=True)}, 2),
    'unsharp': Filter({'radius': num(1, .03, integer=True, max_scale='width'), 'amount': num(-2, 2)}, 2),
    'noise': Filter({'strength': num(0, 40, integer=True), 'flags': enum('t+u')}),
    'vignette': Filter({'angle': num(0, math.pi / 2, expr='filter')}),
    'chromashift': Filter({**{key: _SHIFT for key in ('cbh', 'cbv', 'crh', 'crv')}, 'edge': enum('smear', 'wrap')}),
    'rgbashift': Filter({**{f'{c}{axis}': _SHIFT for c in 'rgba' for axis in 'hv'}, 'edge': enum('smear', 'wrap')}),
    'lagfun': Filter({'decay': num(.5, .99)}, 2),
    'tmix': Filter({'frames': num(2, 8, integer=True), 'weights': Option(shape='weights')}, 3),
    'edgedetect': Filter({'mode': enum('wires', 'colormix', 'canny'), 'low': num(0, 1), 'high': num(0, 1)}),
    'negate': Filter({'components': enum('y', 'u', 'v', 'r', 'g', 'b', 'a', 'y+u+v', 'r+g+b', 'y+u+v+r+g+b')}),
    'hflip': Filter({}),
    'vflip': Filter({}),
    'transpose': Filter({'dir': enum('cclock_flip', 'clock', 'cclock', 'clock_flip')}),
    'rotate': Filter({'angle': num(-math.pi, math.pi, expr='filter'), 'fillcolor': _COLOR}, 2),
    # ffmpeg evaluates crop dimensions at initialization, so their expressions are static.
    'crop': Filter({'w': num(.25, 1, expr='geometry', min_scale='width', max_scale='width', required=True),
                    'h': num(.25, 1, expr='geometry', min_scale='height', max_scale='height', required=True),
                    'x': _GEOM_X, 'y': _GEOM_Y}, 2),
    'scale': Filter({'flags': enum('bilinear', 'bicubic', 'neighbor', 'area', 'lanczos', 'spline')}, 2),
    'split': Filter({'outputs': num(2, 4, integer=True, required=True)}),
    'blend': Filter({'all_mode': enum(*BLEND_MODES), 'all_opacity': num(0, 1),
                     'all_expr': num(expr='blend')}, 3, 2),
    'overlay': Filter({'x': _GEOM_X, 'y': _GEOM_Y}, 2, 2),
    'geq': Filter({key: num(expr='geq') for key in ('lum', 'cb', 'cr', 'r', 'g', 'b')}, 4),
    'xfade': Filter({'transition': enum(*XFADE_TRANSITIONS), 'expr': num(expr='xfade')}, 1, 2),
    # drawbox's t means thickness, not frame time; time variables cannot be used here.
    'drawbox': Filter({'x': num(-1, 1, expr='geometry', min_scale='width', max_scale='width'),
                       'y': num(-1, 1, expr='geometry', min_scale='height', max_scale='height'),
                       'w': num(0, 1, expr='geometry', max_scale='width'),
                       'h': num(0, 1, expr='geometry', max_scale='height'),
                       'thickness': num(1, 1000, expr='geometry'), 'color': _COLOR}),
}
LOOK_FILTERS = frozenset({'curves', 'eq', 'colorbalance', 'huesaturation', 'lutrgb'})
