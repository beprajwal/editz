# Plan 1 — MediaSDK Spike + Container Foundation

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Prove (go/no-go) that Insta360 MediaSDK 3.1.5 can stitch X5 footage, including selected-frame export, inside an amd64 Linux container on this Apple silicon Mac. Leave behind the `editz` Python package skeleton, config loading, the container-runtime wrapper, `editz build-image`, `editz sdk`, and `editz doctor`. Plans 2 and 3 build on these.

**Architecture:** A small Python CLI (`editz`, typer) builds `container run` / `docker run` commands from `config.toml` and runs SDK binaries in an x86_64 Ubuntu 22.04 image. The image holds the unpacked MediaSDK `.deb`, InsMetaDataSDK, and Mesa software GL. An entrypoint picks the GL mode (`xvfb` or `egl`). A bash spike script drives the stock `MediaSDKTest` binary through `editz sdk` across GL modes and records timings. No custom C++ in this plan; shims come in Plan 2.

**Tech Stack:** Python 3.12 (uv), typer, pydantic v2, pytest; apple/container 1.5.0 (Docker/Colima as fallback); Ubuntu 22.04 amd64; Mesa llvmpipe + Xvfb; ffmpeg/ffprobe on the host.

**Spec:** `docs/superpowers/specs/2026-10-18-editz-design.md`

**Facts this plan relies on (checked against the SDK zip on 2026-10-18):**
- The MediaSDK `.deb` (1.9 GB) installs to `/opt/MediaSDK-3.1.5-linux/` (`bin/MediaSDKTest`, `bin/models/`, `lib/`). Its `postinst` only prints text, so `dpkg -x` is a full install. RPATH is built in.
- The `.deb` bundles its own glvnd `libGL.so.1`, `libGLX.so.0`, `libGLdispatch.so.0`, and `Depends:` lists `libglfw3`, `libegl1`, `libx11-6`, `libjpeg-turbo8` (an Ubuntu 22.04 name). So GL most likely goes through GLX/GLFW, which needs an X display (Xvfb) plus Mesa's GLX vendor library (`libglx-mesa0`).
- The stock `MediaSDKTest` already supports selected-frame export: `-image_sequence_dir <dir> -export_frame_index 0-1-2-…` (hyphen-separated indices) `-image_type jpg|png`. So the spike needs no custom code. Note: stock `MediaSDKTest` only maps `-stitch_type` values `optflow` (default), `dynamicstitch` and `aistitch`; any other value (e.g. `template`) is silently ignored and falls back to optflow. TEMPLATE stitching is not reachable via stock `MediaSDKTest` (needs a Plan 2 shim).
- apple/container 1.5.0 flags: `run --rm --arch amd64 --cpus N --memory 16g --mount type=bind,source=…,target=…,readonly -e K=V`; `build --arch amd64 --tag T --file F CTX`; `image inspect`; `system status`; optional `run --rosetta`. Docker accepts the same `--mount` syntax.
- This Mac: 12 CPUs, 24 GB RAM, ~61 GB free disk. The image will be ~12–14 GB.

---

## File Structure

```
editz/                         # repo root: ~/projects/mine/editz
  pyproject.toml               # package + deps + `editz` entry point
  config.toml                  # project defaults (sdk runtime, image, resources, gl)
  .gitignore                   # + container/vendor/, .spike/
  editz/
    __init__.py                # __version__
    config.py                  # SdkConfig / Config models + load_config()
    runtime.py                 # Mount, parse_mount(), build_run_cmd(), build_build_cmd()
    doctor.py                  # Check, run_checks()
    cli.py                     # typer app: --version, build-image, sdk, doctor
  container/
    Containerfile              # 2-stage amd64 image: unpack .deb, then runtime
    entrypoint.sh              # GL mode setup (xvfb | egl), then exec
    .dockerignore              # keeps vendor/.tmp.* and vendor/mediasdk-dev out of the build context
    vendor/                    # (gitignored) mediasdk.deb, metadatasdk/, mediasdk-dev/
  scripts/
    vendor-sdks.sh             # pulls SDK artifacts out of ~/Downloads zip into container/vendor/
    spike.sh                   # runs the stitch matrix, writes .spike/<ts>/results.tsv
  docs/spike/
    2026-10-18-results.md      # written in Task 10: numbers + go/no-go
  tests/
    test_cli.py
    test_config.py
    test_runtime.py
    test_doctor.py
```

Each module has one job. `config.py` knows nothing about subprocesses. `runtime.py` only builds argv lists (pure, fully unit-tested). `doctor.py` takes injected `which` / `run` functions so it can be tested without a container. `cli.py` is thin wiring.

---

