from pathlib import Path

import pytest

from editz.config import SdkConfig
from editz.runtime import RuntimeUnavailable, select_runtime
from editz.doctor import SHIM_VERSION_SCRIPT, analysis_checks, run_checks

SHIMS_OK = (0, '{"name":"ins-probe","version":"0.1.0","sdk":"3.1.5"}\n'
               '{"name":"ins-telemetry","version":"0.1.0"}\n'
               '{"name":"ins-stitch-frames","version":"0.1.0","sdk":"3.1.5"}\n')


def which_all(name: str) -> str | None:
    return f"/usr/bin/{name}"


def mac_checks(cfg, **kw):
    return run_checks(cfg, system="Darwin", machine="arm64", **kw)


def make_runner(responses: dict[str, tuple[int, str]]):
    """Match on the first argv element that appears as a key in `responses`."""
    seen: list[list[str]] = []
    timeouts: list[int] = []

    def run(cmd: list[str], timeout: int) -> tuple[int, str]:
        seen.append(cmd)
        timeouts.append(timeout)
        for key, resp in responses.items():
            if key in cmd:
                return resp
        return 0, ""

    run.seen = seen  # type: ignore[attr-defined]
    run.timeouts = timeouts  # type: ignore[attr-defined]
    return run


def test_missing_runtime_cli_stops_early():
    checks = mac_checks(SdkConfig(runtime="container"), which=lambda n: None, run=make_runner({}))
    assert [(c.name, c.ok) for c in checks] == [("container CLI", False)]


def test_all_green():
    run = make_runner({"MediaSDKTest": (0, "usage ... -inputs ..."), "glxinfo": (0, "OpenGL renderer string: llvmpipe"),
                       SHIM_VERSION_SCRIPT: SHIMS_OK})
    checks = mac_checks(SdkConfig(runtime="container"), which=which_all, run=run)
    names = [c.name for c in checks]
    assert names == ["container CLI", "runtime version", "Rosetta", "container system", "SDK image", "ffmpeg", "MediaSDK runs",
                     "software GL (xvfb)", "shim ins-probe", "shim ins-telemetry", "shim ins-stitch-frames"]
    assert all(c.ok for c in checks), checks
    assert next(c for c in checks if c.name == "shim ins-probe").detail == "v0.1.0"


def test_missing_shim_reported():
    run = make_runner({"MediaSDKTest": (0, "-inputs"), SHIM_VERSION_SCRIPT: (
        127, '{"name":"ins-probe","version":"0.1.0"}\nsh: 1: ins-telemetry: not found\n')})
    checks = mac_checks(SdkConfig(runtime="container", gl="egl"), which=which_all, run=run)
    by_name = {c.name: c for c in checks}
    assert by_name["shim ins-probe"].ok is True
    assert by_name["shim ins-telemetry"].ok is False
    assert "editz build-image" in by_name["shim ins-stitch-frames"].detail


def test_missing_image_skips_sdk_checks_with_hint():
    run = make_runner({"inspect": (1, "not found")})
    checks = mac_checks(SdkConfig(runtime="container"), which=which_all, run=run)
    image = next(c for c in checks if c.name == "SDK image")
    assert image.ok is False
    assert "editz build-image" in image.detail
    assert "MediaSDK runs" not in [c.name for c in checks]


def test_docker_runtime_has_no_system_check():
    run = make_runner({"MediaSDKTest": (0, "-inputs"), "glxinfo": (0, "llvmpipe")})
    checks = mac_checks(SdkConfig(runtime="docker"), which=which_all, run=run)
    assert "container system" not in [c.name for c in checks]
    assert checks[0].name == "docker CLI"


def test_egl_mode_skips_glxinfo():
    run = make_runner({"MediaSDKTest": (0, "-inputs")})
    checks = mac_checks(SdkConfig(runtime="container", gl="egl"), which=which_all, run=run)
    assert "software GL (xvfb)" not in [c.name for c in checks]
    assert all("glxinfo" not in cmd for cmd in run.seen)


def test_rosetta_uses_arch_probe():
    run = make_runner({"/usr/bin/arch": (1, "")})
    checks = mac_checks(SdkConfig(runtime="container"), which=which_all, run=run)
    assert ["/usr/bin/arch", "-x86_64", "/usr/bin/true"] in run.seen
    assert next(c for c in checks if c.name == "Rosetta").ok is False
    assert all("pgrep" not in cmd for cmd in run.seen)


def test_timeouts_short_for_probes_long_for_container_runs():
    run = make_runner({"MediaSDKTest": (0, "-inputs"), "glxinfo": (0, "llvmpipe")})
    mac_checks(SdkConfig(runtime="container"), which=which_all, run=run)
    by_cmd = {tuple(c): t for c, t in zip(run.seen, run.timeouts)}
    assert by_cmd[("container", "system", "status")] == 15
    assert max(run.timeouts) == 600
    assert run.timeouts.count(600) == 3


