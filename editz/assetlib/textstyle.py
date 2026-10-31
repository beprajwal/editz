"""Text-style assets (spec §6.3): a whitelisted ASS override-tag animation program, compiled by editz.

`style.json` holds optional CueStyle fields (preset, size, weight) and an `animation` program: at most 12
keyframes, each a time in ms (relative to the line, or to each word with `per: "word"`) and values for a closed
set of override tags with numeric bounds. editz writes the ASS itself: the first keyframe becomes the start
tags, every later one a `\\t(t0,t1[,accel],...)`. Motion (`move`) and the clip window (`clip`) are given relative
to the laid-out text block and become `\\move` / `\\clip(rect)` in frame pixels. No free ASS text is ever
accepted: no `\\p` drawing, no `\\fn` (fonts come from the reel's pair), no `\\r`, no strings at all.

Built-in animations (pop, slide, fade, typewriter, words, bounce, mask) are seeded as package assets named
`text-<name>` with engine `builtin`; they lower to the native `CueStyle.animation` and render byte-identically.
"""
import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

STRICT = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
NATIVE = ("pop", "slide", "fade", "typewriter", "words", "bounce", "mask")
MAX_KEYFRAMES = 12
MAX_MS = 5000

Scale = Annotated[float, Field(ge=0, le=400)]
Angle = Annotated[float, Field(ge=-360, le=360)]
Alpha = Annotated[int, Field(ge=0, le=255)]
Soft = Annotated[float, Field(ge=0, le=20)]
Share = Annotated[float, Field(ge=0, le=1)]
Offset = Annotated[float, Field(ge=-400, le=400)]  # px at a 1080 short side


class Rect(BaseModel):
    """A clip window as fractions of the text block's box (0,0 top left)."""

    model_config = STRICT
    x0: Share = 0.0
    y0: Share = 0.0
    x1: Share = 1.0
    y1: Share = 1.0

    @model_validator(mode="after")
    def _order(self):
        if self.x1 < self.x0 or self.y1 < self.y0:
            raise ValueError("clip rect corners must be ordered")
        return self


class Tags(BaseModel):
    """The whitelisted override tags (spec §6.3) with bounds; None = unchanged."""

    model_config = STRICT
    fscx: Scale | None = None
    fscy: Scale | None = None
    frz: Angle | None = None
    frx: Angle | None = None
    fry: Angle | None = None
    alpha: Alpha | None = None
    a1: Alpha | None = None  # \1a .. \4a
    a2: Alpha | None = None
    a3: Alpha | None = None
    a4: Alpha | None = None
    blur: Soft | None = None
    bord: Soft | None = None
    shad: Soft | None = None
    fsp: Annotated[float, Field(ge=-20, le=50)] | None = None
    move: tuple[Offset, Offset] | None = None  # (dx, dy) of the block from its laid-out position
    clip: Rect | None = None
    org: tuple[Offset, Offset] | None = None  # rotation origin relative to the block's centre


class Keyframe(BaseModel):
    model_config = STRICT
    t_ms: Annotated[int, Field(ge=0, le=MAX_MS)]
    tags: Tags
    accel: Annotated[float, Field(gt=0, le=10)] = 1.0  # \t acceleration into this keyframe


class Program(BaseModel):
    model_config = STRICT
    per: Literal["line", "word"] = "line"
    stagger_ms: Annotated[int, Field(ge=0, le=1000)] = 0  # per word: each word starts this much later
    keyframes: Annotated[list[Keyframe], Field(min_length=1, max_length=MAX_KEYFRAMES)]

    @model_validator(mode="after")
    def _ordered(self):
        times = [k.t_ms for k in self.keyframes]
        if any(b <= a for a, b in zip(times, times[1:])):
            raise ValueError("keyframe times must strictly increase")
        if self.per == "word" and any(k.tags.move is not None or k.tags.clip is not None or k.tags.org is not None
                                      for k in self.keyframes):
            raise ValueError("move, clip and org act on the whole line; use per: line")
        moves = [k for k in self.keyframes if k.tags.move is not None]
        if moves and self.keyframes[0].tags.move is None:
            raise ValueError("a moving style gives move in its first keyframe")
        return self


class TextStyleSpec(BaseModel):
    model_config = STRICT
    preset: Literal["auto", "outline", "shadow", "box"] | None = None
    size: Annotated[int, Field(ge=8, le=400)] | None = None
    weight: Annotated[int, Field(ge=100, le=900)] | None = None
    animation: Program


def _num(v: float) -> str:
    return f"{round(v, 3):g}"


def _alpha(v: int) -> str:
    return f"&H{v:02X}&"


_SIMPLE = (("fscx", "fscx"), ("fscy", "fscy"), ("frz", "frz"), ("frx", "frx"), ("fry", "fry"), ("blur", "blur"),
           ("bord", "bord"), ("shad", "shad"), ("fsp", "fsp"))


