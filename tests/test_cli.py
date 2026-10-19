from pathlib import Path

from typer.testing import CliRunner

import editz.cli as cli
import editz.config as config_mod
from editz import __version__
from editz.cli import app

runner = CliRunner()


def _capture_calls(monkeypatch, code: int = 0) -> list[list[str]]:
    calls: list[list[str]] = []

    def fake_run(cmd):
        calls.append(list(cmd))
        return code

    monkeypatch.setattr(cli, "run_passthrough", fake_run)
    return calls


def test_version_flag_prints_version():
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert result.stdout.strip() == __version__


def test_sdk_runs_command_in_container(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    calls = _capture_calls(monkeypatch)
    result = runner.invoke(app, ["sdk", "-m", f"{tmp_path}:/in:ro", "--", "MediaSDKTest", "-help"])
    assert result.exit_code == 0, result.output
    (cmd,) = calls
    assert cmd[:5] == ["container", "run", "--rm", "--arch", "amd64"]
    assert f"type=bind,source={tmp_path.resolve()},target=/in,readonly" in cmd
    assert cmd[-3:] == ["editz-sdk:3.1.5", "MediaSDKTest", "-help"]


def test_sdk_without_double_dash(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    calls = _capture_calls(monkeypatch)
    result = runner.invoke(app, ["sdk", "-m", f"{tmp_path}:/in:ro", "MediaSDKTest", "-help", "-m", "x"])
    assert result.exit_code == 0, result.output
    (cmd,) = calls
    assert f"type=bind,source={tmp_path.resolve()},target=/in,readonly" in cmd
    assert cmd[-4:] == ["MediaSDKTest", "-help", "-m", "x"]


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


def test_sdk_rejects_bad_mount(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    _capture_calls(monkeypatch)
    result = runner.invoke(app, ["sdk", "-m", f"{tmp_path / 'nope'}:/in", "--", "true"])
    assert result.exit_code != 0


def test_sdk_propagates_exit_code(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    _capture_calls(monkeypatch, code=3)
    result = runner.invoke(app, ["sdk", "--", "false"])
    assert result.exit_code == 3


def _fake_repo(monkeypatch, tmp_path: Path, with_file: bool) -> Path:
    repo = tmp_path / "repo"
    (repo / "container").mkdir(parents=True)
    if with_file:
        (repo / "container" / "Containerfile").write_text("FROM scratch\n")
    monkeypatch.setattr(config_mod, "REPO_ROOT", repo)
    return repo


def test_build_image_uses_repo_container_dir(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    repo = _fake_repo(monkeypatch, tmp_path, with_file=True)
    calls = _capture_calls(monkeypatch)
    result = runner.invoke(app, ["build-image"])
    assert result.exit_code == 0, result.output
    assert calls[0] == ["container", "builder", "start", "--cpus", "8", "--memory", "16g"]
    assert calls[1][:2] == ["container", "build"]
    assert calls[1][-1] == str(repo / "container")
    assert calls[2:] == [
        ["container", "builder", "stop"],
        ["container", "builder", "delete", "--force"],
        ["container", "image", "prune"],
    ]


def test_build_image_keep_builder_skips_cleanup(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    _fake_repo(monkeypatch, tmp_path, with_file=True)
    calls = _capture_calls(monkeypatch)
    result = runner.invoke(app, ["build-image", "--keep-builder"])
    assert result.exit_code == 0, result.output
    assert [c[:2] for c in calls] == [["container", "builder"], ["container", "build"]]


def test_build_image_failure_keeps_builder_and_propagates(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    _fake_repo(monkeypatch, tmp_path, with_file=True)
    calls: list[list[str]] = []

    def fake_run(cmd):
        calls.append(list(cmd))
        return 1 if cmd[1] == "build" else 0

    monkeypatch.setattr(cli, "run_passthrough", fake_run)
    result = runner.invoke(app, ["build-image"])
    assert result.exit_code == 1
    assert len(calls) == 2  # start + build, no cleanup


def test_build_image_builder_start_failure_is_a_warning(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    _fake_repo(monkeypatch, tmp_path, with_file=True)

    def fake_run(cmd):
        return 1 if cmd[1] == "builder" and cmd[2] == "start" else 0

    monkeypatch.setattr(cli, "run_passthrough", fake_run)
    result = runner.invoke(app, ["build-image", "--keep-builder"])
    assert result.exit_code == 0
    assert "could not start the builder" in result.output


def test_build_image_requires_checkout(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    repo = _fake_repo(monkeypatch, tmp_path, with_file=False)
    monkeypatch.setattr(cli, "bundled_container_dir", lambda: tmp_path / "no-bundle")
    calls = _capture_calls(monkeypatch)
    result = runner.invoke(app, ["build-image"])
    assert result.exit_code == 1
    assert "Containerfile not found" in result.output
    assert str(repo / "container") in result.output
    assert calls == []


def test_missing_env_config_exits_2(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("EDITZ_CONFIG", str(tmp_path / "nope.toml"))
    calls = _capture_calls(monkeypatch)
    result = runner.invoke(app, ["sdk", "--", "true"])
    assert result.exit_code == 2
    assert "nope.toml" in result.output
    assert calls == []


def test_invalid_config_exits_2_naming_field(monkeypatch, tmp_path: Path):
    p = tmp_path / "config.toml"
    p.write_text("[sdk]\ncpus = 0\n")
    monkeypatch.setenv("EDITZ_CONFIG", str(p))
    _capture_calls(monkeypatch)
    result = runner.invoke(app, ["sdk", "--", "true"])
    assert result.exit_code == 2
    assert "cpus" in result.output and str(p) in result.output


def test_malformed_toml_exits_2(monkeypatch, tmp_path: Path):
    p = tmp_path / "config.toml"
    p.write_text("[sdk\n")
    monkeypatch.setenv("EDITZ_CONFIG", str(p))
    result = runner.invoke(app, ["build-image"])
    assert result.exit_code == 2
    assert str(p) in result.output


def test_doctor_prints_config_line(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "run_checks", lambda cfg: [])
    result = runner.invoke(app, ["doctor"])
    assert result.stdout.splitlines()[0] == "config: defaults (no config.toml found)"
    p = tmp_path / "config.toml"
    p.write_text("[sdk]\ncpus = 2\n")
    monkeypatch.setenv("EDITZ_CONFIG", str(p))
    result = runner.invoke(app, ["doctor"])
    assert result.stdout.splitlines()[0] == f"config: {p}"


def test_build_image_failure_prints_cleanup_hint(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    _fake_repo(monkeypatch, tmp_path, with_file=True)
    monkeypatch.setattr(cli, "run_passthrough", lambda cmd: 1 if cmd[1] == "build" else 0)
    result = runner.invoke(app, ["build-image"])
    assert result.exit_code == 1
    assert "container builder stop; container builder delete; container image prune" in result.output


def _fake_vendor(root: Path) -> Path:
    v = root / "sdk"
    (v / "metadatasdk").mkdir(parents=True)
    (v / "mediasdk-dev" / "include").mkdir(parents=True)
    (v / "mediasdk.deb").write_bytes(b"deb")
    return v


def test_build_image_installed_wheel_needs_vendor(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config_mod, "REPO_ROOT", tmp_path / "no-repo")
    bundled = tmp_path / "bundled"
    bundled.mkdir()
    (bundled / "Containerfile").write_text("FROM scratch\n")
    monkeypatch.setattr(cli, "bundled_container_dir", lambda: bundled)
    calls = _capture_calls(monkeypatch)
    result = runner.invoke(app, ["build-image", "--vendor", str(tmp_path / "nope")])
    assert result.exit_code == 1
    assert "--vendor" in result.output and "mediasdk.deb" in result.output
    assert calls == []


def test_build_image_stages_packaged_context_with_vendor(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config_mod, "REPO_ROOT", tmp_path / "no-repo")
    bundled = tmp_path / "bundled"
    (bundled / "shims").mkdir(parents=True)
    (bundled / "Containerfile").write_text("FROM scratch\n")
    monkeypatch.setattr(cli, "bundled_container_dir", lambda: bundled)
    vendor = _fake_vendor(tmp_path)
    seen: dict = {}

    def fake_run(cmd):
        if cmd[1] == "build":
            ctxdir = Path(cmd[-1])
            seen["files"] = sorted(p.name for p in ctxdir.iterdir())
            seen["deb"] = (ctxdir / "vendor" / "mediasdk.deb").read_bytes()
        return 0

    monkeypatch.setattr(cli, "run_passthrough", fake_run)
    result = runner.invoke(app, ["build-image", "--vendor", str(vendor), "--keep-builder"])
    assert result.exit_code == 0, result.output
    assert seen["files"] == ["Containerfile", "shims", "vendor"] and seen["deb"] == b"deb"
