import functools
import platform
import shutil
import subprocess
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from editz.config import SdkConfig

PROBE_TIMEOUT = 15


class RuntimeUnavailable(Exception):
    """No usable container runtime; the message says what to install or start (the CLI prints it, exit 1)."""

    @property
    def message(self) -> str:
        return str(self)


@dataclass(frozen=True)
class Selection:
    cli: str
    note: str = ""  # one line explaining a non-obvious choice (shown by doctor)


def _probe(cmd: list[str]) -> bool:
    try:
        return subprocess.run(cmd, capture_output=True, timeout=PROBE_TIMEOUT).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def select_runtime(
    configured: str = "auto",
    which: Callable[[str], str | None] = shutil.which,
    ok: Callable[[list[str]], bool] = _probe,
    system: str | None = None,
) -> Selection:
    """Pick the container CLI. An explicit setting wins; "auto" means:
    macOS: apple `container` if installed (and its service runs; else Docker if reachable, else an error);
    otherwise `docker` (whatever engine its context points at: Docker Desktop, Colima, OrbStack, Podman's shim ...);
    Linux: `docker`, else `podman`."""
    if configured != "auto":
        return Selection(configured)
    system = system or platform.system()
    docker = which("docker") is not None
    if system == "Darwin" and which("container"):
        if ok(["container", "system", "status"]):
            return Selection("container")
        if docker and ok(["docker", "info"]):
            return Selection("docker", "apple/container is installed but its system service is not running, using "
                                       "docker (`container system start` switches back)")
        raise RuntimeUnavailable(
            "apple/container is installed but not running, and no Docker engine is reachable. "
            "Start one: `container system start`, or start Docker Desktop / Colima / OrbStack.")
    if docker:
        return Selection("docker")
    if system != "Darwin" and which("podman"):
        return Selection("podman")
    hint = ("install apple/container (`brew install container`) or Docker (Docker Desktop, Colima, OrbStack)"
            if system == "Darwin" else "install Docker or Podman (e.g. `sudo apt-get install docker.io` or `podman`)")
    raise RuntimeUnavailable(f"no container runtime found: {hint}.")


@functools.lru_cache(maxsize=1)
def _auto_selection() -> Selection:
    return select_runtime("auto")


def runtime_cli(cfg: SdkConfig) -> str:
    """The container CLI to run: the configured one, or (for "auto") the selection, made once per process."""
    return cfg.runtime if cfg.runtime != "auto" else _auto_selection().cli


@dataclass(frozen=True)
class Mount:
    source: Path
    target: str
    readonly: bool = False

    def __post_init__(self) -> None:
        for value in (str(self.source), self.target):
            if "," in value or "=" in value:
                raise ValueError(f"mount paths must not contain ',' or '=': {value!r}")

    def arg(self) -> str:
        spec = f"type=bind,source={self.source},target={self.target}"
        return f"{spec},readonly" if self.readonly else spec


def parse_mount(spec: str) -> Mount:
    """Parse 'HOST:GUEST' or 'HOST:GUEST:ro'."""
    parts = spec.split(":")
    if len(parts) not in (2, 3) or not parts[0]:
        raise ValueError(
            f"mount must be HOST:GUEST[:ro] (host paths containing ':' are not supported), got {spec!r}"
        )
    if not parts[1].startswith("/"):
        raise ValueError(f"guest path must be absolute, got {parts[1]!r}")
    if len(parts) == 3 and parts[2] != "ro":
        raise ValueError(
            f"only ':ro' is allowed as a mount option (host paths containing ':' are not supported), got {parts[2]!r}"
        )
    source = Path(parts[0]).expanduser().resolve()
    if not source.exists():
        raise ValueError(f"host path does not exist: {source}")
    return Mount(source, parts[1], readonly=len(parts) == 3)


def _base(cfg: SdkConfig, verb: str) -> list[str]:
    cli = runtime_cli(cfg)
    cmd = [cli, verb]
    if verb == "run":
        cmd.append("--rm")
    cmd += ["--arch", "amd64"] if cli == "container" else ["--platform", "linux/amd64"]
    if verb == "run" and cli == "container" and cfg.rosetta:
        cmd.append("--rosetta")
    return cmd


def new_container_name() -> str:
    return f"editz-{uuid.uuid4().hex[:8]}"


def container_name(argv: Sequence[str]) -> str | None:
    """The `--name` of a `run` argv (None for anything else). Signals must go to the container by name: apple/container
    1.5.0 does not forward SIGINT/SIGTERM sent to the `container run` client (upstream bug #1941)."""
    if len(argv) > 2 and argv[1] == "run" and "--name" in argv:
        i = argv.index("--name")
        return argv[i + 1] if i + 1 < len(argv) else None
    return None


def build_run_cmd(
    cfg: SdkConfig,
    args: Sequence[str],
    mounts: Sequence[Mount] = (),
    env: Mapping[str, str] | None = None,
    name: str | None = None,
) -> list[str]:
    """Build a `run` argv, always with a unique `--name` (see container_name). The config's `gl` always wins over
    any caller-supplied EDITZ_GL."""
    cmd = _base(cfg, "run") + ["--name", name or new_container_name(), "--cpus", str(cfg.cpus), "--memory", cfg.memory]
    for m in mounts:
        cmd += ["--mount", m.arg()]
    for key, value in sorted({**(env or {}), "EDITZ_GL": cfg.gl}.items()):
        cmd += ["-e", f"{key}={value}"]
    return cmd + [cfg.image, *args]


def build_build_cmd(cfg: SdkConfig, context: Path) -> list[str]:
    return _base(cfg, "build") + [
        "--tag", cfg.image, "--file", str(context / "Containerfile"), str(context),
    ]


def build_builder_start_cmd(cfg: SdkConfig) -> list[str] | None:
    """apple/container only: give the builder VM the configured CPUs/memory (its defaults are tiny)."""
    if runtime_cli(cfg) != "container":
        return None
    return ["container", "builder", "start", "--cpus", str(cfg.cpus), "--memory", cfg.memory]


def build_cleanup_cmds(cfg: SdkConfig) -> list[list[str]]:
    """After a good build: drop the builder (its cache reached ~44 GB in the spike) and dangling images."""
    cli = runtime_cli(cfg)
    if cli == "container":
        return [
            ["container", "builder", "stop"],
            ["container", "builder", "delete", "--force"],
            ["container", "image", "prune"],
        ]
    return [[cli, "image", "prune", "--force"]]
