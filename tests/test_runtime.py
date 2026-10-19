from pathlib import Path

import pytest

from editz.config import SdkConfig
from editz.runtime import Mount, build_build_cmd, build_run_cmd, parse_mount


def test_run_cmd_apple_container():
    cfg = SdkConfig()
    mounts = [Mount(Path("/clips"), "/in", readonly=True), Mount(Path("/out"), "/out")]
    cmd = build_run_cmd(cfg, ["MediaSDKTest", "-help"], mounts, name="editz-t1")
    assert cmd == [
        "container", "run", "--rm", "--arch", "amd64", "--name", "editz-t1",
        "--cpus", "8", "--memory", "16g",
        "--mount", "type=bind,source=/clips,target=/in,readonly",
        "--mount", "type=bind,source=/out,target=/out",
        "-e", "EDITZ_GL=xvfb",
        "editz-sdk:3.1.5", "MediaSDKTest", "-help",
    ]


def test_run_cmd_docker_uses_platform_flag():
    cfg = SdkConfig(runtime="docker", cpus=4, memory="8g", gl="egl")
    cmd = build_run_cmd(cfg, ["true"], name="editz-t2")
    assert cmd == [
        "docker", "run", "--rm", "--platform", "linux/amd64", "--name", "editz-t2",
        "--cpus", "4", "--memory", "8g",
        "-e", "EDITZ_GL=egl",
        "editz-sdk:3.1.5", "true",
    ]


def test_run_cmd_extra_env_sorted_and_merged():
    cmd = build_run_cmd(SdkConfig(), ["true"], env={"B": "2", "A": "1"})
    i = cmd.index("editz-sdk:3.1.5")
    assert cmd[i - 6:i] == ["-e", "A=1", "-e", "B=2", "-e", "EDITZ_GL=xvfb"]


def test_build_cmd_apple_container(tmp_path: Path):
    cmd = build_build_cmd(SdkConfig(), tmp_path)
    assert cmd == [
        "container", "build", "--arch", "amd64", "--tag", "editz-sdk:3.1.5",
        "--file", str(tmp_path / "Containerfile"), str(tmp_path),
    ]


def test_build_cmd_docker(tmp_path: Path):
    cmd = build_build_cmd(SdkConfig(runtime="docker"), tmp_path)
    assert cmd == [
        "docker", "build", "--platform", "linux/amd64", "--tag", "editz-sdk:3.1.5",
        "--file", str(tmp_path / "Containerfile"), str(tmp_path),
    ]


def test_parse_mount_readonly(tmp_path: Path):
    m = parse_mount(f"{tmp_path}:/in:ro")
    assert m == Mount(tmp_path.resolve(), "/in", readonly=True)


def test_parse_mount_readwrite_expands_home(tmp_path: Path, monkeypatch):
    (tmp_path / "Movies").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))
    m = parse_mount("~/Movies:/out")
    assert m.source == (tmp_path / "Movies").resolve()
    assert m.target == "/out"
    assert m.readonly is False


@pytest.mark.parametrize("bad", ["/only-one", "/a:relative", "/a:/b:rw", ""])
def test_parse_mount_rejects_bad_specs(bad: str):
    with pytest.raises(ValueError):
        parse_mount(bad)


def test_rosetta_flag_only_for_container_run():
    cmd = build_run_cmd(SdkConfig(rosetta=True), ["true"])
    assert cmd[:6] == ["container", "run", "--rm", "--arch", "amd64", "--rosetta"]
    assert "--rosetta" not in build_run_cmd(SdkConfig(runtime="docker", rosetta=True), ["true"])
    assert "--rosetta" not in build_build_cmd(SdkConfig(rosetta=True), Path("/ctx"))


def test_config_gl_overrides_caller_editz_gl():
    cmd = build_run_cmd(SdkConfig(gl="egl"), ["true"], env={"EDITZ_GL": "xvfb"})
    assert cmd.count("EDITZ_GL=egl") == 1
    assert "EDITZ_GL=xvfb" not in cmd


def test_mount_rejects_comma_in_source():
    with pytest.raises(ValueError):
        Mount(Path("/a,b"), "/in")


def test_mount_rejects_equals_in_target():
    with pytest.raises(ValueError):
        Mount(Path("/a"), "/in=x")


def test_parse_mount_rejects_missing_host_path(tmp_path: Path):
    with pytest.raises(ValueError, match="does not exist"):
        parse_mount(f"{tmp_path / 'nope'}:/in")


def test_parse_mount_rejects_colon_in_host_path(tmp_path: Path):
    with pytest.raises(ValueError, match="':'"):
        parse_mount(f"{tmp_path}:extra:/in:ro")


def test_builder_start_cmd_uses_configured_resources():
    from editz.runtime import build_builder_start_cmd
    assert build_builder_start_cmd(SdkConfig(cpus=6, memory="12g")) == [
        "container", "builder", "start", "--cpus", "6", "--memory", "12g",
    ]
    assert build_builder_start_cmd(SdkConfig(runtime="docker")) is None


def test_cleanup_cmds_per_runtime():
    from editz.runtime import build_cleanup_cmds
    assert build_cleanup_cmds(SdkConfig()) == [
        ["container", "builder", "stop"],
        ["container", "builder", "delete", "--force"],
        ["container", "image", "prune"],
    ]
    assert build_cleanup_cmds(SdkConfig(runtime="docker")) == [["docker", "image", "prune", "--force"]]


def test_run_cmd_always_named_and_unique():
    from editz.runtime import container_name

    a, b = build_run_cmd(SdkConfig(), ["true"]), build_run_cmd(SdkConfig(runtime="docker"), ["true"])
    assert container_name(a).startswith("editz-") and container_name(b).startswith("editz-")
    assert container_name(a) != container_name(build_run_cmd(SdkConfig(), ["true"]))
    assert container_name(["container", "build", "--name", "x"]) is None
    assert container_name(["container", "run", "--name"]) is None


def test_no_runtime_is_a_clean_error_without_external_click(tmp_path: Path):
    """Typer vendors Click, so a core-only install has no `click` module; editz must neither import it nor
    leak a traceback when no container runtime exists."""
    import subprocess
    import sys

    code = ("import sys; sys.modules['click'] = None; sys.argv = ['editz', 'sdk', 'true']; "
            "from editz.cli import main; main()")
    env = {"PATH": str(tmp_path), "HOME": str(tmp_path), "EDITZ_CONFIG": ""}
    env.pop("EDITZ_CONFIG")
    r = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "no container runtime found" in r.stderr and "Traceback" not in r.stderr


def test_package_never_imports_external_click():
    import re
    pkg = Path(__file__).resolve().parent.parent / "editz"
    offenders = [str(p) for p in pkg.rglob("*.py") if re.search(r"^\s*(import|from)\s+click\b", p.read_text(), re.M)]
    assert not offenders, offenders
