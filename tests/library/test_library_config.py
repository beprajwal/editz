from pathlib import Path

import pytest
from pydantic import ValidationError

from editz import config


def test_library_path_precedence(monkeypatch, tmp_path):
    monkeypatch.delenv("EDITZ_LIBRARY", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    assert config.library_root(config.Config()) == tmp_path / "home/.local/share/editz/library"
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    assert config.library_root(config.Config()) == tmp_path / "xdg/editz/library"
    cfg = config.Config(paths={"library_dir": tmp_path / "configured"})
    assert config.library_root(cfg) == tmp_path / "configured"
    monkeypatch.setenv("EDITZ_LIBRARY", str(tmp_path / "environment"))
    assert config.library_root(cfg) == tmp_path / "environment"


def test_relative_xdg_is_ignored(monkeypatch, tmp_path):
    monkeypatch.delenv("EDITZ_LIBRARY", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", "relative")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert config.library_root(config.Config()) == tmp_path / ".local/share/editz/library"


def test_library_defaults():
    cfg = config.Config().library
    assert cfg.invent == "low" and cfg.invent_max == "bold"
    assert cfg.max_bytes == 5 * 1024**3
    assert cfg.authoring.max_drafts_per_asset == 6
    assert cfg.authoring.max_previews_per_call == 12
    assert cfg.authoring.max_render_s_per_preview == 20
    assert cfg.budget.max_usd_share == .35
    assert cfg.cost.transition_ms == 120


@pytest.mark.parametrize("data", [
    {"invent": "infinite"},
    {"invent": "bold", "invent_max": "low"},
    {"max_bytes": 0},
    {"authoring": {"max_previews_per_call": 0}},
    {"authoring": {"max_preview_seconds": float("inf")}},
    {"budget": {"max_usd_share": 2}},
    {"cost": {"effect_ms": float("nan")}},
    {"cost": {"arbitrary": 1}},
])
def test_library_rejects_invalid_limits(data):
    with pytest.raises(ValidationError):
        config.Config(library=data)
