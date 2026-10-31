"""Programmatic graphics: parameterised SVG templates -> PNG (resvg) -> ffmpeg `overlay` in compose.

A template is `<name>.svg` + `<name>.json` (its manifest: size, default anchor, params). The built-in ones ship
in editz/graphics_templates/; your own go in the graphics library ([paths] graphics_dir, default <repo>/graphics)
and may not reuse a built-in name. Every SVG is untrusted and goes through editz.svgsafe before it is used, and
again after it is filled in.

Filling in: `{{expr}}` in the SVG (and the manifest's width/height) is replaced by a tiny expression over the
params: names, numbers, + - * /, and max/min/round/has(). Text params are XML-escaped; colour params take
#RRGGBB or a palette name (PALETTE); number params are formatted with their `decimals`. A text or number param
with a `font` ("display"/"body") and `size` also defines `<name>_w`, its measured width in px, so a panel can
fit its text. `font_display`/`font_body` are the family names of the reel's font pair; `W`/`H` the canvas size.

Telemetry bindings: a number param set to "@speed" (km/h) or "@altitude" (m), and a route param ("@route"),
are read from the GPS telemetry of the clip on screen when the graphic starts (no GPS -> an error naming it).

Sizes are px of the 1080x1920 reference frame; each output format scales them like text (ass.reference_height),
times the graphic's `scale`, shrunk further to fit the safe zone. Static graphics are one PNG; `pop` and
`keyframes` (numbers interpolated, e.g. a speed counting up) render a PNG sequence on a fixed canvas, then hold.
Rendering uses only the reel's two font files (no system fonts), so it is the same on every machine.
"""
import ast
import hashlib
import json
import math
import os
import re
import struct
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Annotated, Literal

import xml.etree.ElementTree as ET
from fontTools.ttLib import TTFont
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from editz import ass
from editz.edit import Anchor, Graphic, Point
from editz.fonts import FontError, find_family, font_path, load_catalog, pick_file
from editz.platforms import SafeRect
from editz.svgsafe import SVG_NS, SvgError, sanitize

PALETTE: dict[str, str] = {"text": "#FFFFFF", "ink": "#0F172A", "panel": "#0F172A", "slate": "#1E293B",
                           "accent": "#F59E0B", "teal": "#14B8A6", "sky": "#38BDF8", "white": "#FFFFFF",
                           "black": "#000000"}
ANCHORS: tuple[str, ...] = ("top-left", "top", "top-right", "left", "center", "right", "bottom-left", "bottom",
                            "bottom-right")
MARGIN = 0.02  # of the frame's short side, between a graphic and the safe zone's edge
FADE_S = 0.3
POP_S = 0.3
MAX_MANIFEST = 32 * 1024
MAX_SEQUENCE_S = 10.0  # a keyframed graphic animates at most this long, then holds
SAMPLE_TELEMETRY = {"@speed": 42.0, "@altitude": 1350.0}
FONT_WEIGHTS = {"display": 700, "body": 500}


class GraphicsError(Exception):
    pass


# ---- templates ---------------------------------------------------------------------------------------------


class ParamSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    type: Literal["text", "colour", "number", "route"]
    default: Annotated[str, Field(max_length=200)] | float | int | None = None
    description: Annotated[str, Field(max_length=200)] = ""
    max_len: Annotated[int, Field(ge=1, le=200)] = 40  # text
    minimum: float | None = None  # number
    maximum: float | None = None
    decimals: Annotated[int, Field(ge=0, le=3)] = 0
    font: Literal["display", "body"] | None = None  # text/number: measure `<name>_w` with this font
    size: Annotated[float, Field(gt=0, le=400)] = 48.0  # ... at this font size (px)
    box: Annotated[float, Field(gt=0, le=2000)] = 160.0  # route: the path fits a box this many px square
    animatable: bool = False  # number: the template's (or a plan's) keyframes may animate it (v2, #87)


Expr = Annotated[str, StringConstraints(max_length=200)]


class TemplateKeyframe(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    t: Annotated[float, Field(ge=0, le=MAX_SEQUENCE_S)]
    params: Annotated[dict[Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,31}$")],
                           Annotated[float, Field(ge=-1e6, le=1e6)]], Field(min_length=1, max_length=20)]