### Task 1: Prerequisites (manual, done by the user)

**Files:** none

- [ ] **Step 1: Install apple/container 1.5.0**

Download `container-1.5.0-installer-signed.pkg` from https://github.com/apple/container/releases/tag/1.5.0, double-click it, and enter your admin password. Then:

```bash
container system start
container system version
```
Expected: the version output mentions `1.5.0`. If `system start` asks to install a kernel, accept it.

- [ ] **Step 2: Confirm Rosetta is running**

```bash
pgrep -q oahd && echo rosetta-ok
```
Expected: `rosetta-ok`. If not: `softwareupdate --install-rosetta --agree-to-license`.

- [ ] **Step 3: Put a short X5 sample clip in place**

Copy one short X5 recording (5–15 s; any `.insv`, plus its `.lrv` if one exists) to `~/Movies/editz/samples/`. Note its exact filename. The spike uses it as `$CLIP`.

```bash
ls -la ~/Movies/editz/samples/
```
Expected: at least one `*.insv` file.

---

### Task 2: Python package scaffold

**Files:**
- Create: `pyproject.toml`, `editz/__init__.py`, `editz/cli.py`, `tests/test_cli.py`
- Modify: `.gitignore`

- [ ] **Step 1: Write `pyproject.toml`**

```toml
[project]
name = "editz"
version = "0.1.0"
description = "Agentic 360° footage to short-form vertical video pipeline"
requires-python = ">=3.12"
dependencies = [
    "typer>=0.12",
    "pydantic>=2.7",
]

[project.scripts]
editz = "editz.cli:app"

[dependency-groups]
dev = ["pytest>=8"]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.pytest.ini_options]
testpaths = ["tests"]
```

- [ ] **Step 2: Write `editz/__init__.py`**

```python
__version__ = "0.1.0"
```

- [ ] **Step 3: Write the failing test `tests/test_cli.py`**

```python
from typer.testing import CliRunner

from editz import __version__
from editz.cli import app

runner = CliRunner()


def test_version_flag_prints_version():
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert result.stdout.strip() == __version__
```

- [ ] **Step 4: Run the test to verify it fails**

Run: `cd ~/projects/mine/editz && uv sync --python 3.12 && uv run pytest tests/test_cli.py -v`
Expected: FAIL / collection error, `ModuleNotFoundError: No module named 'editz.cli'`.

- [ ] **Step 5: Write minimal `editz/cli.py`**

```python
from typing import Annotated

import typer

from editz import __version__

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
```

- [ ] **Step 6: Run the test to verify it passes**

Run: `uv run pytest tests/test_cli.py -v`
Expected: `1 passed`.

- [ ] **Step 7: Extend `.gitignore`**

Append these lines to `.gitignore`:
```
container/vendor/
.spike/
.pytest_cache/
```

- [ ] **Step 8: Commit**

```bash
git add pyproject.toml uv.lock editz/__init__.py editz/cli.py tests/test_cli.py .gitignore
git commit -m "feat: scaffold editz package with --version"
```

---

### Task 3: Config loading

**Files:**
- Create: `editz/config.py`, `config.toml`, `tests/test_config.py`

- [ ] **Step 1: Write the failing tests `tests/test_config.py`**

```python
from pathlib import Path

import pytest
from pydantic import ValidationError

from editz.config import Config, load_config


def test_defaults_when_file_missing(tmp_path: Path):
    cfg = load_config(tmp_path / "nope.toml")
    assert cfg == Config()
    assert cfg.sdk.runtime == "container"
    assert cfg.sdk.image == "editz-sdk:3.1.5"
    assert cfg.sdk.cpus == 8
    assert cfg.sdk.memory == "16g"
    assert cfg.sdk.gl == "xvfb"


def test_file_overrides_defaults(tmp_path: Path):
    p = tmp_path / "config.toml"
    p.write_text('[sdk]\nruntime = "docker"\ncpus = 4\ngl = "egl"\n')
    cfg = load_config(p)
    assert cfg.sdk.runtime == "docker"
    assert cfg.sdk.cpus == 4
    assert cfg.sdk.gl == "egl"
    assert cfg.sdk.memory == "16g"  # untouched default


def test_invalid_runtime_rejected(tmp_path: Path):
    p = tmp_path / "config.toml"
    p.write_text('[sdk]\nruntime = "podman"\n')
    with pytest.raises(ValidationError):
        load_config(p)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/test_config.py -v`
Expected: FAIL, `ModuleNotFoundError: No module named 'editz.config'`.

- [ ] **Step 3: Write `editz/config.py`**