def _tag_text(tags: Tags, box, scale: float) -> str:
    out = []
    for field, name in _SIMPLE:
        value = getattr(tags, field)
        if value is not None:
            out.append(f"\\{name}{_num(value * scale if field in ('bord', 'shad', 'fsp', 'blur') else value)}")
    if tags.alpha is not None:
        out.append(f"\\alpha{_alpha(tags.alpha)}")
    for i in range(1, 5):
        value = getattr(tags, f"a{i}")
        if value is not None:
            out.append(f"\\{i}a{_alpha(value)}")
    if tags.clip is not None and box is not None:
        x0, y0, x1, y1 = box
        w, h = x1 - x0, y1 - y0
        r = tags.clip
        out.append(f"\\clip({round(x0 + r.x0 * w)},{round(y0 + r.y0 * h)},{round(x0 + r.x1 * w)},"
                   f"{round(y0 + r.y1 * h)})")
    return "".join(out)


def compile_tags(program: Program, x: float, y: float, box, scale: float = 1.0, offset_ms: int = 0) -> str:
    """The override tags (without braces) for a block laid out at (x, y) with box (x0, y0, x1, y1).
    `scale` maps px@1080 values (move, org, borders) to the frame; `offset_ms` delays the whole program."""
    first, rest = program.keyframes[0], program.keyframes[1:]
    head = []
    moves = [k for k in program.keyframes if k.tags.move is not None]
    if moves:
        a, b = moves[0], moves[-1]
        head.append(f"\\move({_num(x + a.tags.move[0] * scale)},{_num(y + a.tags.move[1] * scale)},"
                    f"{_num(x + b.tags.move[0] * scale)},{_num(y + b.tags.move[1] * scale)},"
                    f"{a.t_ms + offset_ms},{b.t_ms + offset_ms})")
    elif box is not None:
        head.append(f"\\pos({_num(x)},{_num(y)})")
    org = next((k.tags.org for k in program.keyframes if k.tags.org is not None), None)
    if org is not None:
        head.append(f"\\org({_num(x + org[0] * scale)},{_num(y + org[1] * scale)})")
    head.append(_tag_text(first.tags.model_copy(update={"move": None, "org": None}), box, scale))
    prev = first.t_ms
    for k in rest:
        body = _tag_text(k.tags.model_copy(update={"move": None, "org": None}), box, scale)
        if body:
            accel = "" if k.accel == 1.0 else f"{_num(k.accel)},"
            head.append(f"\\t({prev + offset_ms},{k.t_ms + offset_ms},{accel}{body})")
        prev = k.t_ms
    return "".join(head)


def compile_event(program: Program, laid, scale: float) -> tuple[str, str]:
    """(line tags, text) for an ass.Event: per line one program; per word a program per word, staggered."""
    text = r"\N".join(laid.lines)
    if program.per == "line":
        return compile_tags(program, laid.x, laid.y, laid.box, scale), text
    parts, k = [], 0
    for i, line in enumerate(laid.lines):
        if i:
            parts.append(r"\N")
        for j, word in enumerate(w for w in line.split(" ") if w):
            tags = compile_tags(program, laid.x, laid.y, None, scale, k * program.stagger_ms)
            parts.append(("" if j == 0 else " ") + f"{{{tags}}}{word}")
            k += 1
    return f"\\pos({_num(laid.x)},{_num(laid.y)})", "".join(parts)


def load_spec(payload) -> TextStyleSpec:
    return TextStyleSpec.model_validate_json(payload["style.json"])


def text_programs(assets) -> dict:
    """Pinned ref -> Program for the authored text styles an expansion resolved (built-ins lower to native)."""
    return {ref: load_spec(asset.payload()).animation for ref, asset in (assets or {}).items()
            if asset.manifest.kind == "text-style" and asset.manifest.engine == "ass"}


def validate_text_style(manifest, payload) -> dict:
    """G0 (schema, whitelist, bounds, a compile on a reference layout); the program is plain ASS override tags
    that libass renders at compose, like the native presets, so the render gates don't apply."""
    from editz import __version__
    na = {"passed": True, "status": "not-applicable",
          "reason": "bounded ASS override tags compiled by editz; libass renders them at compose"}
    gates = {f"G{i}": dict(na) for i in range(11)}
    try:
        if manifest.engine == "builtin":
            primitive = json.loads(payload["builtin.json"])["primitive"]
            if primitive not in NATIVE:
                raise ValueError(f"unknown native animation {primitive}")
        else:
            if set(payload) != {"style.json"} or manifest.params:
                raise ValueError("a text style is exactly style.json, without params")
            spec = load_spec(payload)
            from types import SimpleNamespace
            laid = SimpleNamespace(lines=["REFERENCE TEXT", "two lines"], x=540.0, y=960.0,
                                   box=(240.0, 860.0, 840.0, 1060.0))
            compile_event(spec.animation, laid, 1.0)
        gates["G0"] = {"passed": True}
    except (ValueError, KeyError) as exc:
        gates["G0"] = {"passed": False, "reason": str(exc)[:2000]}
    gates["G10"] = {"passed": True, "status": "not-applicable" if manifest.engine == "ass" else "package-baseline",
                    "reason": "previewed on real frames at checkpoint 1 (text_preview) and checkpoint 2"}
    return {"content_sha256": manifest.content_sha256, "passed": gates["G0"]["passed"], "gates": gates,
            "flags": [], "editz_version": __version__, "ffmpeg_version": None, "render_version": "text-style-v1"}
