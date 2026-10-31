"""Looks: an ffmpeg colour chain (baked into a .cube) plus grain and vignette (applied live).

The colour part always runs in one canonical order and pixel format, so a look means the same thing whether it
is baked (bake-lut), previewed (grade-preview) or applied (grade):

    format=yuv444p, eq, hue, format=gbrp16le, colorbalance, curves

`eq` only works on 8-bit YUV and `hue` on YUV, so they run first in yuv444p (never 4:2:0: chroma subsampling
would mix neighbouring LUT cells); `colorbalance` and `curves` run in 16-bit RGB. Parts left at their
defaults are left out, and so are the format conversions they would need.
"""
import hashlib
import math
import re
from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from editz.stitch import ColorParams

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_TAG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")


class LookError(Exception):
    pass


def slugify(text: str) -> str:
    """'Warm Film #2' -> 'warm-film-2'. The result still has to pass validate_look_name."""
    return re.sub(r"[^a-z0-9]+", "-", text.strip().lower()).strip("-")[:64].rstrip("-")


def validate_look_name(name: str) -> str:
    """Look names become file names in the library (luts/<name>.cube), so they are lowercase slugs."""
    if not _NAME_RE.match(name):
        raise ValueError(f"invalid look name {name!r}: lowercase letters, digits and '-', starting with a "
                         f"letter/digit, at most 64 (try {slugify(name)!r})")
    return name


def _tag(tag: str) -> str:
    if not _TAG_RE.match(tag):
        raise ValueError(f"invalid tag {tag!r}: lowercase letters, digits and '-' (max 32)")
    return tag


LookName = Annotated[str, AfterValidator(validate_look_name)]
Tag = Annotated[str, AfterValidator(_tag)]


class Eq(BaseModel):
    model_config = ConfigDict(extra="forbid")

    brightness: float = Field(0.0, ge=-0.3, le=0.3)
    contrast: float = Field(1.0, ge=0.5, le=2.0)
    saturation: float = Field(1.0, ge=0.0, le=2.5)
    gamma: float = Field(1.0, ge=0.5, le=2.0)


Shift = Annotated[float, Field(ge=-0.5, le=0.5)]


class Rgb(BaseModel):
    model_config = ConfigDict(extra="forbid")

    r: Shift = 0.0
    g: Shift = 0.0
    b: Shift = 0.0


class ColorBalance(BaseModel):
    """ffmpeg colorbalance: per-range r/g/b shifts (ffmpeg allows +-1; looks stay within +-0.5).

    Measured on ffmpeg 9.0.1 (a +0.3 shift on a grey ramp): `shadows` acts fully below lightness 0.1 and fades
    out by 0.25, `midtones` peaks at 0.25 and fades out by 0.4, `highlights` acts from 0.3 up. So "midtones"
    are darker than the name suggests; the Colorist should judge on previews, not the names.
    """

    model_config = ConfigDict(extra="forbid")

    shadows: Rgb = Rgb()
    midtones: Rgb = Rgb()
    highlights: Rgb = Rgb()
    # kept for old looks; NOT passed to ffmpeg: colorbalance's pl=1 turns any colour with a channel at full scale
    # grey (ffmpeg 9.0.2: a clear sky at (115, 187, 255) after a saturation boost -> (183, 183, 183)), which
    # posterised every blue sky of the owner's ride reel. The shifts here are small enough not to need it.
    preserve_lightness: bool = False


CurvePreset = Literal[
    "color_negative", "cross_process", "darker", "increase_contrast", "lighter",
    "linear_contrast", "medium_contrast", "negative", "strong_contrast", "vintage",
]
Unit = Annotated[float, Field(ge=0.0, le=1.0)]
Points = Annotated[list[tuple[Unit, Unit]], Field(min_length=2, max_length=16)]


def _increasing(points: list[tuple[float, float]] | None) -> list[tuple[float, float]] | None:
    if points is not None and any(b[0] <= a[0] for a, b in zip(points, points[1:])):
        raise ValueError("curve points need strictly increasing x")
    return points


CurvePoints = Annotated[Points | None, AfterValidator(_increasing)]


class Curves(BaseModel):
    """Either an ffmpeg preset or explicit [x, y] points per channel (0..1), not both."""

    model_config = ConfigDict(extra="forbid")

    preset: CurvePreset | None = None
    master: CurvePoints = None
    red: CurvePoints = None
    green: CurvePoints = None
    blue: CurvePoints = None

    @model_validator(mode="after")
    def _one_kind(self) -> "Curves":
        if self.preset and any(getattr(self, c) for c in ("master", "red", "green", "blue")):
            raise ValueError("give a curves preset or points, not both")
        return self


class Hue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shift: float = Field(0.0, ge=-180.0, le=180.0)  # degrees
    saturation: float = Field(1.0, ge=0.0, le=2.5)


class Colour(BaseModel):
    """Everything that can be baked into a 3D LUT."""

    model_config = ConfigDict(extra="forbid")

    eq: Eq = Eq()
    hue: Hue = Hue()
    colorbalance: ColorBalance = ColorBalance()
    curves: Curves = Curves()


class Finish(BaseModel):
    """What a LUT can't hold: it depends on position (vignette) or changes per frame (grain)."""

    model_config = ConfigDict(extra="forbid")

    grain: int = Field(0, ge=0, le=40)  # ffmpeg noise strength on luma (0 = off)
    vignette: float = Field(0.0, ge=0.0, le=math.pi / 2)  # ffmpeg vignette lens angle in radians (0 = off)


class LookSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project: str | None = None
    reel: int | None = None


