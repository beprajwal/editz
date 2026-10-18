import tomllib
from pathlib import Path
from typing import Annotated, Literal

import typer
from pydantic import ValidationError

from editz import __version__
from editz import config as config_mod
from editz.config import Config, SdkConfig, find_config_path, load_config
from editz.doctor import run_checks
from editz.proc import run_passthrough
from editz.runtime import build_build_cmd, build_run_cmd, parse_mount

app = typer.Typer(no_args_is_help=True, add_completion=False)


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
    """editz: turn 360° footage into short-form vertical video."""


def _load_config() -> tuple[Config, Path | None]:
    """Resolve and load config; on any problem print one line to stderr and exit 2."""
    path: Path | None = None
    try:
        path = find_config_path()
        return load_config(path), path
    except FileNotFoundError as e:
        msg = str(e)
    except ValidationError as e:
        err = e.errors()[0]
        loc = ".".join(str(x) for x in err["loc"])
        msg = f"invalid config {path}: {loc}: {err['msg']}"
    except tomllib.TOMLDecodeError as e:
        msg = f"cannot parse {path}: {e}"
    typer.echo(f"editz: {msg}", err=True)
    raise typer.Exit(2)


def _sdk_config(gl: str | None) -> SdkConfig:
    cfg, _ = _load_config()
    return cfg.sdk if gl is None else cfg.sdk.model_copy(update={"gl": gl})


@app.command("build-image")
def build_image() -> None:
    """Build the amd64 SDK image from container/Containerfile."""
    cfg, _ = _load_config()
    container_dir = config_mod.REPO_ROOT / "container"
    containerfile = container_dir / "Containerfile"
    if not containerfile.exists():
        typer.echo(f"editz must run from a git checkout: {containerfile} not found", err=True)
        raise typer.Exit(1)
    cmd = build_build_cmd(cfg.sdk, container_dir)
    typer.echo(" ".join(cmd))
    raise typer.Exit(run_passthrough(cmd))


@app.command(context_settings={"allow_interspersed_args": False})
def sdk(
    cmd: Annotated[list[str], typer.Argument(help="Command to run inside the SDK image.")],
    mount: Annotated[list[str] | None, typer.Option("--mount", "-m", help="HOST:GUEST[:ro]")] = None,
    gl: Annotated[Literal["xvfb", "egl"] | None, typer.Option(help="Override GL mode.")] = None,
) -> None:
    """Run a command inside the SDK container, e.g. `editz sdk MediaSDKTest -help`."""
    try:
        mounts = [parse_mount(m) for m in mount or []]
    except ValueError as e:
        raise typer.BadParameter(str(e)) from e
    raise typer.Exit(run_passthrough(build_run_cmd(_sdk_config(gl), cmd, mounts)))


@app.command()
def doctor() -> None:
    """Check the runtime, Rosetta, SDK image, ffmpeg and software GL."""
    cfg, path = _load_config()
    typer.echo(f"config: {path}" if path else "config: defaults (no config.toml found)")
    checks = run_checks(cfg.sdk)
    for c in checks:
        mark = "ok  " if c.ok else "FAIL"
        typer.echo(f"[{mark}] {c.name}" + (f"  {c.detail}" if c.detail else ""))
    raise typer.Exit(0 if all(c.ok for c in checks) else 1)