class TemplateSpec(BaseModel):
    """<name>.json"""

    model_config = ConfigDict(extra="forbid", strict=True)

    version: Literal[1] = 1
    name: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,31}$")]
    description: Annotated[str, Field(max_length=300)] = ""
    width: Expr | Annotated[float, Field(gt=0, le=4000)]
    height: Expr | Annotated[float, Field(gt=0, le=4000)]
    anchor: Anchor = "center"
    params: Annotated[dict[Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,31}$")], ParamSpec],
                      Field(max_length=20)] = {}
    # v2 (#87): the template's own animation: animatable number params at t seconds after the graphic starts,
    # interpolated linearly, then held. A plan graphic's own `keyframes` replace these.
    keyframes: Annotated[list["TemplateKeyframe"], Field(max_length=20)] = []


TemplateSpec.model_rebuild()


@dataclass(frozen=True)
class Template:
    spec: TemplateSpec
    svg: str  # sanitised, unfilled
    origin: str  # "built-in" | "user"
    sha256: str

    @property
    def name(self) -> str:
        return self.spec.name

    def summary(self) -> dict:
        return {"name": self.name, "description": self.spec.description, "anchor": self.spec.anchor,
                "origin": self.origin,
                "params": {k: {"type": p.type, "default": p.default, **({"max_len": p.max_len} if p.type == "text"
                                                                       else {})}
                           for k, p in self.spec.params.items()}}


@dataclass
class Library:
    templates: dict[str, Template] = field(default_factory=dict)
    broken: list[str] = field(default_factory=list)

    def get(self, name: str) -> Template:
        if name not in self.templates:
            raise GraphicsError(f"no graphic template {name!r} (known: {', '.join(sorted(self.templates)) or 'none'})")
        return self.templates[name]

    def digest(self, names) -> str:
        return hashlib.sha256(json.dumps({n: self.templates[n].sha256 for n in sorted(set(names))
                                          if n in self.templates}).encode()).hexdigest()[:16]


def _plain(path: Path) -> bool:
    return path.is_file() and not path.is_symlink()


def _load(name: str, svg_text: str, manifest: str, origin: str) -> Template:
    if len(manifest) > MAX_MANIFEST:
        raise GraphicsError(f"{name}.json is larger than {MAX_MANIFEST // 1024} KB")
    try:
        spec = TemplateSpec.model_validate_json(manifest)
    except ValidationError as e:
        err = e.errors()[0]
        raise GraphicsError(f"{name}.json: {'.'.join(str(x) for x in err['loc'])}: {err['msg']}") from e
    if spec.name != name:
        raise GraphicsError(f"{name}.json names itself {spec.name!r}")
    times = [k.t for k in spec.keyframes]
    if any(b <= a for a, b in zip(times, times[1:])):
        raise GraphicsError(f"{name}.json: keyframe times must strictly increase")
    for k in spec.keyframes:
        for pname, value in k.params.items():
            ps = spec.params.get(pname)
            if ps is None or ps.type != "number" or not ps.animatable:
                raise GraphicsError(f"{name}.json: keyframes may only animate animatable number params ({pname})")
            if (ps.minimum is not None and value < ps.minimum) or (ps.maximum is not None and value > ps.maximum):
                raise GraphicsError(f"{name}.json: keyframe value {value:g} for {pname} is outside its bounds")
    for pname, ps in spec.params.items():
        if ps.animatable and ps.type != "number":
            raise GraphicsError(f"{name}.json: only number params are animatable ({pname})")
    try:
        svg = sanitize(svg_text)
    except SvgError as e:
        raise GraphicsError(f"{name}.svg: {e}") from e
    sha = hashlib.sha256((svg_text + "\0" + manifest).encode()).hexdigest()
    return Template(spec, svg, origin, sha)


def builtin_dir():
    return resources.files("editz") / "graphics_templates"


