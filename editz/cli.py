import subprocess
from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError

from editz import __version__
from editz.config import SdkConfig, load_config
from editz.doctor import run_checks
from editz.runtime import build_build_cmd, build_run_cmd, parse_mount

app = typer.Typer(no_args_is_help=True, add_completion=False)

REPO_ROOT = Path(__file__).resolve().parent.parent


def _print_version(value: bool) -> None:
    if value:
        typer.echo(__version__)
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool,
        typer.Option("--version", callback=_print_version, is_eager=True, help="Show version and exit."),
    ] = False,
) -> None:
    """editz: turn 360° footage into Instagram Reels."""


def _sdk_config(gl: str | None) -> SdkConfig:
    cfg = load_config().sdk
    if gl is None:
        return cfg
    try:
        return SdkConfig.model_validate({**cfg.model_dump(), "gl": gl})
    except ValidationError as e:
        raise typer.BadParameter(f"--gl must be 'xvfb' or 'egl' ({e.error_count()} error)") from e


@app.command("build-image")
def build_image() -> None:
    """Build the amd64 SDK image from container/Containerfile."""
    cmd = build_build_cmd(load_config().sdk, REPO_ROOT / "container")
    typer.echo(" ".join(cmd))
    raise typer.Exit(subprocess.call(cmd))


@app.command()
def sdk(
    cmd: Annotated[list[str], typer.Argument(help="Command to run inside the SDK image.")],
    mount: Annotated[list[str] | None, typer.Option("--mount", "-m", help="HOST:GUEST[:ro]")] = None,
    gl: Annotated[str | None, typer.Option(help="Override GL mode: xvfb | egl")] = None,
) -> None:
    """Run a command inside the SDK container, e.g. `editz sdk -- MediaSDKTest -help`."""
    try:
        mounts = [parse_mount(m) for m in mount or []]
    except ValueError as e:
        raise typer.BadParameter(str(e)) from e
    raise typer.Exit(subprocess.call(build_run_cmd(_sdk_config(gl), cmd, mounts)))


@app.command()
def doctor() -> None:
    """Check the runtime, Rosetta, SDK image, ffmpeg and software GL."""
    checks = run_checks(load_config().sdk)
    for c in checks:
        mark = "ok  " if c.ok else "FAIL"
        typer.echo(f"[{mark}] {c.name}" + (f"  {c.detail}" if c.detail else ""))
    raise typer.Exit(0 if all(c.ok for c in checks) else 1)
