"""Pick a legible text colour from the pixels behind the text (WCAG 2.x relative luminance and contrast ratio).

The ratio is (L_light + 0.05) / (L_dark + 0.05), 1..21; WCAG asks 4.5 for body text. Video text sits on busy
backgrounds, so each candidate colour is judged against the worst part of its background: white text against
the 90th-percentile (brightest) luminance, dark text against the 10th-percentile (darkest). If neither reaches
the minimum, the text gets a semi-opaque box in the opposite colour and the ratio is recomputed against the box
blended over the background.
"""
from dataclasses import asdict, dataclass

import numpy as np

LIGHT = (1.0, 1.0, 1.0)
DARK = (0.0627, 0.0627, 0.0627)  # #101010
BOX_OPACITY = 0.75


def linear(rgb: np.ndarray) -> np.ndarray:
    """sRGB 0..1 -> linear light."""
    rgb = np.asarray(rgb, dtype=np.float64)
    return np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)


def encode(lin: float) -> float:
    """Linear light -> sRGB 0..1 (inverse of linear)."""
    lin = float(np.clip(lin, 0.0, 1.0))
    return 12.92 * lin if lin <= 0.0031308 else 1.055 * lin ** (1 / 2.4) - 0.055


def luminance(rgb: np.ndarray) -> np.ndarray:
    """WCAG relative luminance of sRGB 0..1 values (last axis = r, g, b)."""
    lin = linear(rgb)
    return lin[..., 0] * 0.2126 + lin[..., 1] * 0.7152 + lin[..., 2] * 0.0722


def contrast_ratio(l1: float, l2: float) -> float:
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def hex_colour(rgb: tuple[float, float, float]) -> str:
    return "#" + "".join(f"{round(c * 255):02X}" for c in rgb)


@dataclass(frozen=True)
class ContrastPick:
    text: str  # "#RRGGBB"
    outline: str  # the opposite colour, for outline / shadow / box
    background_luminance: float  # mean luminance behind the text
    worst_luminance: float  # the percentile the chosen colour was judged against
    contrast_ratio: float  # text vs worst background (vs the box when boxed)
    box: bool  # True when a box was needed (or forced) to reach the minimum

    def as_dict(self) -> dict:
        return {k: round(v, 3) if isinstance(v, float) else v for k, v in asdict(self).items()}


def pick(region: np.ndarray, min_ratio: float = 4.5, box: bool | None = None) -> ContrastPick:
    """Choose light or dark text for the (h, w, 3) sRGB 0..1 pixels behind it.

    box=None: add a box only if needed; True/False forces it on/off (the ratio is still reported honestly).
    """
    lum = luminance(region.reshape(-1, 3))
    mean, lo, hi = float(lum.mean()), float(np.percentile(lum, 10)), float(np.percentile(lum, 90))
    l_light, l_dark = float(luminance(np.array(LIGHT))), float(luminance(np.array(DARK)))
    light_ratio, dark_ratio = contrast_ratio(l_light, hi), contrast_ratio(l_dark, lo)
    use_light = light_ratio >= dark_ratio
    text, other = (LIGHT, DARK) if use_light else (DARK, LIGHT)
    worst = hi if use_light else lo
    ratio = light_ratio if use_light else dark_ratio
    boxed = ratio < min_ratio if box is None else box
    if boxed:  # the box (opposite colour at BOX_OPACITY) blended over the worst background, as libass does:
        # in gamma-encoded sRGB, not in linear light
        other_enc = float(other[0])
        bg_enc = float(encode(worst))
        blended = BOX_OPACITY * other_enc + (1 - BOX_OPACITY) * bg_enc
        ratio = contrast_ratio(float(luminance(np.array(text))), float(linear(np.array(blended))))
    return ContrastPick(hex_colour(text), hex_colour(other), mean, worst, ratio, boxed)