```python
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel


class SdkConfig(BaseModel):
    runtime: Literal["container", "docker"] = "container"
    image: str = "editz-sdk:3.1.5"
    cpus: int = 8
    memory: str = "16g"
    gl: Literal["xvfb", "egl"] = "xvfb"


class Config(BaseModel):
    sdk: SdkConfig = SdkConfig()


def load_config(path: Path | None = None) -> Config:
    path = path or Path("config.toml")
    if not path.exists():
        return Config()
    with path.open("rb") as f:
        return Config.model_validate(tomllib.load(f))
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/test_config.py -v`
Expected: `3 passed`.

- [ ] **Step 5: Write the repo's `config.toml`**

```toml
# editz project defaults. Every key is optional; see editz/config.py for defaults.

[sdk]
runtime = "container"      # "container" (apple/container) or "docker"
image = "editz-sdk:3.1.5"
cpus = 8
memory = "16g"             # 8K stitching needs well above the 1 GB apple/container default
gl = "xvfb"                # "xvfb" (GLX on a virtual X server) or "egl" (surfaceless EGL)
```

- [ ] **Step 6: Commit**

```bash
git add editz/config.py config.toml tests/test_config.py
git commit -m "feat: config.toml loading with sdk runtime settings"
```

---

### Task 4: Container command builder

**Files:**
- Create: `editz/runtime.py`, `tests/test_runtime.py`

- [ ] **Step 1: Write the failing tests `tests/test_runtime.py`**

```python
from pathlib import Path

import pytest

from editz.config import SdkConfig
from editz.runtime import Mount, build_build_cmd, build_run_cmd, parse_mount


def test_run_cmd_apple_container():
    cfg = SdkConfig()
    mounts = [Mount(Path("/clips"), "/in", readonly=True), Mount(Path("/out"), "/out")]
    cmd = build_run_cmd(cfg, ["MediaSDKTest", "-help"], mounts)
    assert cmd == [
        "container", "run", "--rm", "--arch", "amd64",
        "--cpus", "8", "--memory", "16g",
        "--mount", "type=bind,source=/clips,target=/in,readonly",
        "--mount", "type=bind,source=/out,target=/out",
        "-e", "EDITZ_GL=xvfb",
        "editz-sdk:3.1.5", "MediaSDKTest", "-help",
    ]


def test_run_cmd_docker_uses_platform_flag():
    cfg = SdkConfig(runtime="docker", cpus=4, memory="8g", gl="egl")
    cmd = build_run_cmd(cfg, ["true"])
    assert cmd == [
        "docker", "run", "--rm", "--platform", "linux/amd64",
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


def test_parse_mount_readwrite_expands_home():
    m = parse_mount("~/Movies:/out")
    assert m.source == Path("~/Movies").expanduser().resolve()
    assert m.target == "/out"
    assert m.readonly is False


@pytest.mark.parametrize("bad", ["/only-one", "/a:relative", "/a:/b:rw", ""])
def test_parse_mount_rejects_bad_specs(bad: str):
    with pytest.raises(ValueError):
        parse_mount(bad)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/test_runtime.py -v`
Expected: FAIL, `ModuleNotFoundError: No module named 'editz.runtime'`.

- [ ] **Step 3: Write `editz/runtime.py`**

```python
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from editz.config import SdkConfig


@dataclass(frozen=True)
class Mount:
    source: Path
    target: str
    readonly: bool = False

    def arg(self) -> str:
        spec = f"type=bind,source={self.source},target={self.target}"
        return f"{spec},readonly" if self.readonly else spec


def parse_mount(spec: str) -> Mount:
    """Parse 'HOST:GUEST' or 'HOST:GUEST:ro'."""
    parts = spec.split(":")
    if len(parts) not in (2, 3) or not parts[0]:
        raise ValueError(f"mount must be HOST:GUEST[:ro], got {spec!r}")
    if not parts[1].startswith("/"):
        raise ValueError(f"guest path must be absolute, got {parts[1]!r}")
    if len(parts) == 3 and parts[2] != "ro":
        raise ValueError(f"only ':ro' is allowed as a mount option, got {parts[2]!r}")
    return Mount(Path(parts[0]).expanduser().resolve(), parts[1], readonly=len(parts) == 3)


def _base(cfg: SdkConfig, verb: str) -> list[str]:
    if cfg.runtime == "container":
        return ["container", verb, "--arch", "amd64"] if verb == "build" else ["container", verb, "--rm", "--arch", "amd64"]
    return ["docker", verb, "--platform", "linux/amd64"] if verb == "build" else ["docker", verb, "--rm", "--platform", "linux/amd64"]


def build_run_cmd(
    cfg: SdkConfig,
    args: Sequence[str],
    mounts: Sequence[Mount] = (),
    env: Mapping[str, str] | None = None,
) -> list[str]:
    cmd = _base(cfg, "run") + ["--cpus", str(cfg.cpus), "--memory", cfg.memory]
    for m in mounts:
        cmd += ["--mount", m.arg()]
    for key, value in sorted({**(env or {}), "EDITZ_GL": cfg.gl}.items()):
        cmd += ["-e", f"{key}={value}"]
    return cmd + [cfg.image, *args]


def build_build_cmd(cfg: SdkConfig, context: Path) -> list[str]:
    return _base(cfg, "build") + [
        "--tag", cfg.image, "--file", str(context / "Containerfile"), str(context),
    ]
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/test_runtime.py -v`
Expected: `11 passed` (8 tests; the parametrized one expands to 4 cases).