class Look(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: LookName
    tags: Annotated[list[Tag], Field(max_length=12)] = []
    colour: Colour = Colour()
    finish: Finish = Finish()
    source: LookSource = LookSource()
    created_at: datetime | None = None
    note: Annotated[str, Field(max_length=200)] = ""


def _num(x: float) -> str:
    return f"{x:.6g}"


def _points(points: list[tuple[float, float]]) -> str:
    return " ".join(f"{_num(x)}/{_num(y)}" for x, y in points)


def eq_filter(eq: Eq) -> str:
    if eq == Eq():
        return ""
    return (f"eq=brightness={_num(eq.brightness)}:contrast={_num(eq.contrast)}:"
            f"saturation={_num(eq.saturation)}:gamma={_num(eq.gamma)}")


def hue_filter(hue: Hue) -> str:
    return "" if hue == Hue() else f"hue=h={_num(hue.shift)}:s={_num(hue.saturation)}"


def colorbalance_filter(cb: ColorBalance) -> str:
    if cb.model_copy(update={"preserve_lightness": False}) == ColorBalance():
        return ""
    parts = []
    for prefix, rgb in (("s", cb.shadows), ("m", cb.midtones), ("h", cb.highlights)):
        for ch in "rgb":
            v = getattr(rgb, ch)
            if v:
                parts.append(f"{ch}{prefix}={_num(v)}")
    return "colorbalance=" + ":".join(parts)


def curves_filter(curves: Curves) -> str:
    if curves.preset:
        return f"curves=preset={curves.preset}"
    parts = [f"{key}='{_points(pts)}'" for key, pts in
             (("master", curves.master), ("red", curves.red), ("green", curves.green), ("blue", curves.blue)) if pts]
    return "curves=" + ":".join(parts) if parts else ""


def colour_filter(colour: Colour) -> str:
    """The colour part of a look as an ffmpeg filter chain ('' for the identity look)."""
    yuv = [f for f in (eq_filter(colour.eq), hue_filter(colour.hue)) if f]
    rgb = [f for f in (colorbalance_filter(colour.colorbalance), curves_filter(colour.curves)) if f]
    parts = (["format=yuv444p", *yuv] if yuv else []) + (["format=gbrp16le", *rgb] if rgb else [])
    return ",".join(parts)


def finish_filter(finish: Finish, seed: int) -> str:
    """Grain then vignette, on 4:4:4 YUV so the grain is on luma only. Same seed -> same grain, every run."""
    parts = []
    if finish.grain:
        parts.append(f"noise=c0s={finish.grain}:c0f=t+u:all_seed={seed}")
    if finish.vignette:
        parts.append(f"vignette=angle={_num(finish.vignette)}")
    return ",".join(["format=yuv444p", *parts]) if parts else ""


def base_colour_filter(c: ColorParams) -> str:
    """An ffmpeg APPROXIMATION of MediaSDK's base colour params (Colorist pass 1).

    MediaSDK applies these inside the SDK at stitch time with its own (unpublished) maths, so this is only a
    stand-in for judging direction and rough strength on proxy stills; the real result exists only after
    `editz stitch-frames`. Each -100..100 param maps to one ffmpeg control:

      exposure   -> exposure EV = value/50 (+-2 stops)       contrast   -> eq contrast 1 + value/200
      brightness -> eq brightness value/500 (+-0.2)          saturation -> eq saturation 1 + value/100
      shadows    -> curves point (0.25, 0.25 + value/1000)   highlights -> curves point (0.75, 0.75 + value/1000)
      blackpoint -> curves start: >0 crushes to (value/700, 0), <0 lifts to (0, -value/700)
      vibrance   -> vibrance intensity value/100             definition -> unsharp 13x13 luma amount value/125
      warmth     -> colorchannelmixer red x(1 + value/500), blue x(1 - value/500)
      tint       -> colorchannelmixer green x(1 - value/500) (positive tint = magenta, as in photo editors)
    """
    parts: list[str] = []
    if c.exposure:
        parts.append(f"format=gbrpf32le,exposure=exposure={_num(c.exposure / 50)}")
    eq = Eq(contrast=1 + c.contrast / 200, brightness=c.brightness / 500, saturation=1 + c.saturation / 100)
    if (f := eq_filter(eq)):
        parts += ["format=yuv444p", f]
    pts = [(c.blackpoint / 700, 0.0) if c.blackpoint > 0 else (0.0, -c.blackpoint / 700)]
    if c.shadows:
        pts.append((0.25, 0.25 + c.shadows / 1000))
    if c.highlights:
        pts.append((0.75, 0.75 + c.highlights / 1000))
    pts.append((1.0, 1.0))
    rgb: list[str] = []
    if c.blackpoint or c.shadows or c.highlights:
        rgb.append(f"curves=master='{_points(pts)}'")
    if c.warmth or c.tint:
        rgb.append(f"colorchannelmixer=rr={_num(1 + c.warmth / 500)}:gg={_num(1 - c.tint / 500)}:"
                   f"bb={_num(1 - c.warmth / 500)}")
    if c.vibrance:
        rgb.append(f"vibrance=intensity={_num(c.vibrance / 100)}")
    if rgb:
        parts += ["format=gbrp16le", *rgb]
    if c.definition:
        parts += ["format=yuv444p", f"unsharp=13:13:{_num(c.definition / 125)}:5:5:0"]
    return ",".join(parts)


def look_seed(name: str, salt: str = "") -> int:
    """A stable grain seed for a look (and e.g. a reel), so re-renders are bit-identical."""
    return int.from_bytes(hashlib.sha256(f"{name}\0{salt}".encode()).digest()[:4], "big") & 0x7FFFFFFF
