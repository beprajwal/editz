"""Target platforms, the formats they take, and their safe zones ([platforms.<name>] in config.toml).

By default text must fit every selected platform at once, so the usable area is the intersection of their
safe areas: the largest margin on each side. `--platform <name>` uses just that platform's zone.

Plan 5: a platform takes one or more formats (`aspects`), with a safe zone per format. One edit can be exported
in several formats; select_outputs() says which platforms export each one, and every zone, cap and file name
is per (platform, format). A platform's own (first) format keeps the plain file name (reels.mp4); another
format gets the slug (feed-1x1.mp4).
"""
from dataclasses import dataclass

from editz.aspects import DEFAULT_ASPECT, slug
from editz.config import Config, SafeZone

DEFAULT_TARGETS = ("reels", "shorts", "tiktok")
# What each format is exported for when no platform is named: its own platforms, else the generic master.
FORMAT_TARGETS: dict[str, tuple[str, ...]] = {"9:16": DEFAULT_TARGETS, "16:9": ("youtube",), "4:5": ("feed",),
                                              "1:1": ("feed",)}
FALLBACK = "master"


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


def takes(cfg: Config, name: str) -> str:
    a = cfg.platforms[name].aspects
    return "any format" if a == "any" else ", ".join(a)


def select_outputs(cfg: Config, aspects: list[str], platforms: str | None = None,
                   platform: str | None = None) -> dict[str, list[str]]:
    """{format: [platform, ...]} for every format. Named platforms export each format they take; every named
    platform must take one of the formats and every format must have a platform (e.g. shorts is 9:16 only).
    Without names: each format's FORMAT_TARGETS (those configured), else `master`."""
    if not aspects:
        raise PlatformError("no output formats")
    if platform or platforms:
        names = select_platforms(cfg, platforms=platforms, platform=platform)
        out = {a: [n for n in names if cfg.platforms[n].supports(a)] for a in aspects}
        idle = [n for n in names if not any(n in v for v in out.values())]
        if idle:
            raise PlatformError(f"{'; '.join(f'{n} takes {takes(cfg, n)}' for n in idle)}: none of the formats "
                                f"{', '.join(aspects)} (drop it, or add a format it takes)")
    else:
        out = {}
        for a in aspects:
            own = [n for n in FORMAT_TARGETS.get(a, ()) if n in cfg.platforms and cfg.platforms[n].supports(a)]
            fallback = [FALLBACK] if FALLBACK in cfg.platforms and cfg.platforms[FALLBACK].supports(a) else []
            out[a] = own or fallback
    bare = [a for a, v in out.items() if not v]
    if bare:
        hint = {a: [n for n in sorted(cfg.platforms) if cfg.platforms[n].supports(a)] for a in bare}
        raise PlatformError("no selected platform takes " + "; ".join(
            f"{a} (these do: {', '.join(h) or 'none configured'})" for a, h in hint.items()))
    return out


def shortest_cap(cfg: Config, outputs: dict[str, list[str]]) -> float:
    """The shortest duration cap of every selected (format, platform)."""
    return min(cfg.platforms[n].max_duration_s for names in outputs.values() for n in names)


def output_key(cfg: Config, name: str, aspect: str) -> str:
    """export.json's key for (platform, format): 'reels' (its own format), 'feed-1x1', 'master-4x3'."""
    return name if cfg.platforms[name].native(aspect) else f"{name}-{slug(aspect)}"


def output_stem(cfg: Config, name: str, aspect: str) -> str:
    """The file name stem: the preset's filename (default: the platform), plus the slug off its own format."""
    stem = cfg.platforms[name].filename or name
    return stem if cfg.platforms[name].native(aspect) else f"{stem}-{slug(aspect)}"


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


def safe_zone_for(cfg: Config, names: list[str], aspect: str = DEFAULT_ASPECT) -> SafeZone:
    """The intersection of these platforms' safe zones at one format."""
    try:
        return intersect([cfg.platforms[n].zone(aspect) for n in names])
    except ValueError as e:
        raise PlatformError(str(e)) from e