- [ ] **Step 5: Commit**

```bash
git add editz/runtime.py tests/test_runtime.py
git commit -m "feat: container/docker run and build command builders"
```

---

### Task 5: `editz build-image` and `editz sdk`

**Files:**
- Modify: `editz/cli.py`
- Test: `tests/test_cli.py`

- [ ] **Step 1: Add the failing tests to `tests/test_cli.py`**

Append:

```python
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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/test_cli.py -v`
Expected: the 5 new tests FAIL (`No such command 'sdk'` / `'build-image'`, `AttributeError: REPO_ROOT`); the version test still passes.

- [ ] **Step 3: Replace `editz/cli.py` with the wired version**

```python
import subprocess
from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError

from editz import __version__
from editz.config import SdkConfig, load_config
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
    """editz: turn 360° footage into short-form vertical video."""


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
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest -v`
Expected: all tests pass (`20 passed`).

- [ ] **Step 5: Commit**

```bash
git add editz/cli.py tests/test_cli.py
git commit -m "feat: editz build-image and editz sdk commands"
```

---

### Task 6: `editz doctor`

**Files:**
- Create: `editz/doctor.py`, `tests/test_doctor.py`
- Modify: `editz/cli.py`

- [ ] **Step 1: Write the failing tests `tests/test_doctor.py`**

```python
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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/test_doctor.py -v`
Expected: FAIL, `ModuleNotFoundError: No module named 'editz.doctor'`.

- [ ] **Step 3: Write `editz/doctor.py`**

```python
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
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest tests/test_doctor.py -v`
Expected: `5 passed`.

- [ ] **Step 5: Add the `doctor` command to `editz/cli.py`**

Add the import below the existing imports:
```python
from editz.doctor import run_checks
```
Append to the end of the file:
```python
@app.command()
def doctor() -> None:
    """Check the runtime, Rosetta, SDK image, ffmpeg and software GL."""
    checks = run_checks(load_config().sdk)
    for c in checks:
        mark = "ok  " if c.ok else "FAIL"
        typer.echo(f"[{mark}] {c.name}" + (f"  {c.detail}" if c.detail else ""))
    raise typer.Exit(0 if all(c.ok for c in checks) else 1)
```

- [ ] **Step 6: Run the full suite**

Run: `uv run pytest -v`
Expected: `25 passed`.

- [ ] **Step 7: Commit**

```bash
git add editz/doctor.py editz/cli.py tests/test_doctor.py
git commit -m "feat: editz doctor checks runtime, image, ffmpeg and GL"
```

---

### Task 7: Vendor the SDK artifacts

**Files:**
- Create: `scripts/vendor-sdks.sh`

- [ ] **Step 1: Write `scripts/vendor-sdks.sh`**

