import json
import html
import re
import shlex
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from editz.assetlib.builtins import builtin_asset
from editz.assetlib.store import Library
from editz.cli import app
from editz.config import Config, PathsConfig

runner = CliRunner()


def prepared(tmp_path, monkeypatch):
    cfg = Config(paths=PathsConfig(library_dir=tmp_path / "library", projects_dir=tmp_path / "projects"))
    monkeypatch.setattr("editz.cli_library._load_config", lambda: (cfg, None))
    lib = Library(tmp_path / "library")
    manifest, payload = builtin_asset("glow")
    report = {"content_sha256": manifest.content_sha256, "passed": True,
              "gates": {f"G{i}": {"passed": True} for i in range(11)}}
    asset = lib.seed_builtin("glow", validation=report)
    return cfg, lib, asset


def test_library_commands_share_verified_store(tmp_path, monkeypatch):
    _, lib, asset = prepared(tmp_path, monkeypatch)
    result = runner.invoke(app, ["library", "list", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)[0]["ref"] == asset.ref
    assert runner.invoke(app, ["library", "fav", "glow@1"]).exit_code == 0
    assert lib.get("glow@1").status == "favourite"
    info = runner.invoke(app, ["library", "show", "glow@1", "--json"])
    assert info.exit_code == 0, info.output
    assert json.loads(info.output)["manifest"]["name"] == "glow"
    assert runner.invoke(app, ["library", "reject", "glow@1", "--note", "Too strong"]).exit_code == 0
    assert json.loads(runner.invoke(app, ["library", "list", "--json"]).output) == []
    assert len(json.loads(runner.invoke(app, ["library", "list", "--status", "rejected", "--json"]).output)) == 1


def test_review_is_offline_and_escapes_asset_text(tmp_path, monkeypatch):
    _, lib, asset = prepared(tmp_path, monkeypatch)
    from editz.assetlib.review_page import write_review
    # Presentation text is not a semantic hash input, and still must be escaped.
    asset.manifest.description = "<script>alert('x')</script>"
    monkeypatch.setattr(lib, "list", lambda **kw: [asset])
    page = write_review(lib, [])
    html = page.read_text()
    assert "<script>alert(" not in html
    assert "&lt;script&gt;" in html
    assert "editz library fav glow@1" in html
    assert "https://" not in html and "http://" not in html
    assert 'data-filter="kind"' in html
    assert "Content-Security-Policy" in html


def test_gc_dry_run_default_and_missing_asset_error(tmp_path, monkeypatch):
    prepared(tmp_path, monkeypatch)
    result = runner.invoke(app, ["library", "gc"])
    assert result.exit_code == 0 and "dry run" in result.output.lower()
    missing = runner.invoke(app, ["library", "show", "missing@1"])
    assert missing.exit_code == 1 and "editz:" in missing.output
    assert "Traceback" not in missing.output


def test_missing_overlay_project_is_a_cli_error(tmp_path, monkeypatch):
    prepared(tmp_path, monkeypatch)
    result = runner.invoke(app, ["library", "list", "--project", "missing"])
    assert result.exit_code == 1 and "editz:" in result.output
    assert "Traceback" not in result.output


def test_project_review_buttons_keep_their_overlay_scope(tmp_path, monkeypatch):
    from datetime import UTC, datetime
    from editz.project import Manifest, Project
    from test_store import sample

    cfg, _, _ = prepared(tmp_path, monkeypatch)
    project = Project(cfg.paths.projects_dir / "demo", Manifest(name="demo", created_at=datetime.now(UTC)))
    project.save()
    lib = Library(cfg.paths.library_dir, overlay=project.root / "library")
    asset = lib.publish(*sample(name="overlay-effect"))
    result = runner.invoke(app, ["library", "review", "--project", "demo"])
    assert result.exit_code == 0, result.output
    page = (lib.overlay / "review/index.html").read_text()
    commands = [html.unescape(text) for text in re.findall('data-command="([^"]+)"', page)]
    command = next(value for value in commands if value.startswith(f"editz library fav {asset.ref}"))
    assert "--project demo" in command
    reviewed = runner.invoke(app, shlex.split(command)[1:])
    assert reviewed.exit_code == 0, reviewed.output
    assert lib.get(asset.ref).status == "favourite"
    assert not (lib.root / "reviews.jsonl").exists()


def test_overlay_review_requires_explicit_project_scope(tmp_path):
    from editz.assetlib.review_page import write_review
    lib = Library(tmp_path / "global", overlay=tmp_path / "project/library")
    with pytest.raises(ValueError, match="project name"):
        write_review(lib)