def test_failure_detail_includes_exit_code():
    run = make_runner({"MediaSDKTest": (127, "boom")})
    checks = mac_checks(SdkConfig(runtime="container"), which=which_all, run=run)
    sdk = next(c for c in checks if c.name == "MediaSDK runs")
    assert sdk.ok is False
    assert sdk.detail.startswith("exit 127: ") and "boom" in sdk.detail


def test_ffmpeg_looked_up_once():
    names: list[str] = []

    def which(n: str) -> str | None:
        names.append(n)
        return f"/usr/bin/{n}"

    mac_checks(SdkConfig(runtime="container", gl="egl"), which=which, run=make_runner({"MediaSDKTest": (0, "-inputs")}))
    assert names.count("ffmpeg") == 1


def test_runtime_version_reported_and_known_bug_noted():
    run = make_runner({"--version": (0, "container CLI version 1.5.0 (build: release, commit: d265d66)")})
    checks = mac_checks(SdkConfig(runtime="container"), which=which_all, run=run)
    v = next(c for c in checks if c.name == "runtime version")
    assert v.ok is True and v.detail.startswith("1.5.0") and "#1941" in v.detail
    run = make_runner({"--version": (0, "container CLI version 1.6.0")})
    v = next(c for c in mac_checks(SdkConfig(runtime="container"), which=which_all, run=run) if c.name == "runtime version")
    assert v.detail == "1.6.0"
    run = make_runner({"--version": (0, "Docker version 27.1.1, build abc")})
    v = next(c for c in mac_checks(SdkConfig(runtime="docker"), which=which_all, run=run)
             if c.name == "runtime version")
    assert v.detail == "27.1.1"


def test_analysis_checks_without_vision(tmp_path):
    checks = analysis_checks(tmp_path / "yolo26n.pt", find_spec=lambda name: object() if name == "librosa" else None)
    assert [(c.name, c.ok) for c in checks] == [("beat analysis", True), ("vision extra", True)]
    assert "uv sync --extra vision" in checks[1].detail


def test_analysis_checks_with_vision_and_missing_librosa(tmp_path):
    checks = analysis_checks(tmp_path / "yolo26n.pt", find_spec=lambda name: None if name == "librosa" else object())
    assert [(c.name, c.ok) for c in checks] == [("beat analysis", True), ("vision extra", True), ("YOLO weights", True)]
    assert "not downloaded yet" in checks[2].detail


FFMPEG_OK = (0, " ... scdet  V->V x\n .S signalstats V->V y\n .S v360 V->V z\n V....D libx264 H.264\n")


def test_ffmpeg_checks():
    ok = analysis_checks(Path("w.pt"), find_spec=lambda n: None, run=lambda cmd, t: FFMPEG_OK)
    assert [(c.name, c.ok) for c in ok[1:3]] == [("ffmpeg filters", True), ("ffmpeg libx264", True)]
    bad = analysis_checks(Path("w.pt"), find_spec=lambda n: None, run=lambda cmd, t: (0, " .S v360 V->V z\n"))
    assert [(c.name, c.ok) for c in bad[1:3]] == [("ffmpeg filters", False), ("ffmpeg libx264", False)]
    assert "scdet, signalstats" in bad[1].detail


def test_vision_extra_needs_torch_and_lap():
    only_ultra = lambda n: object() if n in ("librosa", "ultralytics") else None  # noqa: E731
    checks = analysis_checks(Path("w.pt"), find_spec=only_ultra)
    assert (checks[1].name, checks[1].ok) == ("vision extra", False) and "torch, lap missing" in checks[1].detail


# ---- runtime selection and per-OS checks ----

def linux_checks(cfg, machine="x86_64", **kw):
    return run_checks(cfg, system="Linux", machine=machine, **kw)


def which_of(*names):
    return lambda n: f"/usr/bin/{n}" if n in names else None


def ok_for(*ok_cmds):
    return lambda cmd: tuple(cmd) in set(ok_cmds)


def test_auto_macos_prefers_running_apple_container():
    sel = select_runtime("auto", which_of("container", "docker"), ok_for(("container", "system", "status")), "Darwin")
    assert sel.cli == "container"


def test_auto_macos_container_not_running_falls_back_to_reachable_docker():
    sel = select_runtime("auto", which_of("container", "docker"), ok_for(("docker", "info")), "Darwin")
    assert sel.cli == "docker" and "container system start" in sel.note