```bash
#!/usr/bin/env bash
# Pull the MediaSDK .deb, its headers/examples, and InsMetaDataSDK out of the
# Insta360 Linux SDK zip into container/vendor/ (gitignored).
# Usage: scripts/vendor-sdks.sh [path/to/Linux_CameraSDK-2.1.8_MediaSDK-3.1.5.zip]
set -euo pipefail

ZIP="${1:-$HOME/Downloads/Linux_CameraSDK-2.1.8_MediaSDK-3.1.5.zip}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$ROOT/container/vendor"
P="Linux_CameraSDK-2.1.8_MediaSDK-3.1.5"
MEDIA_TGZ="$P/MediaSDK-3.1.5-20260819-linux64.tar_1787191716602.gz"
META_TGZ="$P/InsMetaDataSDK-20260629_184813-2.0.2-linux64-default.tar_1782730793365.gz"
M="MediaSDK-3.1.5-20260819-linux64"

[ -f "$ZIP" ] || { echo "zip not found: $ZIP" >&2; exit 1; }
mkdir -p "$OUT"

rm -rf "$OUT"/.tmp.*

if [ ! -f "$OUT/mediasdk.deb" ] || [ ! -f "$OUT/mediasdk-dev/include/ins_stitcher.h" ]; then
  echo "extracting MediaSDK (one 2 GB stream pass)..."
  TMP="$(mktemp -d "$OUT/.tmp.XXXXXX")"
  trap 'rm -rf "$TMP"' EXIT
  unzip -p "$ZIP" "$MEDIA_TGZ" | tar xz -C "$TMP" \
    "$M/MediaSDK-3.1.5-linux-amd64.deb" "$M/include" "$M/example"
  rm -rf "$OUT/mediasdk-dev"
  mkdir -p "$OUT/mediasdk-dev"
  mv "$TMP/$M/include" "$TMP/$M/example" "$OUT/mediasdk-dev/"
  mv "$TMP/$M/MediaSDK-3.1.5-linux-amd64.deb" "$OUT/mediasdk.deb"
fi

echo "extracting InsMetaDataSDK..."
rm -rf "$OUT/metadatasdk"
mkdir -p "$OUT/metadatasdk"
unzip -p "$ZIP" "$META_TGZ" | tar xz -C "$OUT/metadatasdk" --strip-components=1

ls -la "$OUT" "$OUT/metadatasdk"
shasum -a 256 "$OUT/mediasdk.deb"
```

- [ ] **Step 2: Run it**

Run: `chmod +x scripts/vendor-sdks.sh && scripts/vendor-sdks.sh`
Expected: `container/vendor/` contains `mediasdk.deb` (~1.9 GB), `mediasdk-dev/include/ins_stitcher.h`, `metadatasdk/lib/libInsMetaDataSDK.so`, `metadatasdk/include/metaData.h`, followed by a sha256 line. A second run skips the MediaSDK extraction.

- [ ] **Step 3: Confirm vendor files are ignored by git**

Run: `git status --porcelain container/`
Expected: no output.

- [ ] **Step 4: Commit**

```bash
git add scripts/vendor-sdks.sh
git commit -m "build: script to vendor Insta360 SDK artifacts"
```

---

### Task 8: SDK image (Containerfile + entrypoint)

**Files:**
- Create: `container/Containerfile`, `container/entrypoint.sh`, `container/.dockerignore`

- [ ] **Step 1: Write `container/entrypoint.sh`**

```sh
#!/bin/sh
# Set up software OpenGL for MediaSDK, then run the given command.
#   EDITZ_GL=xvfb : GLX on a virtual X server (Mesa llvmpipe via glvnd vendor "mesa")
#   EDITZ_GL=egl  : surfaceless EGL (Mesa llvmpipe), no X server
set -e

export LIBGL_ALWAYS_SOFTWARE=1
export GALLIUM_DRIVER=llvmpipe

case "${EDITZ_GL:-xvfb}" in
  xvfb)
    export __GLX_VENDOR_LIBRARY_NAME=mesa
    export DISPLAY=:99
    Xvfb :99 -screen 0 1920x1080x24 -nolisten tcp >/tmp/xvfb.log 2>&1 &
    i=0
    while [ ! -S /tmp/.X11-unix/X99 ] && [ $i -lt 200 ]; do sleep 0.1; i=$((i + 1)); done
    [ -S /tmp/.X11-unix/X99 ] || { echo "Xvfb failed to start:" >&2; cat /tmp/xvfb.log >&2; exit 90; }
    ;;
  egl)
    export EGL_PLATFORM=surfaceless
    export __EGL_VENDOR_LIBRARY_FILENAMES=/usr/share/glvnd/egl_vendor.d/50_mesa.json
    ;;
  *)
    echo "unknown EDITZ_GL=$EDITZ_GL (want xvfb|egl)" >&2; exit 91 ;;
esac

exec "$@"
```

- [ ] **Step 1b: Write `container/.dockerignore`**

```
vendor/.tmp.*
vendor/mediasdk-dev
```

- [ ] **Step 2: Write `container/Containerfile`**

