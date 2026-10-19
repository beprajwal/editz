import pytest

from editz.config import Config, PlatformConfig, SafeZone
from editz.platforms import PlatformError, intersect, safe_rect, safe_zone_for, select_platforms


def test_select_platforms():
    cfg = Config()
    assert select_platforms(cfg) == ["reels", "shorts", "tiktok"]
    assert select_platforms(cfg, platforms="tiktok, reels,tiktok") == ["tiktok", "reels"]
    assert select_platforms(cfg, platform="shorts") == ["shorts"]
    with pytest.raises(PlatformError, match="unknown platform.*snapchat.*configured: feed, master, reels, shorts, tiktok, youtube"):
        select_platforms(cfg, platforms="snapchat")
    with pytest.raises(PlatformError, match="not both"):
        select_platforms(cfg, platforms="reels", platform="reels")


def test_default_intersection_matches_spec():
    """Spec: avoid roughly the top 14%, bottom 22% and right 15%."""
    zone = safe_zone_for(Config(), ["reels", "shorts", "tiktok"])
    assert zone == SafeZone(top=0.14, bottom=0.22, left=0.06, right=0.15)
    rect = safe_rect(zone, 1080, 1920)
    assert (rect.x0, rect.y0, rect.x1, rect.y1) == (65, 269, 918, 1498)
    assert (rect.width, rect.height) == (853, 1229)
    assert rect.contains(65, 269, 918, 1498) and not rect.contains(60, 300, 900, 1400)


def test_single_platform_zone_and_custom():
    cfg = Config(platforms={"square": PlatformConfig(safe_zone=SafeZone(top=0, bottom=0, left=0, right=0))})
    assert "reels" in cfg.platforms  # defaults survive a custom platform
    assert safe_zone_for(cfg, ["reels"]).top == 0.12
    assert intersect([cfg.platforms["square"].safe_zone]).right == 0
    with pytest.raises(PlatformError):
        intersect([])
