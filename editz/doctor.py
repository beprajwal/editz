import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass

from editz.config import SdkConfig
from editz.runtime import build_run_cmd

Runner = Callable[[list[str]], tuple[int, str]]


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""


def default_runner(cmd: list[str]) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)
    return p.returncode, p.stdout + p.stderr


def run_checks(
    cfg: SdkConfig,
    which: Callable[[str], str | None] = shutil.which,
    run: Runner = default_runner,
) -> list[Check]:
    cli = cfg.runtime
    path = which(cli)
    if path is None:
        return [Check(f"{cli} CLI", False, f"`{cli}` not on PATH")]
    checks = [Check(f"{cli} CLI", True, path)]

    code, _ = run(["pgrep", "-q", "oahd"])
    checks.append(Check("Rosetta", code == 0, "" if code == 0 else "softwareupdate --install-rosetta --agree-to-license"))

    if cli == "container":
        code, _ = run(["container", "system", "status"])
        checks.append(Check("container system", code == 0, "" if code == 0 else "container system start"))

    code, _ = run([cli, "image", "inspect", cfg.image])
    checks.append(Check("SDK image", code == 0, cfg.image if code == 0 else "missing: run `editz build-image`"))

    checks.append(Check("ffmpeg", which("ffmpeg") is not None, "" if which("ffmpeg") else "brew install ffmpeg"))

    if not all(c.ok for c in checks):
        return checks

    _, out = run(build_run_cmd(cfg, ["MediaSDKTest", "-help"]))
    ok = "-inputs" in out
    checks.append(Check("MediaSDK runs", ok, "" if ok else out[-400:]))

    if cfg.gl == "xvfb":
        _, out = run(build_run_cmd(cfg, ["glxinfo", "-B"]))
        ok = "llvmpipe" in out
        checks.append(Check("software GL (xvfb)", ok, "" if ok else out[-400:]))

    return checks