```dockerfile
# editz SDK image: Insta360 MediaSDK 3.1.5 + InsMetaDataSDK 2.0.2 on Ubuntu 22.04 amd64,
# with Mesa software GL. Build context = container/ (needs vendor/ from scripts/vendor-sdks.sh).

FROM --platform=linux/amd64 ubuntu:22.04 AS unpack
COPY vendor/mediasdk.deb /tmp/mediasdk.deb
# postinst only prints text, so dpkg -x is a complete install; keeps the 1.9 GB .deb out of the final image
RUN mkdir /unpacked && dpkg -x /tmp/mediasdk.deb /unpacked
COPY vendor/metadatasdk/ /unpacked/opt/InsMetaDataSDK/

FROM --platform=linux/amd64 ubuntu:22.04
ENV DEBIAN_FRONTEND=noninteractive
# First line = the .deb's Depends: list; second = Mesa software GL, Xvfb, tini (PID 1 signal forwarding) and GL diagnostics; third = libs the .deb links but does not declare (found with ldd)
RUN apt-get update && apt-get install -y --no-install-recommends \
      libx11-6 libgomp1 libxcb1 libpng16-16 libgl1 libglx0 libglvnd0 libegl1 libjpeg-turbo8 libxdmcp6 libbsd0 libxau6 libmd0 libxext6 libvulkan1 libglfw3 libdc1394-dev libopenblas0 \
      libgl1-mesa-dri libglx-mesa0 libegl-mesa0 mesa-utils xvfb tini ca-certificates \
      libtiff5 libgtk-3-0 \
 && rm -rf /var/lib/apt/lists/*
COPY --from=unpack /unpacked/opt/ /opt/
COPY entrypoint.sh /usr/local/bin/editz-entrypoint
RUN chmod +x /usr/local/bin/editz-entrypoint \
 && echo /opt/InsMetaDataSDK/lib > /etc/ld.so.conf.d/insmeta.conf \
 && ldconfig
ENV PATH=/opt/MediaSDK-3.1.5-linux/bin:$PATH
ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/editz-entrypoint"]
CMD ["MediaSDKTest", "-help"]
```

- [ ] **Step 3: Give the builder enough resources**

The apple/container builder defaults to 2 CPUs / 2 GB, which is too small for this image.

```bash
container builder stop 2>/dev/null; container builder delete 2>/dev/null
container builder start --cpus 8 --memory 8g
```
Expected: the builder starts with no error.

- [ ] **Step 4: Build the image**

Run: `uv run editz build-image`
Expected: the command echoes `container build --arch amd64 --tag editz-sdk:3.1.5 ...`, then finishes with exit 0. The first build takes a while (1.9 GB context plus the apt layer). Known issue: the image is ~12 GB and the builder transiently needs ~25 GB of disk.
If apt fails on a package name, fix that package name only, rebuild, and record the change in the results doc (Task 10).

- [ ] **Step 5: Smoke test the binary**

Run: `uv run editz sdk -- MediaSDKTest -help | head -20`
Expected: a usage table that includes `-inputs`.
If you get `exec format error` or a Rosetta error: add `--rosetta` after `--arch amd64` in `_base()` for `run`, re-run `uv run pytest`, and record it in the results doc.
If you get `error while loading shared libraries: X`: run `uv run editz sdk -- sh -c 'ldd /opt/MediaSDK-3.1.5-linux/bin/MediaSDKTest | grep "not found"'`, add the Ubuntu package that provides each missing library to the apt line, and rebuild.

- [ ] **Step 6: Run doctor**

Run: `uv run editz doctor`
Expected: every line is `[ok  ]`, including `software GL (xvfb)` (glxinfo reports `llvmpipe`).
A FAIL on `software GL (xvfb)` is a finding, not a blocker: record the glxinfo output and continue to Task 9, which also tries `egl`.

- [ ] **Step 7: Commit**

```bash
git add container/Containerfile container/entrypoint.sh
git commit -m "build: amd64 SDK image with Mesa software GL"
```

---

### Task 9: Spike script

**Files:**
- Create: `scripts/spike.sh`

- [ ] **Step 1: Write `scripts/spike.sh`**