def load_library(user_dir: Path | None) -> Library:
    """The built-in templates, plus the valid ones in user_dir (broken or clashing ones are listed in `broken`)."""
    lib = Library()
    base = builtin_dir()
    for item in sorted(base.iterdir(), key=lambda p: p.name):
        if item.name.endswith(".json"):
            name = item.name.removesuffix(".json")
            lib.templates[name] = _load(name, (base / f"{name}.svg").read_text(encoding="utf-8"),
                                        item.read_text(encoding="utf-8"), "built-in")
    if user_dir is None or not user_dir.is_dir():
        return lib
    for path in sorted(user_dir.glob("*.json")):
        name = path.name.removesuffix(".json")
        svg_path = user_dir / f"{name}.svg"
        try:
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", name):
                raise GraphicsError(f"{path.name}: template names are lowercase slugs")
            if name in lib.templates:
                raise GraphicsError(f"{path.name}: {name!r} is a built-in template; pick another name")
            if not (_plain(path) and _plain(svg_path)):
                raise GraphicsError(f"{name}: needs plain files {name}.svg and {name}.json (no symlinks)")
            if svg_path.stat().st_size > 1024 * 1024 or path.stat().st_size > MAX_MANIFEST:
                raise GraphicsError(f"{name}: files too large")
            lib.templates[name] = _load(name, svg_path.read_text(encoding="utf-8"), path.read_text(encoding="utf-8"),
                                        "user")
        except (GraphicsError, OSError, UnicodeDecodeError) as e:
            lib.broken.append(str(e))
    return lib


# ---- expressions -------------------------------------------------------------------------------------------

_FUNCS = {"max": max, "min": min, "round": round, "has": lambda v: 1 if (v if not isinstance(v, str) else v.strip())
          else 0}
_EXPR = re.compile(r"\{\{(.*?)\}\}", re.S)


def evaluate(expr: str, env: dict):
    """A safe value of `expr`: names from env, numbers, + - * /, unary minus, max/min/round/has()."""
    if len(expr) > 200:
        raise GraphicsError("template expression too long")
    try:
        tree = ast.parse(expr.strip(), mode="eval")
    except SyntaxError as e:
        raise GraphicsError(f"bad template expression {expr!r}") from e

    def ev(node):
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return node.value
        if isinstance(node, ast.Name):
            if node.id not in env:
                raise GraphicsError(f"unknown name {node.id!r} in template expression {expr!r}")
            return env[node.id]
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            v = ev(node.operand)
            return -v if isinstance(node.op, ast.USub) else +v
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
            a, b = ev(node.left), ev(node.right)
            if not all(isinstance(x, (int, float)) for x in (a, b)):
                raise GraphicsError(f"arithmetic on text in template expression {expr!r}")
            if isinstance(node.op, ast.Div) and b == 0:
                raise GraphicsError(f"division by zero in {expr!r}")
            return {ast.Add: a + b, ast.Sub: a - b, ast.Mult: a * b}.get(type(node.op), a / b if b else 0)
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCS
                and not node.keywords and node.args):
            return _FUNCS[node.func.id](*[ev(a) for a in node.args])
        raise GraphicsError(f"unsupported template expression {expr!r}")

    return ev(tree)


def _xml_escape(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
            .replace("'", "&apos;"))


def _fmt(v) -> str:
    if isinstance(v, str):
        return _xml_escape(v)
    return f"{round(float(v), 2):g}"


def substitute(text: str, env: dict) -> str:
    return _EXPR.sub(lambda m: _fmt(evaluate(m.group(1), env)), text)


# ---- fonts, params ------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class GraphicFonts:
    display: Path
    body: Path

    def family(self, role: str) -> str:
        return family_name(self.display if role == "display" else self.body)


def family_name(path: Path) -> str:
    font = TTFont(str(path), lazy=True)
    name = font["name"]
    return name.getDebugName(16) or name.getDebugName(1) or path.stem


def reel_fonts(fonts_root: Path, display: str | None, body: str | None) -> GraphicFonts:
    """The font pair's files (the catalog's first display/body families when none is named)."""
    try:
        catalog = load_catalog(fonts_root)
        if not catalog.families:
            raise GraphicsError("the font catalog is empty: run `editz fonts sync` (or `editz fonts add`)")

        def pick(name: str | None, role: str) -> Path:
            fam = find_family(catalog, name) if name else next(
                (f for f in catalog.families if role in f.roles), catalog.families[0])
            path = font_path(fonts_root, pick_file(fam, FONT_WEIGHTS[role]).path)
            if not path.is_file():
                raise GraphicsError(f"font file missing: {path} (run `editz fonts sync`)")
            return path

        return GraphicFonts(pick(display, "display"), pick(body, "body"))
    except FontError as e:
        raise GraphicsError(str(e)) from e


