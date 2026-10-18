from pathlib import Path

import pytest
from pydantic import ValidationError

from editz.config import Config, load_config


def test_export_presets_default_to_the_spec():
    p = Config().platforms
    assert (p["reels"].max_duration_s, p["shorts"].max_duration_s, p["tiktok"].max_duration_s) == (180, 180, 600)
    for name in ("reels", "shorts", "tiktok"):
        pc = p[name]
        assert (pc.width, pc.height, pc.fps, pc.video_kbps, pc.level) == (1080, 1920, "source", 12000, "4.1")
        assert (pc.loudness_lufs, pc.true_peak_db, pc.gop_s, pc.filename) == (-14.0, -1.0, 0.5, None)
    assert (p["shorts"].audio_kbps, p["reels"].audio_kbps) == (384, 192)
    assert p["tiktok"].safe_zone.bottom == 0.22  # Plan 2c's zones are untouched


def test_preset_override_keeps_other_defaults(tmp_path: Path):
    path = tmp_path / "config.toml"
    path.write_text('[platforms.tiktok]\nmax_duration_s = 60\n\n[platforms.reels.safe_zone]\ntop = 0.1\n')
    cfg = load_config(path)
    assert cfg.platforms["tiktok"].max_duration_s == 60 and cfg.platforms["tiktok"].safe_zone.top == 0.14
    assert cfg.platforms["reels"].safe_zone.top == 0.1 and cfg.platforms["reels"].max_duration_s == 180
    assert cfg.platforms["shorts"].audio_kbps == 384


def test_reel_sections_defaults():
    cfg = Config()
    assert (cfg.reframe.width, cfg.reframe.height, cfg.reframe.interp) == (1080, 1920, "cubic")
    assert (cfg.compose.loudness_lufs, cfg.compose.base_blend, cfg.compose.slow_blend) == (-14.0, "none", "blend")
    assert (cfg.placement.mode, cfg.placement.rows, cfg.placement.hysteresis) == ("auto", 9, 0.15)


@pytest.mark.parametrize("body", [
    "[platforms.reels]\nlevel = \"5.1\"\n",
    "[platforms.reels]\nwidth = 1081\n",
    "[platforms.reels]\nfilename = \"Reels Final\"\n",
    "[platforms.reels]\nbogus = 1\n",
    "[reframe]\ninterp = \"magic\"\n",
    "[compose]\nslow_blend = \"smear\"\n",
    "[placement]\nmode = \"left\"\n",
])
def test_invalid_reel_config_rejected(tmp_path: Path, body: str):
    path = tmp_path / "config.toml"
    path.write_text(body)
    with pytest.raises(ValidationError):
        load_config(path)


def test_angle_step_default_and_range(tmp_path: Path):
    assert Config().reframe.angle_step == 0.05
    for bad in ("0.001", "5"):
        p = tmp_path / "config.toml"
        p.write_text(f"[reframe]\nangle_step = {bad}\n")
        with pytest.raises(ValidationError):
            load_config(p)
