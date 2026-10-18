from pathlib import Path

from editz.config import SdkConfig
from editz.doctor import SHIM_VERSION_SCRIPT, analysis_checks, run_checks

SHIMS_OK = (0, '{"name":"ins-probe","version":"0.1.0","sdk":"3.1.5"}\n'
               '{"name":"ins-telemetry","version":"0.1.0"}\n'
               '{"name":"ins-stitch-frames","version":"0.1.0","sdk":"3.1.5"}\n')


def which_all(name: str) -> str | None:
    return f"/usr/bin/{name}"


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
    checks = run_checks(SdkConfig(), which=lambda n: None, run=make_runner({}))
    assert [(c.name, c.ok) for c in checks] == [("container CLI", False)]


def test_all_green():
    run = make_runner({"MediaSDKTest": (0, "usage ... -inputs ..."), "glxinfo": (0, "OpenGL renderer string: llvmpipe"),
                       SHIM_VERSION_SCRIPT: SHIMS_OK})
    checks = run_checks(SdkConfig(), which=which_all, run=run)
    names = [c.name for c in checks]
    assert names == ["container CLI", "runtime version", "Rosetta", "container system", "SDK image", "ffmpeg", "MediaSDK runs",
                     "software GL (xvfb)", "shim ins-probe", "shim ins-telemetry", "shim ins-stitch-frames"]
    assert all(c.ok for c in checks), checks
    assert next(c for c in checks if c.name == "shim ins-probe").detail == "v0.1.0"


def test_missing_shim_reported():
    run = make_runner({"MediaSDKTest": (0, "-inputs"), SHIM_VERSION_SCRIPT: (
        127, '{"name":"ins-probe","version":"0.1.0"}\nsh: 1: ins-telemetry: not found\n')})
    checks = run_checks(SdkConfig(gl="egl"), which=which_all, run=run)
    by_name = {c.name: c for c in checks}
    assert by_name["shim ins-probe"].ok is True
    assert by_name["shim ins-telemetry"].ok is False
    assert "editz build-image" in by_name["shim ins-stitch-frames"].detail


def test_missing_image_skips_sdk_checks_with_hint():
    run = make_runner({"inspect": (1, "not found")})
    checks = run_checks(SdkConfig(), which=which_all, run=run)
    image = next(c for c in checks if c.name == "SDK image")
    assert image.ok is False
    assert "editz build-image" in image.detail
    assert "MediaSDK runs" not in [c.name for c in checks]


def test_docker_runtime_has_no_system_check():
    run = make_runner({"MediaSDKTest": (0, "-inputs"), "glxinfo": (0, "llvmpipe")})
    checks = run_checks(SdkConfig(runtime="docker"), which=which_all, run=run)
    assert "container system" not in [c.name for c in checks]
    assert checks[0].name == "docker CLI"


def test_egl_mode_skips_glxinfo():
    run = make_runner({"MediaSDKTest": (0, "-inputs")})
    checks = run_checks(SdkConfig(gl="egl"), which=which_all, run=run)
    assert "software GL (xvfb)" not in [c.name for c in checks]
    assert all("glxinfo" not in cmd for cmd in run.seen)


def test_rosetta_uses_arch_probe():
    run = make_runner({"/usr/bin/arch": (1, "")})
    checks = run_checks(SdkConfig(), which=which_all, run=run)
    assert ["/usr/bin/arch", "-x86_64", "/usr/bin/true"] in run.seen
    assert next(c for c in checks if c.name == "Rosetta").ok is False
    assert all("pgrep" not in cmd for cmd in run.seen)


def test_timeouts_short_for_probes_long_for_container_runs():
    run = make_runner({"MediaSDKTest": (0, "-inputs"), "glxinfo": (0, "llvmpipe")})
    run_checks(SdkConfig(), which=which_all, run=run)
    by_cmd = {tuple(c): t for c, t in zip(run.seen, run.timeouts)}
    assert by_cmd[("container", "system", "status")] == 15
    assert max(run.timeouts) == 600
    assert run.timeouts.count(600) == 3


def test_failure_detail_includes_exit_code():
    run = make_runner({"MediaSDKTest": (127, "boom")})
    checks = run_checks(SdkConfig(), which=which_all, run=run)
    sdk = next(c for c in checks if c.name == "MediaSDK runs")
    assert sdk.ok is False
    assert sdk.detail.startswith("exit 127: ") and "boom" in sdk.detail


def test_ffmpeg_looked_up_once():
    names: list[str] = []

    def which(n: str) -> str | None:
        names.append(n)
        return f"/usr/bin/{n}"

    run_checks(SdkConfig(gl="egl"), which=which, run=make_runner({"MediaSDKTest": (0, "-inputs")}))
    assert names.count("ffmpeg") == 1


def test_runtime_version_reported_and_known_bug_noted():
    run = make_runner({"--version": (0, "container CLI version 1.5.0 (build: release, commit: d265d66)")})
    checks = run_checks(SdkConfig(), which=which_all, run=run)
    v = next(c for c in checks if c.name == "runtime version")
    assert v.ok is True and v.detail.startswith("1.5.0") and "#1941" in v.detail
    run = make_runner({"--version": (0, "container CLI version 1.6.0")})
    v = next(c for c in run_checks(SdkConfig(), which=which_all, run=run) if c.name == "runtime version")
    assert v.detail == "1.6.0"
    run = make_runner({"--version": (0, "Docker version 27.1.1, build abc")})
    v = next(c for c in run_checks(SdkConfig(runtime="docker"), which=which_all, run=run)
             if c.name == "runtime version")
    assert v.detail == "27.1.1"


def test_analysis_checks_without_vision(tmp_path):
    checks = analysis_checks(tmp_path / "yolo26n.pt", find_spec=lambda name: object() if name == "librosa" else None)
    assert [(c.name, c.ok) for c in checks] == [("librosa", True), ("vision extra", True)]
    assert "uv sync --extra vision" in checks[1].detail


def test_analysis_checks_with_vision_and_missing_librosa(tmp_path):
    checks = analysis_checks(tmp_path / "yolo26n.pt", find_spec=lambda name: None if name == "librosa" else object())
    assert [(c.name, c.ok) for c in checks] == [("librosa", False), ("vision extra", True), ("YOLO weights", True)]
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
