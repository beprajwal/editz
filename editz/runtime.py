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