```bash
#!/usr/bin/env bash
# Stitch spike: does MediaSDK work in the container, and how fast?
# Usage: scripts/spike.sh /path/to/clip.insv [gl modes...]   (default modes: xvfb egl)
# Writes .spike/<timestamp>/results.tsv plus all outputs and logs.
set -uo pipefail
trap 'echo interrupted >&2; exit 130' INT

[ -f "${1:-}" ] || { echo "usage: $0 clip.insv [gl modes...]" >&2; exit 2; }
CLIP="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"; shift
if [ $# -gt 0 ]; then MODES=("$@"); else MODES=(xvfb egl); fi
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
RUN_DIR="$ROOT/.spike/$(date +%Y%m%d-%H%M%S)"
mkdir -p "$RUN_DIR"
NAME="$(basename "$CLIP")"
IN_DIR="$(dirname "$CLIP")"
TSV="$RUN_DIR/results.tsv"
FRAMES=60
INDEX="$(seq -s- 0 $((FRAMES - 1)))"

printf 'mode\ttest\texit\tseconds\tresult\n' > "$TSV"

sdk() {  # sdk <mode> <args...>
  local mode="$1"; shift
  (cd "$ROOT" && uv run editz sdk --gl "$mode" -m "$IN_DIR:/in:ro" -m "$RUN_DIR:/out" -- "$@")
}

record() {  # record <mode> <test> <exit> <seconds> <result>
  printf '%s\t%s\t%s\t%s\t%s\n' "$@" | tee -a "$TSV"
}

CPU_FLAGS=(-disable_cuda -enable_soft_decode -enable_soft_encode -image_processing_accel cpu)

probe_dims() { ffprobe -v error -select_streams v:0 -show_entries stream=width,height -of csv=p=0 "$1" 2>/dev/null; }

echo "clip: $CLIP" | tee "$RUN_DIR/info.txt"
ffprobe -v error -show_entries format=duration:stream=index,codec_name,width,height,r_frame_rate -of compact "$CLIP" | tee -a "$RUN_DIR/info.txt"

for MODE in "${MODES[@]}"; do
  mkdir -p "$RUN_DIR/$MODE/frames_optflow" "$RUN_DIR/$MODE/frames_dynamic"

  # 0) container start-up overhead (subtract from the tests below)
  t0=$(date +%s)
  sdk "$MODE" true > "$RUN_DIR/$MODE/baseline.log" 2>&1
  code=$?; t=$(( $(date +%s) - t0 ))
  [ "$code" -eq 130 ] && exit 130
  record "$MODE" baseline_overhead "$code" "$t" "-"

  # 1) whole-clip OPTFLOW stitch at proxy size
  t0=$(date +%s)
  sdk "$MODE" MediaSDKTest "${CPU_FLAGS[@]}" -inputs "/in/$NAME" -output "/out/$MODE/optflow_1920.mp4" \
      -stitch_type optflow -output_size 1920x960 > "$RUN_DIR/$MODE/optflow.log" 2>&1
  code=$?; t=$(( $(date +%s) - t0 ))
  [ "$code" -eq 130 ] && exit 130
  record "$MODE" optflow_1920_mp4 "$code" "$t" "$(probe_dims "$RUN_DIR/$MODE/optflow_1920.mp4" || echo none)"

  # 2) selected-frame export, OPTFLOW, 3840x1920 JPG
  t0=$(date +%s)
  sdk "$MODE" MediaSDKTest "${CPU_FLAGS[@]}" -inputs "/in/$NAME" -image_sequence_dir "/out/$MODE/frames_optflow" \
      -image_type jpg -export_frame_index "$INDEX" -stitch_type optflow -output_size 3840x1920 \
      > "$RUN_DIR/$MODE/frames_optflow.log" 2>&1
  code=$?; t=$(( $(date +%s) - t0 ))
  [ "$code" -eq 130 ] && exit 130
  n=$(find "$RUN_DIR/$MODE/frames_optflow" -type f | wc -l | tr -d ' ')
  first=$(find "$RUN_DIR/$MODE/frames_optflow" -type f | sort | head -1)
  record "$MODE" frames_optflow_3840 "$code" "$t" "${n}files $( [ -n "$first" ] && probe_dims "$first")"

  # 3) selected-frame export, DYNAMICSTITCH + FlowState + denoise, 3840x1920 JPG (the real pipeline setting)
  t0=$(date +%s)
  sdk "$MODE" MediaSDKTest "${CPU_FLAGS[@]}" -inputs "/in/$NAME" -image_sequence_dir "/out/$MODE/frames_dynamic" \
      -image_type jpg -export_frame_index "$INDEX" -stitch_type dynamicstitch -output_size 3840x1920 \
      -enable_flowstate -enable_denoise > "$RUN_DIR/$MODE/frames_dynamic.log" 2>&1
  code=$?; t=$(( $(date +%s) - t0 ))
  [ "$code" -eq 130 ] && exit 130
  n=$(find "$RUN_DIR/$MODE/frames_dynamic" -type f | wc -l | tr -d ' ')
  first=$(find "$RUN_DIR/$MODE/frames_dynamic" -type f | sort | head -1)
  record "$MODE" frames_dynamic_3840 "$code" "$t" "${n}files $( [ -n "$first" ] && probe_dims "$first")"
done

echo
echo "results: $TSV"
column -t -s $'\t' "$TSV"
```

- [ ] **Step 2: Syntax check**

Run: `chmod +x scripts/spike.sh && bash -n scripts/spike.sh && echo syntax-ok`
Expected: `syntax-ok`.

- [ ] **Step 3: Commit**

```bash
git add scripts/spike.sh
git commit -m "test: stitch spike script for MediaSDK in container"
```

---

### Task 10: Run the spike and decide

**Files:**
- Create: `docs/spike/2026-10-18-results.md`

- [ ] **Step 1: Run the spike on the sample clip**

