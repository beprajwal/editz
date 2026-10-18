from typer.testing import CliRunner

from editz import __version__
from editz.cli import app

runner = CliRunner()


def test_version_flag_prints_version():
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert result.stdout.strip() == __version__


import subprocess
from pathlib import Path

import editz.cli as cli


def _capture_calls(monkeypatch) -> list[list[str]]:
    calls: list[list[str]] = []

    def fake_call(cmd, *args, **kwargs):
        calls.append(list(cmd))
        return 0

    monkeypatch.setattr(subprocess, "call", fake_call)
    return calls


def test_sdk_runs_command_in_container(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)  # no config.toml here → defaults
    calls = _capture_calls(monkeypatch)
    result = runner.invoke(app, ["sdk", "-m", f"{tmp_path}:/in:ro", "--", "MediaSDKTest", "-help"])
    assert result.exit_code == 0, result.output
    (cmd,) = calls
    assert cmd[:5] == ["container", "run", "--rm", "--arch", "amd64"]
    assert f"type=bind,source={tmp_path.resolve()},target=/in,readonly" in cmd
    assert cmd[-3:] == ["editz-sdk:3.1.5", "MediaSDKTest", "-help"]


def test_sdk_gl_override(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    calls = _capture_calls(monkeypatch)
    result = runner.invoke(app, ["sdk", "--gl", "egl", "--", "true"])
    assert result.exit_code == 0, result.output
    assert "EDITZ_GL=egl" in calls[0]


def test_sdk_rejects_bad_gl(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    _capture_calls(monkeypatch)
    result = runner.invoke(app, ["sdk", "--gl", "vulkan", "--", "true"])
    assert result.exit_code != 0


def test_sdk_propagates_exit_code(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(subprocess, "call", lambda cmd, *a, **k: 3)
    result = runner.invoke(app, ["sdk", "--", "false"])
    assert result.exit_code == 3


def test_build_image_uses_repo_container_dir(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    calls = _capture_calls(monkeypatch)
    result = runner.invoke(app, ["build-image"])
    assert result.exit_code == 0, result.output
    assert calls[0][:2] == ["container", "build"]
    assert calls[0][-1] == str(cli.REPO_ROOT / "container")
