from pathlib import Path

import pytest
from pydantic import ValidationError

import editz.config as config_mod
from editz.config import Config, fonts_root, load_config, luts_root


def test_library_dirs_default_under_repo():
    cfg = Config()
    assert luts_root(cfg) == config_mod.REPO_ROOT / "luts"
    assert fonts_root(cfg) == config_mod.REPO_ROOT / "fonts"


def test_library_dirs_from_config(tmp_path: Path):
    p = tmp_path / "config.toml"
    p.write_text(f'[paths]\nluts_dir = "{tmp_path / "L"}"\nfonts_dir = "my/fonts"\n')
    cfg = load_config(p)
    assert luts_root(cfg) == tmp_path / "L"
    assert fonts_root(cfg) == config_mod.REPO_ROOT / "my" / "fonts"


def test_platform_defaults():
    zones = {name: p.safe_zone for name, p in Config().platforms.items()}
    assert sorted(zones) == ["feed", "master", "reels", "shorts", "tiktok", "youtube"]  # Plan 5 added three
    assert zones["tiktok"].bottom == 0.22
    assert Config().looks.dedupe_threshold == 1.0
    assert Config().text.min_contrast == 4.5


def test_platform_override_merges_with_defaults(tmp_path: Path):
    p = tmp_path / "config.toml"
    p.write_text('[platforms.reels.safe_zone]\ntop = 0.1\n\n'
                 '[platforms.square.safe_zone]\ntop = 0.05\nbottom = 0.05\nleft = 0.05\nright = 0.05\n')
    cfg = load_config(p)
    assert cfg.platforms["reels"].safe_zone.top == 0.1
    assert cfg.platforms["reels"].safe_zone.bottom == 0.20  # default kept
    assert cfg.platforms["shorts"].safe_zone.right == 0.15  # untouched platform kept
    assert cfg.platforms["square"].safe_zone.left == 0.05


@pytest.mark.parametrize("body", [
    '[platforms.reels.safe_zone]\ntop = 0.6\n',
    '[platforms.new.safe_zone]\ntop = 0.1\n',  # a new platform must give all four margins
    '[platforms.Bad_Name.safe_zone]\ntop = 0.1\nbottom = 0.1\nleft = 0.1\nright = 0.1\n',
    '[looks]\ndedupe_threshold = -1\n',
    '[text]\nmin_contrast = 30\n',
    '[text]\nbogus = 1\n',
])
def test_invalid_2c_config_rejected(tmp_path: Path, body: str):
    p = tmp_path / "config.toml"
    p.write_text(body)
    with pytest.raises(ValidationError):
        load_config(p)