def text_width(font: Path, text: str, size: float) -> float:
    """Width in px of `text` at SVG font-size `size` (one em = size px)."""
    m = ass.load_metrics(font)
    return m.width(text, size * m.win_height / m.upem)


@dataclass(frozen=True)
class Telemetry:
    """Values for telemetry bindings; None where the footage has no GPS."""

    speed_kmh: float | None = None
    altitude_m: float | None = None
    route: list[tuple[float, float]] | None = None  # (lon, lat) of the source's GPS fixes
    where: str = ""  # for errors: which source/clip

    @staticmethod
    def sample() -> "Telemetry":
        pts = [(math.cos(a / 6) * (1 + a / 20), math.sin(a / 5) + a / 15) for a in range(40)]
        return Telemetry(SAMPLE_TELEMETRY["@speed"], SAMPLE_TELEMETRY["@altitude"], pts, "sample telemetry")


def route_path(points: list[tuple[float, float]], box: float) -> tuple[str, tuple[float, float], tuple[float, float]]:
    """A polyline `d` for (lon, lat) points fitted in a box x box square (north up), and its start/end points."""
    if len(points) < 2:
        raise GraphicsError("a route needs at least two GPS fixes")
    lat0 = sum(p[1] for p in points) / len(points)
    xs = [p[0] * math.cos(math.radians(lat0)) for p in points]
    ys = [-p[1] for p in points]
    span = max(max(xs) - min(xs), max(ys) - min(ys)) or 1.0
    k = box / span
    ox = (box - (max(xs) - min(xs)) * k) / 2 - min(xs) * k
    oy = (box - (max(ys) - min(ys)) * k) / 2 - min(ys) * k
    step = max(1, len(points) // 400)
    pts = [(x * k + ox, y * k + oy) for x, y in list(zip(xs, ys))[::step]]
    d = "M" + " L".join(f"{x:.1f} {y:.1f}" for x, y in pts)
    return d, pts[0], pts[-1]


def resolve_params(tpl: Template, given: dict, tel: Telemetry | None, fonts: GraphicFonts) -> dict:
    """Validated params -> the expression environment (values, `<p>_w` widths, fonts)."""
    unknown = sorted(set(given) - set(tpl.spec.params))
    if unknown:
        raise GraphicsError(f"template {tpl.name} has no param(s) {', '.join(unknown)} "
                            f"(it takes {', '.join(tpl.spec.params) or 'none'})")
    env: dict = {"font_display": fonts.family("display"), "font_body": fonts.family("body")}
    for name, spec in tpl.spec.params.items():
        value = given.get(name, spec.default)
        if spec.type == "route":
            if value != "@route":
                raise GraphicsError(f"{tpl.name}.{name}: a route param is always \"@route\" (from GPS telemetry)")
            if tel is None or not tel.route:
                raise GraphicsError(f"{tpl.name}.{name}: no GPS route in the telemetry of {tel.where if tel else 'this reel'}")
            d, a, b = route_path(tel.route, spec.box)
            env.update({name: d, f"{name}_x0": a[0], f"{name}_y0": a[1], f"{name}_x1": b[0], f"{name}_y1": b[1]})
            continue
        if value is None:
            raise GraphicsError(f"{tpl.name}: param {name} is required")
        if spec.type == "text":
            if not isinstance(value, str):
                value = f"{value:g}" if isinstance(value, float) else str(value)
            if len(value) > spec.max_len:
                raise GraphicsError(f"{tpl.name}.{name}: at most {spec.max_len} characters (got {len(value)})")
            env[name] = value
        elif spec.type == "colour":
            if not isinstance(value, str):
                raise GraphicsError(f"{tpl.name}.{name}: a colour is #RRGGBB or one of {', '.join(PALETTE)}")
            hexv = PALETTE.get(value.lower(), value)
            if not re.fullmatch(r"#[0-9A-Fa-f]{6}", hexv):
                raise GraphicsError(f"{tpl.name}.{name}: {value!r} is not #RRGGBB or one of {', '.join(PALETTE)}")
            env[name] = hexv.upper()
        else:  # number
            if isinstance(value, str):
                if value not in ("@speed", "@altitude"):
                    try:
                        value = float(value)
                    except ValueError:
                        raise GraphicsError(f"{tpl.name}.{name}: a number, \"@speed\" or \"@altitude\"") from None
                else:
                    got = None if tel is None else (tel.speed_kmh if value == "@speed" else tel.altitude_m)
                    if got is None:
                        raise GraphicsError(f"{tpl.name}.{name}: {value} needs GPS telemetry; "
                                            f"{tel.where if tel else 'this reel'} has none (give a number instead)")
                    value = got
            value = float(value)
            if (spec.minimum is not None and value < spec.minimum) or (spec.maximum is not None and value > spec.maximum):
                raise GraphicsError(f"{tpl.name}.{name}: {value:g} is outside {spec.minimum}..{spec.maximum}")
            env[name] = round(value, spec.decimals) if spec.decimals else float(round(value))
            env[f"{name}_text"] = f"{value:.{spec.decimals}f}"
        if spec.font is not None:
            shown = env.get(f"{name}_text", env[name])
            env[f"{name}_w"] = round(text_width(fonts.display if spec.font == "display" else fonts.body,
                                                str(shown), spec.size), 2)
    return env


def canvas(tpl: Template, env: dict) -> tuple[float, float]:
    def dim(v, what):
        x = evaluate(v.strip().removeprefix("{{").removesuffix("}}"), env) if isinstance(v, str) else v
        if not isinstance(x, (int, float)) or not 1 <= x <= 4000:
            raise GraphicsError(f"{tpl.name}: {what} must come out between 1 and 4000 px (got {x!r})")
        return float(x)

    w = dim(tpl.spec.width, "width")
    h = dim(tpl.spec.height, "height")
    return w, h


def filled_svg(tpl: Template, env: dict, size: tuple[float, float], zoom_about: float = 1.0) -> str:
    """The template with every {{expr}} replaced, sanitised again. zoom_about scales the content about the
    canvas centre (pop), keeping the canvas."""
    w, h = size
    text = substitute(tpl.svg, {**env, "W": w, "H": h})
    root = ET.fromstring(sanitize(text))
    root.set("width", f"{w:g}")
    root.set("height", f"{h:g}")
    root.set("viewBox", f"0 0 {w:g} {h:g}")
    if zoom_about != 1.0:
        g = ET.Element(f"{{{SVG_NS}}}g", {"transform": f"translate({w / 2:g} {h / 2:g}) scale({zoom_about:.4f}) "
                                                       f"translate({-w / 2:g} {-h / 2:g})"})
        kids = [c for c in root if not c.tag.endswith("defs")]
        for c in kids:
            root.remove(c)
            g.append(c)
        root.append(g)
    ET.register_namespace("", SVG_NS)
    return ET.tostring(root, encoding="unicode")


def png_size(data: bytes) -> tuple[int, int]:
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise GraphicsError("the renderer did not return a PNG")
    return struct.unpack(">II", data[16:24])


def render_png(svg: str, zoom: float, fonts: GraphicFonts) -> bytes:
    """resvg (resvg-py): no system fonts, no resources dir, no scripts."""
    try:
        import resvg_py
    except ImportError as e:  # pragma: no cover - a core dependency
        raise GraphicsError("resvg-py is not installed (it is a core dependency of editz; reinstall)") from e
    try:
        return bytes(resvg_py.svg_to_bytes(svg_string=svg, zoom=zoom, skip_system_fonts=True,
                                           font_files=[str(fonts.display), str(fonts.body)],
                                           font_family=fonts.family("display")))
    except (ValueError, RuntimeError) as e:
        raise GraphicsError(f"resvg could not render the graphic: {e}") from e


_PROBE_SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4"><rect width="4" height="4" fill="#f00"/></svg>'


def resvg_version() -> str | None:
    """The resvg-py version when it imports AND renders a tiny SVG to PNG, else None.

    The version comes from the module itself first: a standalone (Nuitka) build bundles the extension but not its
    distribution metadata, so `importlib.metadata.version` alone would report a working renderer as missing."""
    try:
        import resvg_py

        png = bytes(resvg_py.svg_to_bytes(svg_string=_PROBE_SVG, skip_system_fonts=True))
        if not png.startswith(b"\x89PNG"):
            return None
        v = getattr(resvg_py, "__version__", None)
        if not v:
            from importlib.metadata import version
            v = version("resvg-py")
        return str(v)
    except Exception:  # noqa: BLE001 - any import/render/metadata failure means "not available"
        return None


# ---- placement ---------------------------------------------------------------------------------------------


def frame_scale(frame: tuple[int, int]) -> float:
    """Template px (1080x1920 reference) -> this format's px, like text sizes."""
    return ass.reference_height(frame) / ass.REFERENCE_HEIGHT


def anchor_box(anchor: str, size: tuple[int, int], rect: SafeRect, frame: tuple[int, int]) -> tuple[int, int]:
    """Top-left corner of a w x h graphic at an anchor inside the safe rect (a margin off its edges)."""
    w, h = size
    m = round(MARGIN * min(frame))
    vert, _, horiz = anchor.partition("-") if "-" in anchor else (anchor, "", anchor)
    if horiz in ("left",):
        x = rect.x0 + m
    elif horiz in ("right",):
        x = rect.x1 - m - w
    else:
        x = (rect.x0 + rect.x1 - w) / 2
    if vert == "top":
        y = rect.y0 + m
    elif vert == "bottom":
        y = rect.y1 - m - h
    else:
        y = (rect.y0 + rect.y1 - h) / 2
    return _clamp(x, y, size, rect)


def _clamp(x: float, y: float, size: tuple[int, int], rect: SafeRect) -> tuple[int, int]:
    w, h = size
    x = min(max(x, rect.x0), max(rect.x0, rect.x1 - w))
    y = min(max(y, rect.y0), max(rect.y0, rect.y1 - h))
    return round(x), round(y)


def point_box(p: Point, size: tuple[int, int], rect: SafeRect, frame: tuple[int, int]) -> tuple[int, int]:
    w, h = size
    return _clamp(p.x * frame[0] - w / 2, p.y * frame[1] - h / 2, size, rect)


# ---- one graphic in one format -----------------------------------------------------------------------------


@dataclass
class Overlay:
    """A rendered graphic for compose: PNG file(s), where and when."""

    graphic: int  # index in plan.graphics
    template: str
    files: list[Path]  # one PNG (static) or a sequence (pop/keyframes), all the same size
    x: int
    y: int
    w: int
    h: int
    start_s: float
    end_s: float
    animation: str
    placement: str
    fps: float = 30.0

    @property
    def box(self) -> tuple[int, int, int, int]:
        return self.x, self.y, self.x + self.w, self.y + self.h


def keyframes_of(g: Graphic, tpl: "Template") -> list:
    """The graphic's own keyframes, else its template's (v2)."""
    return list(g.keyframes) or list(tpl.spec.keyframes)


def _interp_params(g: Graphic, t: float, base: dict, kfs=None) -> dict:
    """Params at t s after the start: keyframe numbers interpolated linearly, other values held."""
    kfs = g.keyframes if kfs is None else kfs
    out = dict(base)
    prev = None
    for k in kfs:
        if k.t <= t:
            out.update(k.params)
            prev = k
        else:
            if prev is not None:
                u = (t - prev.t) / (k.t - prev.t)
                for name, v in k.params.items():
                    a = prev.params.get(name)
                    if isinstance(v, (int, float)) and isinstance(a, (int, float)):
                        out[name] = a + (v - a) * u
            break
    return out


def render_graphic(index: int, g: Graphic, lib: Library, fonts: GraphicFonts, frame: tuple[int, int],
                   rect: SafeRect, fps: float, out_dir: Path, tel: Telemetry | None,
                   choose_anchor=None) -> Overlay:
    """Render one plan graphic for one format into out_dir. choose_anchor(size) -> anchor, for `auto`."""
    tpl = lib.get(g.template)
    kfs = keyframes_of(g, tpl)
    if kfs or g.animation == "pop":
        dur = min(g.end_s - g.start_s, MAX_SEQUENCE_S)
        span = max([k.t for k in kfs] + ([POP_S] if g.animation == "pop" else []))
        n = max(1, min(math.ceil(min(span, dur) * fps) + 1, math.ceil(dur * fps)))
        times = [i / fps for i in range(n)]
    else:
        times = [0.0]
    envs = [resolve_params(tpl, _interp_params(g, t, g.params, kfs), tel, fonts) for t in times]
    size = tuple(max(c) for c in zip(*(canvas(tpl, e) for e in envs)))  # one canvas for the whole sequence
    zoom = frame_scale(frame) * g.scale
    fit = min(1.0, (rect.width - 2 * MARGIN * min(frame)) / (size[0] * zoom),
              (rect.height - 2 * MARGIN * min(frame)) / (size[1] * zoom))
    zoom *= max(fit, 0.05)
    out_dir.mkdir(parents=True, exist_ok=True)
    files, px = [], None
    for i, (t, env) in enumerate(zip(times, envs)):
        about = 1.0
        if g.animation == "pop":
            u = min(1.0, t / POP_S)
            about = 0.8 + 0.2 * (1 - (1 - u) ** 3) + 0.05 * math.sin(math.pi * u)  # ease out with a small overshoot
        data = render_png(filled_svg(tpl, env, size, about), zoom, fonts)
        px = px or png_size(data)
        if png_size(data) != px:
            raise GraphicsError(f"{tpl.name}: frames of one graphic came out different sizes")
        f = out_dir / f"g{index:02d}-{i:05d}.png"
        f.write_bytes(data)
        files.append(f)
    placement = g.placement if g.placement is not None else tpl.spec.anchor
    if placement == "auto":
        placement = choose_anchor(px) if choose_anchor else tpl.spec.anchor
    if isinstance(placement, Point):
        x, y = point_box(placement, px, rect, frame)
        label = "point"
    else:
        x, y = anchor_box(placement, px, rect, frame)
        label = placement
    return Overlay(index, tpl.name, files, x, y, px[0], px[1], g.start_s, g.end_s, g.animation, label, fps)


# ---- ffmpeg ------------------------------------------------------------------------------------------------


def overlay_inputs(ov: Overlay) -> list[str]:
    """ffmpeg input args for an overlay (a looped PNG or a numbered sequence)."""
    dur = ov.end_s - ov.start_s
    if len(ov.files) == 1:
        return ["-loop", "1", "-framerate", f"{ov.fps:g}", "-t", f"{dur:.4f}", "-i", str(ov.files[0])]
    pattern = str(ov.files[0]).replace("-00000.png", "-%05d.png")
    return ["-framerate", f"{ov.fps:g}", "-start_number", "0", "-i", pattern]


def overlay_graph(base: str, ovs: list[Overlay], first_input: int, out: str) -> str:
    """Filter chains putting every overlay on `base` -> `out`, each inside its [start, end) window."""
    if not ovs:
        return f"{base}null{out}"
    parts, cur = [], base
    for k, ov in enumerate(ovs):
        dur = ov.end_s - ov.start_s
        fade = min(FADE_S, dur / 4)
        chain = ["format=rgba"]
        if len(ov.files) > 1:
            chain.append(f"tpad=stop_mode=clone:stop_duration={dur:.4f},trim=duration={dur:.4f}")
        if ov.animation in ("fade", "slide"):
            chain.append(f"fade=t=in:st=0:d={fade:.3f}:alpha=1")
        if ov.animation != "none":
            chain.append(f"fade=t=out:st={dur - fade:.3f}:d={fade:.3f}:alpha=1")
        chain.append(f"setpts=PTS-STARTPTS+{ov.start_s:.4f}/TB")
        parts.append(f"[{first_input + k}:v]{','.join(chain)}[gx{k}]")
        y = f"{ov.y}"
        if ov.animation == "slide":
            rise = max(8, round(ov.h * 0.25))
            y = f"'{ov.y}+{rise}*pow(max(0,1-(t-{ov.start_s:.4f})/{fade:.3f}),2)'"
        nxt = out if k == len(ovs) - 1 else f"[gb{k}]"
        parts.append(f"{cur}[gx{k}]overlay=x={ov.x}:y={y}:eof_action=pass:repeatlast=0:format=auto:"
                     f"enable='between(t,{ov.start_s:.4f},{ov.end_s:.4f})'{nxt}")
        cur = nxt
    return ";".join(parts)


def report_item(ov: Overlay, rect: SafeRect, text_boxes: list[tuple[float, float, tuple]]) -> dict:
    """What compose.json records for QA: where it landed and whether it stays clear of the safe zone's edges."""
    from editz.placement import overlap

    over = [b for s, e, b in text_boxes if s < ov.end_s and ov.start_s < e]
    return {"graphic": ov.graphic, "template": ov.template, "start_s": ov.start_s, "end_s": ov.end_s,
            "placement": ov.placement, "box": list(ov.box), "animation": ov.animation,
            "frames_rendered": len(ov.files), "inside_safe_zone": rect.contains(*ov.box),
            "text_overlap": round(overlap(tuple(ov.box), tuple(over)), 4) if over else 0.0}


def clear_dir(path: Path) -> None:
    if path.is_dir():
        for f in path.iterdir():
            if f.is_file() and not f.is_symlink():
                os.unlink(f)


# ---- telemetry and the reel's overlays -----------------------------------------------------------------------


def telemetry_for(project_root: Path, sid: str, t0: float, t1: float) -> Telemetry:
    """Speed over source seconds [t0, t1], altitude and route of one source, from its GPS telemetry."""
    import numpy as np
    import pyarrow.parquet as pq

    from editz.signals import _signed, load_telemetry

    folder = project_root / "telemetry" / sid
    where = f"source {sid}"
    if not (folder / "gps.parquet").is_file():
        return Telemetry(where=where)
    tel = load_telemetry(folder, t1 + 1.0)
    speed = None
    if tel.speed is not None:
        win = tel.speed[max(0, math.floor(t0)):max(math.floor(t0) + 1, math.ceil(t1))]
        win = win[np.isfinite(win)] if len(win) else win
        speed = float(np.mean(win)) * 3.6 if len(win) else None
    if speed is None and tel.median_speed is not None:
        speed = tel.median_speed * 3.6
    gps = pq.read_table(folder / "gps.parquet").to_pydict()
    altitude, route = None, None
    if gps["timestamp"]:
        lat = _signed(np.array(gps["latitude"]), gps["north_south"], "S")
        lon = _signed(np.array(gps["longitude"]), gps["east_west"], "W")
        ok = (lat != 0) | (lon != 0)
        if ok.any():
            altitude = float(np.median(np.array(gps["altitude"])[ok]))
            pts = list(zip(lon[ok].tolist(), lat[ok].tolist()))
            route = pts if len(pts) >= 2 else None
    return Telemetry(speed, altitude, route, where)


def uses_telemetry(g: Graphic) -> bool:
    values = [*g.params.values(), *(v for k in g.keyframes for v in k.params.values())]
    return any(isinstance(v, str) and v.startswith("@") for v in values)


def telemetry_stamp(project_root: Path, sources: list[str]) -> dict:
    """Content stamps of the GPS files graphics may read (part of compose's fingerprint)."""
    out = {}
    for sid in sorted(set(sources)):
        f = project_root / "telemetry" / sid / "gps.parquet"
        out[sid] = hashlib.sha256(f.read_bytes()).hexdigest()[:16] if f.is_file() else None
    return out


def check_plan_graphics(graphics: list[Graphic], lib: Library, fonts: GraphicFonts, duration_s: float) -> list[str]:
    """Problems with a plan's graphics that need no render (the Director's check_plan uses this)."""
    errors = []
    for i, g in enumerate(graphics):
        where = f"graphic {i} ({g.template})"
        if g.start_s >= duration_s - 1e-6 or g.end_s > duration_s + 1e-6:
            errors.append(f"{where}: {g.start_s:g}-{g.end_s:g}s is not inside the reel ({duration_s:.2f}s)")
        try:
            tpl = lib.get(g.template)
            sample = Telemetry.sample()
            for params in [g.params] + [{**g.params, **k.params} for k in g.keyframes]:
                env = resolve_params(tpl, params, sample, fonts)
                canvas(tpl, env)
        except GraphicsError as e:
            errors.append(f"{where}: {e}")
    return errors
