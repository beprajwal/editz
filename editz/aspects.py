"""Output formats ("aspects"): 9:16 is the default; 16:9, 4:5, 1:1, 4:3 and any custom W:H also work.

An aspect is written "W:H" (width:height), each side 1..99, with a ratio between 1:3 and 3:1; it is stored in
lowest terms, so "32:18" is "16:9" and "21:9" is "7:3" (one key per format). Its pixel size is its
[output.sizes] entry (defaults below), else derived: the short side is [output] short_side (1080) and the long
side follows the ratio, rounded to an even number.
Folders and file names use the slug ("16x9"), since ":" is not portable in paths.
"""
import math
import re
from typing import Annotated

from pydantic import AfterValidator, BeforeValidator, StringConstraints

DEFAULT_ASPECT = "9:16"
DEFAULT_SIZES: dict[str, tuple[int, int]] = {
    "9:16": (1080, 1920), "16:9": (1920, 1080), "4:5": (1080, 1350), "1:1": (1080, 1080), "4:3": (1440, 1080),
}
MIN_RATIO, MAX_RATIO = 1 / 3, 3.0
MIN_SIDE, MAX_SIDE = 64, 4096  # pixels, each side of an output frame (even)
SIZE_TOLERANCE = 0.01  # a size may differ from its aspect's exact ratio by 1% (even-pixel rounding)


class AspectError(ValueError):
    pass


def parse_aspect(text: str) -> tuple[int, int]:
    """'16:9' -> (16, 9) and '21:9' -> (7, 3): lowest terms, ratio 1:3..3:1."""
    m = re.fullmatch(r"([1-9][0-9]?):([1-9][0-9]?)", text.strip()) if isinstance(text, str) else None
    if not m:
        raise AspectError(f"an aspect looks like 9:16 or 16:9 (width:height, whole numbers 1-99), got {text!r}")
    w, h = int(m[1]), int(m[2])
    g = math.gcd(w, h)
    w, h = w // g, h // g
    if not MIN_RATIO <= w / h <= MAX_RATIO:
        raise AspectError(f"aspect {w}:{h} is too extreme (width/height must be between 1:3 and 3:1)")
    return w, h


def check_aspect(text: str) -> str:
    w, h = parse_aspect(text)
    return f"{w}:{h}"


Aspect = Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]?:[1-9][0-9]?$"), AfterValidator(check_aspect)]


def slug(aspect: str) -> str:
    """'16:9' -> '16x9' (folder and file names)."""
    return aspect.replace(":", "x")


def ratio(aspect: str) -> float:
    w, h = parse_aspect(aspect)
    return w / h


def parse_aspects(text: str) -> list[str]:
    """'9:16, 16:9,9:16' -> ['9:16', '16:9'] (order kept, repeats dropped)."""
    out = [check_aspect(p) for p in text.split(",") if p.strip()]
    if not out:
        raise AspectError("give at least one aspect, e.g. 9:16,16:9")
    return list(dict.fromkeys(out))


def derived_size(aspect: str, short_side: int) -> tuple[int, int]:
    """A size for an aspect without a table entry: short side `short_side`, long side even."""
    w, h = parse_aspect(aspect)
    long = max(2, round(short_side * max(w, h) / min(w, h) / 2) * 2)
    return (long, short_side) if w >= h else (short_side, long)


def _parse_size(value):
    if isinstance(value, str):
        m = re.fullmatch(r"(\d+)x(\d+)", value.strip())
        if not m:
            raise ValueError(f"a size looks like 1080x1920, got {value!r}")
        return int(m[1]), int(m[2])
    return value


def _check_size(value: tuple[int, int]) -> tuple[int, int]:
    w, h = value
    for side in (w, h):
        if side % 2 or not MIN_SIDE <= side <= MAX_SIDE:
            raise ValueError(f"size {w}x{h}: each side must be even and {MIN_SIDE}..{MAX_SIDE} px")
    return w, h


Size = Annotated[tuple[int, int], BeforeValidator(_parse_size), AfterValidator(_check_size)]


def fit_long(size: tuple[int, int], long: int) -> tuple[int, int]:
    """Scale a frame size so its long side is `long` (even sides): preview and agent-view sizes."""
    w, h = size
    k = long / max(w, h)
    return max(2, round(w * k / 2) * 2), max(2, round(h * k / 2) * 2)


def check_size_matches(aspect: str, size: tuple[int, int]) -> None:
    w, h = size
    if abs((w / h) / ratio(aspect) - 1) > SIZE_TOLERANCE:
        raise ValueError(f"size {w}x{h} is not {aspect} (ratio {w / h:.4f}, want {ratio(aspect):.4f})")
