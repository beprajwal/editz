import pytest

from editz.config import Config, PlatformConfig, SafeZone
from editz.platforms import (PlatformError, intersect, output_key, output_stem, safe_rect, safe_zone_for,
                             select_outputs, select_platforms, shortest_cap)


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


def test_outputs_per_format_by_default():
    cfg = Config()
    assert select_outputs(cfg, ["9:16"]) == {"9:16": ["reels", "shorts", "tiktok"]}
    assert select_outputs(cfg, ["9:16", "16:9", "4:5", "1:1", "4:3"]) == {
        "9:16": ["reels", "shorts", "tiktok"], "16:9": ["youtube"], "4:5": ["feed"], "1:1": ["feed"],
        "4:3": ["master"]}
    assert shortest_cap(cfg, select_outputs(cfg, ["9:16", "4:5"])) == 140.0


def test_named_platforms_must_fit_the_formats():
    cfg = Config()
    assert select_outputs(cfg, ["9:16", "16:9"], platforms="reels,youtube,master") == {
        "9:16": ["reels", "master"], "16:9": ["youtube", "master"]}
    with pytest.raises(PlatformError, match=r"shorts takes 9:16: none of the formats 16:9"):
        select_outputs(cfg, ["16:9"], platforms="youtube,shorts")
    with pytest.raises(PlatformError, match=r"no selected platform takes 4:5 \(these do: feed, master\)"):
        select_outputs(cfg, ["9:16", "4:5"], platform="reels")
    with pytest.raises(PlatformError, match="no output formats"):
        select_outputs(cfg, [])


def test_zones_names_and_files_per_format():
    cfg = Config(platforms={"feed": {"filename": "post"}})
    assert safe_zone_for(cfg, ["youtube", "master"], "16:9") == SafeZone(top=0.05, bottom=0.12, left=0.05, right=0.05)
    assert safe_zone_for(cfg, ["feed"], "1:1").left == 0.05
    with pytest.raises(PlatformError, match="takes 9:16, not 4:5"):
        safe_zone_for(cfg, ["reels"], "4:5")
    assert [output_key(cfg, n, a) for n, a in (("reels", "9:16"), ("feed", "4:5"), ("feed", "1:1"),
                                               ("master", "4:3"))] == ["reels", "feed", "feed-1x1", "master-4x3"]
    assert [output_stem(cfg, "feed", a) for a in ("4:5", "1:1")] == ["post", "post-1x1"]