Run: `scripts/spike.sh ~/Movies/editz/samples/<clip>.insv`
Expected: a table with 8 rows (2 modes × (`baseline_overhead` + 3 tests)). For a passing mode, `optflow_1920_mp4` shows `1920,960`, and both frame tests show `60files 3840,1920`.
The `egl` mode is expected to fail (the bundled GLX/GLFW is an X11 build with no bundled libEGL, and jammy's mesa-utils has no `eglinfo`); record that as a finding, not a blocker.
If a test fails, look at its log in `.spike/<ts>/<mode>/*.log` for `E_CREATE_OFFSCREEN` (GL), `E_OPEN_FILE` / `E_PARSE_METADATA` (input), or a crash.

- [ ] **Step 2: Look at the frames**

Run: `open .spike/<ts>/xvfb/frames_dynamic/` (or the `egl` folder, whichever passed)
Check: the frames are proper equirectangular 2:1 images, the stitch seam is clean, and they aren't black or garbled. Note what you see.

- [ ] **Step 3: If no mode passed, run the fallback ladder in this order and stop at the first that works**

1. Add `--rosetta` to the `container run` argv in `editz/runtime.py` `_base()`, update `tests/test_runtime.py` to match, run `uv run pytest`, then re-run the spike.
2. Switch the runtime to Docker/Colima: set `runtime = "docker"` in `config.toml`, then `colima start --arch x86_64 --vm-type vz --vz-rosetta --cpu 8 --memory 16`, `uv run editz build-image`, and re-run the spike.
3. If neither works: the outcome is **NO-GO for local stitching**, and Plan 2 uses the manual Insta360 Studio import path (`editz import-stitched`) from the spec.

- [ ] **Step 4: Write `docs/spike/2026-10-18-results.md`**

Use this structure and fill in every value from `results.tsv`:

```markdown
# MediaSDK spike results — 2026-10-18

**Decision:** GO | GO-SLOW | NO-GO  (rules below)

Clip: <name>, <duration> s, <codec> <w>x<h> @ <fps>
Runtime: apple/container 1.5.0 (or docker/colima), --cpus 8 --memory 16g, extra flags: <none | --rosetta>
Image changes vs plan: <none | packages added>

| GL mode | Test | Exit | Seconds | Result | Throughput (subtract `baseline_overhead` seconds from each test before computing throughput) |
| --- | --- | --- | --- | --- | --- |
| xvfb | optflow_1920_mp4 | | | | <clip seconds / wall seconds>× realtime |
| xvfb | frames_optflow_3840 | | | | <60 / seconds> fps |
| xvfb | frames_dynamic_3840 | | | | <60 / seconds> fps |
| egl | ... | | | | |

Visual check: <seams, exposure, artifacts>
Winning GL mode → set as `gl` default in config.toml: <xvfb | egl>

Projection for a 30 s reel (900 frames at 30 fps) with dynamicstitch @ 3840x1920:
<900 / fps> s ≈ <minutes> min
```

Decision rules:
- **GO:** at least one GL mode passes all 3 tests, and `frames_dynamic_3840` reaches ≥ 0.5 fps (a 30 s reel stitches in ≤ 30 min).
- **GO-SLOW:** all 3 tests pass but dynamic throughput is < 0.5 fps. The pipeline still works (stitch only selected frames, possibly overnight). Plan 2 defaults to `optflow` for drafts (template via shim in Plan 2) and `dynamicstitch` only for the final.
- **NO-GO:** no GL mode or fallback produces correct frames. Plan 2 uses manual Studio import.

- [ ] **Step 5: Set the winning GL mode as the default**

If the winner is `egl`, change `gl = "xvfb"` to `gl = "egl"` in `config.toml`. If it's `xvfb`, change nothing.

- [ ] **Step 6: Commit**

```bash
git add docs/spike/2026-10-18-results.md config.toml editz/runtime.py tests/test_runtime.py
git commit -m "docs: MediaSDK spike results and go/no-go"
```

---

## What comes next

- **Plan 2 (`editz` CLI)** is written after Task 10, because the spike decides the stitch backend, the GL default, the speed budget, and whether the draft/final stitch-type split is needed. It covers: the C++ shims (`ins-probe`, `ins-telemetry`, `ins-stitch-frames`) compiled into the image; `new`/`add`/`probe`/`telemetry`/`proxy`/`candidates`/`beats`/`music *`/`fonts *`/`stitch-frames`/`reframe`/`grade`/`bake-lut`/`looks`/`text-preview`/`compose`/`export`/`import-stitched`; the golden test clip.
- **Plan 3 (agents)** covers: schemas, the Agent SDK orchestrator, Scout, Director, Colorist, Cameraman, Editor/QA, both checkpoints, `--auto`, `--reels`.
