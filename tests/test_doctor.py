from editz.config import SdkConfig
from editz.doctor import run_checks


def which_all(name: str) -> str | None:
    return f"/usr/bin/{name}"


def make_runner(responses: dict[str, tuple[int, str]]):
    """Match on the first argv element that appears as a key in `responses`."""
    seen: list[list[str]] = []

    def run(cmd: list[str]) -> tuple[int, str]:
        seen.append(cmd)
        for key, resp in responses.items():
            if key in cmd:
                return resp
        return 0, ""

    run.seen = seen  # type: ignore[attr-defined]
    return run


def test_missing_runtime_cli_stops_early():
    checks = run_checks(SdkConfig(), which=lambda n: None, run=make_runner({}))
    assert [(c.name, c.ok) for c in checks] == [("container CLI", False)]


def test_all_green():
    run = make_runner({"MediaSDKTest": (0, "usage ... -inputs ..."), "glxinfo": (0, "OpenGL renderer string: llvmpipe")})
    checks = run_checks(SdkConfig(), which=which_all, run=run)
    names = [c.name for c in checks]
    assert names == ["container CLI", "Rosetta", "container system", "SDK image", "ffmpeg", "MediaSDK runs", "software GL (xvfb)"]
    assert all(c.ok for c in checks), checks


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
