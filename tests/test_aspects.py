from pathlib import Path

import pytest
from pydantic import ValidationError

from editz.aspects import AspectError, check_aspect, derived_size, parse_aspects, slug
from editz.config import Config, OutputConfig, PlatformConfig, SafeZone, load_config

ZONE = SafeZone(top=0.1, bottom=0.1, left=0.1, right=0.1)


def test_aspects_are_checked_and_normalised():
    assert [check_aspect(a) for a in ("9:16", "16:9", "4:5", "1:1", "4:3")] == ["9:16", "16:9", "4:5", "1:1", "4:3"]
    assert check_aspect("32:18") == "16:9" and check_aspect("21:9") == "7:3"  # one key per format
    assert parse_aspects("9:16, 16:9,9:16,4:5") == ["9:16", "16:9", "4:5"]
    assert slug("16:9") == "16x9"
    for bad in ("16x9", "0:9", "16:", "100:1", "4:1", "1:4", "", "a:b"):
        with pytest.raises(AspectError):
            check_aspect(bad)
    with pytest.raises(AspectError, match="at least one"):
        parse_aspects(" , ")


def test_output_sizes_default_and_derived():
    out = OutputConfig()
    assert out.default_aspect == "9:16"
    assert [out.size(a) for a in ("9:16", "16:9", "4:5", "1:1", "4:3")] == [
        (1080, 1920), (1920, 1080), (1080, 1350), (1080, 1080), (1440, 1080)]
    assert out.size("7:3") == (2520, 1080) == derived_size("7:3", 1080)  # custom W:H: short side 1080, even
    assert out.size("2:3") == (1080, 1620) and derived_size("5:7", 1080) == (1080, 1512)


def test_output_sizes_in_toml(tmp_path: Path):
    p = tmp_path / "config.toml"
    p.write_text('[output]\ndefault_aspect = "16:9"\nshort_side = 720\n[output.sizes]\n"16:9" = "1280x720"\n')
    cfg = load_config(p)
    assert cfg.output.default_aspect == "16:9" and cfg.output.size("16:9") == (1280, 720)
    assert cfg.output.size("9:16") == (1080, 1920) and cfg.output.size("7:3") == (1680, 720)


@pytest.mark.parametrize("sizes", [{"16:9": "1920x1081"}, {"16:9": "1080x1920"}, {"16:9": "1920"},
                                   {"1:1": "32x32"}, {"1:1": "5000x5000"}, {"16:9": "1280x720", "32:18": "1920x1080"}])
def test_bad_sizes_are_rejected(sizes):
    with pytest.raises(ValidationError):
        OutputConfig(sizes=sizes)


@pytest.mark.parametrize(("body", "where"), [("[reframe]\nwidth = 1080\n", r"\[reframe\] width/height moved"),
                                             ("[platforms.reels]\nheight = 1920\n", r"\[platforms.reels\]")])
def test_moved_size_keys_say_where_they_went(tmp_path: Path, body: str, where: str):
    p = tmp_path / "config.toml"
    p.write_text(body)
    with pytest.raises(ValidationError, match=where + r".*\[output.sizes\]"):
        load_config(p)


def test_platform_formats_and_zones():
    p = Config().platforms
    assert {n: p[n].aspects for n in p} == {"reels": ["9:16"], "shorts": ["9:16"], "tiktok": ["9:16"],
                                            "youtube": ["16:9"], "feed": ["4:5", "1:1"], "master": "any"}
    assert (p["youtube"].max_duration_s, p["youtube"].audio_kbps, p["feed"].max_duration_s) == (900, 384, 140)
    assert p["feed"].zone("4:5").left == 0.08 and p["feed"].zone("1:1").left == 0.05
    assert p["feed"].native("4:5") and not p["feed"].native("1:1") and not p["master"].native("9:16")
    assert p["master"].supports("7:3") and p["master"].zone("7:3").top == 0.05
    assert not p["shorts"].supports("16:9")
    with pytest.raises(ValueError, match="takes 9:16, not 16:9"):
        p["shorts"].zone("16:9")


def test_platform_zone_overrides_merge(tmp_path: Path):
    path = tmp_path / "config.toml"
    path.write_text('[platforms.feed.safe_zones."1:1"]\ntop = 0.2\n[platforms.youtube.safe_zone]\nbottom = 0.2\n')
    cfg = load_config(path)
    assert cfg.platforms["feed"].zone("1:1") == SafeZone(top=0.2, bottom=0.05, left=0.05, right=0.05)
    assert cfg.platforms["youtube"].zone("16:9").bottom == 0.2 and cfg.platforms["youtube"].zone("16:9").top == 0.05
    path.write_text('[platforms.feed]\naspects = ["4:5"]\n')
    assert load_config(path).platforms["feed"].safe_zones == {}  # its 1:1 zone went with the format


def test_platform_zones_must_match_its_formats():
    with pytest.raises(ValidationError, match="missing: \\['1:1'\\]"):
        PlatformConfig(aspects=["4:5", "1:1"], safe_zone=ZONE)
    with pytest.raises(ValidationError, match="not in aspects: \\['16:9'\\]"):
        PlatformConfig(safe_zone=ZONE, safe_zones={"16:9": ZONE})
    with pytest.raises(ValidationError, match="must not repeat"):
        PlatformConfig(aspects=["9:16", "9:16"], safe_zone=ZONE, safe_zones={"9:16": ZONE})
    with pytest.raises(ValidationError, match="drop safe_zones"):
        PlatformConfig(aspects="any", safe_zone=ZONE, safe_zones={"16:9": ZONE})
    assert PlatformConfig(safe_zone=ZONE).aspects == ["9:16"]  # a platform without aspects is vertical
