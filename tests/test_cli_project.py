from pathlib import Path

from typer.testing import CliRunner

import editz.config as config_mod
from editz.cli import app

runner = CliRunner()


def _card(tmp_path: Path) -> Path:
    card = tmp_path / "card"
    card.mkdir()
    for n in ("VID_20261012_101500_00_007.insv", "LRV_20261012_101500_01_007.lrv", "LRV_20261012_120000_01_009.lrv"):
        (card / n).write_bytes(b"x")
    return card


def test_new_creates_project_under_repo_projects(tmp_path: Path):
    card = _card(tmp_path)
    result = runner.invoke(app, ["new", "trip", str(card)])
    assert result.exit_code == 0, result.output
    root = config_mod.REPO_ROOT / "projects" / "trip"
    assert (root / "project.json").is_file()
    assert "+ VID_20261012_101500_007 (video: VID_20261012_101500_00_007.insv + LRV_20261012_101500_01_007.lrv)" in result.output
    assert "skipping LRV_20261012_120000_01_009.lrv" in result.output


def test_new_respects_projects_dir_config(tmp_path: Path, monkeypatch):
    card = _card(tmp_path)
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'[paths]\nprojects_dir = "{tmp_path / "pp"}"\n')
    monkeypatch.setenv("EDITZ_CONFIG", str(cfg))
    result = runner.invoke(app, ["new", "trip", str(card)])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "pp" / "trip" / "project.json").is_file()


def test_new_twice_fails_with_hint(tmp_path: Path):
    card = _card(tmp_path)
    runner.invoke(app, ["new", "trip", str(card)])
    result = runner.invoke(app, ["new", "trip", str(card)])
    assert result.exit_code == 1
    assert "editz add trip" in result.output


def test_add_to_missing_project_fails(tmp_path: Path):
    result = runner.invoke(app, ["add", "nope", str(_card(tmp_path))])
    assert result.exit_code == 1
    assert "no project" in result.output


def test_add_reports_unchanged(tmp_path: Path):
    card = _card(tmp_path)
    runner.invoke(app, ["new", "trip", str(card)])
    result = runner.invoke(app, ["add", "trip", str(card)])
    assert result.exit_code == 0, result.output
    assert "= VID_20261012_101500_007 (already in project)" in result.output