def test_auto_macos_container_not_running_and_no_docker_is_an_error():
    with pytest.raises(RuntimeUnavailable) as e:
        select_runtime("auto", which_of("container"), ok_for(), "Darwin")
    assert "container system start" in e.value.message and "Colima" in e.value.message


def test_auto_macos_without_container_uses_docker():
    assert select_runtime("auto", which_of("docker"), ok_for(), "Darwin").cli == "docker"


def test_auto_macos_nothing_installed_errors():
    with pytest.raises(RuntimeUnavailable):
        select_runtime("auto", which_of(), ok_for(), "Darwin")


def test_auto_linux_docker_then_podman_never_apple_container():
    assert select_runtime("auto", which_of("container", "docker", "podman"), ok_for(), "Linux").cli == "docker"
    assert select_runtime("auto", which_of("container", "podman"), ok_for(), "Linux").cli == "podman"
    with pytest.raises(RuntimeUnavailable):
        select_runtime("auto", which_of("container"), ok_for(), "Linux")


def test_explicit_runtime_overrides_auto():
    assert select_runtime("podman", which_of(), ok_for(), "Darwin").cli == "podman"


def test_linux_has_no_rosetta_or_apple_checks_and_hints_apt():
    run = make_runner({"MediaSDKTest": (0, "-inputs"), "glxinfo": (0, "llvmpipe"), SHIM_VERSION_SCRIPT: SHIMS_OK})
    checks = linux_checks(SdkConfig(runtime="auto"), which=which_of("docker", "ffmpeg"), run=run)
    names = [c.name for c in checks]
    assert "Rosetta" not in names and "container system" not in names and "docker engine" in names
    assert all(cmd[0] != "/usr/bin/arch" for cmd in run.seen)
    checks = linux_checks(SdkConfig(runtime="docker"), which=which_of("docker"), run=run)
    assert "apt-get" in next(c for c in checks if c.name == "ffmpeg").detail


def test_unreachable_docker_engine_reports_start_hint():
    run = make_runner({"info": (1, "Cannot connect to the Docker daemon")})
    checks = linux_checks(SdkConfig(runtime="docker"), which=which_of("docker", "ffmpeg"), run=run)
    engine = next(c for c in checks if c.name == "docker engine")
    assert engine.ok is False and "systemctl" in engine.detail


def test_engine_report_names_context_and_server():
    run = make_runner({"show": (0, "colima\n"), "--format": (0, "colima\n")})
    checks = mac_checks(SdkConfig(runtime="docker"), which=which_all, run=run)
    assert next(c for c in checks if c.name == "docker engine").detail == "context colima, server colima"


def test_amd64_emulation_checked_on_arm_hosts_with_engine_hints():
    run = make_runner({"uname": (0, "aarch64\n"), "show": (0, "colima\n")})
    checks = mac_checks(SdkConfig(runtime="docker"), which=which_all, run=run)
    amd = next(c for c in checks if c.name == "amd64 emulation")
    assert amd.ok is False and "colima start --arch x86_64" in amd.detail
    run = make_runner({"uname": (0, "x86_64\n")})
    assert next(c for c in mac_checks(SdkConfig(runtime="docker"), which=which_all, run=run)
                if c.name == "amd64 emulation").ok
    # x86_64 Linux: native, no check
    assert "amd64 emulation" not in [c.name for c in linux_checks(SdkConfig(runtime="docker"), which=which_all,
                                                                   run=make_runner({}))]
    # arm64 Linux: qemu hint
    run = make_runner({"uname": (1, "exec format error")})
    amd = next(c for c in linux_checks(SdkConfig(runtime="docker"), machine="aarch64", which=which_all, run=run)
               if c.name == "amd64 emulation")
    assert "binfmt" in amd.detail


def test_build_commands_use_the_selected_cli():
    from editz.runtime import build_build_cmd, build_cleanup_cmds, build_run_cmd
    cfg = SdkConfig(runtime="podman")
    assert build_run_cmd(cfg, ["x"])[:5] == ["podman", "run", "--rm", "--platform", "linux/amd64"]
    assert build_build_cmd(cfg, Path("/c"))[:2] == ["podman", "build"]
    assert build_cleanup_cmds(cfg) == [["podman", "image", "prune", "--force"]]


def test_engine_resources_flag_cpu_and_memory_above_the_vm():
    run = make_runner({"--format": (0, "6 12884901888")})  # 6 CPUs, 12 GiB
    checks = mac_checks(SdkConfig(runtime="docker"), which=which_all, run=run)
    res = next(c for c in checks if c.name == "engine resources")
    assert res.ok is False and "cpus = 6" in res.detail and "12g" in res.detail
    ok = mac_checks(SdkConfig(runtime="docker", cpus=4, memory="8g"), which=which_all, run=run)
    assert next(c for c in ok if c.name == "engine resources").ok
