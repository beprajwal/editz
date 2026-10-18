"""Target platforms and their safe zones ([platforms.<name>.safe_zone] in config.toml).

By default text must fit every selected platform at once, so the usable area is the intersection of their
safe areas: the largest margin on each side. `--platform <name>` uses just that platform's zone.
"""
from dataclasses import dataclass

from editz.config import Config, SafeZone

DEFAULT_TARGETS = ("reels", "shorts", "tiktok")


class PlatformError(Exception):
    pass


def select_platforms(cfg: Config, platforms: str | None = None, platform: str | None = None) -> list[str]:
    """`--platform x` -> [x]; `--platforms a,b` -> [a, b]; neither -> reels, shorts, tiktok (those configured)."""
    if platform and platforms:
        raise PlatformError("give --platform or --platforms, not both")
    names = [platform] if platform else ([n.strip() for n in platforms.split(",") if n.strip()] if platforms
                                         else [n for n in DEFAULT_TARGETS if n in cfg.platforms])
    unknown = [n for n in names if n not in cfg.platforms]
    if unknown or not names:
        raise PlatformError(f"unknown platform(s) {', '.join(unknown) or '(none given)'}; "
                            f"configured: {', '.join(sorted(cfg.platforms))}")
    return list(dict.fromkeys(names))


def intersect(zones: list[SafeZone]) -> SafeZone:
    if not zones:
        raise PlatformError("no safe zones to intersect")
    return SafeZone(**{side: max(getattr(z, side) for z in zones) for side in ("top", "bottom", "left", "right")})


@dataclass(frozen=True)
class SafeRect:
    """The usable area in pixels: x0 <= x < x1, y0 <= y < y1."""

    x0: int
    y0: int
    x1: int
    y1: int

    @property
    def width(self) -> int:
        return self.x1 - self.x0

    @property
    def height(self) -> int:
        return self.y1 - self.y0

    def contains(self, x0: float, y0: float, x1: float, y1: float) -> bool:
        return self.x0 <= x0 and self.y0 <= y0 and x1 <= self.x1 and y1 <= self.y1


def safe_rect(zone: SafeZone, width: int, height: int) -> SafeRect:
    return SafeRect(round(zone.left * width), round(zone.top * height),
                    width - round(zone.right * width), height - round(zone.bottom * height))


def safe_zone_for(cfg: Config, names: list[str]) -> SafeZone:
    return intersect([cfg.platforms[n].safe_zone for n in names])
