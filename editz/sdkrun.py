"""Glue for running the in-image shims against a project: mounts, guest paths, JSON output."""
import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from editz.proc import CaptureRunner  # noqa: F401 - re-exported for compatibility
from editz.project import Project, ProjectError, Source
from editz.runtime import Mount

PROJECT_GUEST = "/project"
SOURCES_GUEST = "/src"
MODELS_DIR = "/opt/MediaSDK-3.1.5-linux/bin/models/"
SHIM_TIMEOUT = 1800  # seconds; probe/telemetry runs (stitching streams without a timeout)


@dataclass(frozen=True)
class GuestLayout:
    mounts: tuple[Mount, ...]
    host_to_guest: dict[Path, str]

    def guest(self, host: Path) -> str:
        try:
            return self.host_to_guest[host]
        except KeyError:
            raise ProjectError(f"{host} is not mounted in the container (not part of this run's sources)") from None

    def project_guest(self, project: Project, host: Path) -> str:
        """Guest path of a file inside the project folder."""
        return str(PurePosixPath(PROJECT_GUEST) / host.relative_to(project.root))


def layout_for(project: Project, sources: Sequence[Source], include_lrv: bool = False) -> GuestLayout:
    """Mount each distinct source folder read-only at /src/<n> and the project read-write at /project.

    sources/ holds symlinks to host paths that don't exist in the guest, so shims get the real files.
    """
    host_files: list[Path] = []
    for s in sources:
        names = list(s.files) + ([s.lrv] if include_lrv and s.lrv else [])
        host_files += [project.host_path(n) for n in names]
    dirs = sorted({f.parent for f in host_files})
    guest_dir = {d: f"{SOURCES_GUEST}/{i}" for i, d in enumerate(dirs)}
    try:
        mounts = [Mount(d, guest_dir[d], readonly=True) for d in dirs] + [Mount(project.root, PROJECT_GUEST)]
    except ValueError as e:
        raise ProjectError(f"{e}; rename or move the folder") from e
    mapping = {f: f"{guest_dir[f.parent]}/{f.name}" for f in host_files}
    return GuestLayout(tuple(mounts), mapping)


def parse_line(line: str) -> dict | None:
    """One stdout line as a JSON object, or None for anything else (runtime chatter)."""
    line = line.strip()
    if not line.startswith("{"):
        return None
    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


def json_lines(text: str) -> list[dict]:
    """Parse every stdout line that is a JSON object; skip anything else."""
    return [o for o in map(parse_line, text.splitlines()) if o is not None]


def last_result(text: str) -> dict | None:
    """The last JSON object carrying an `ok` key: a shim's final result line."""
    results = [o for o in json_lines(text) if "ok" in o]
    return results[-1] if results else None


def explain_exit(code: int) -> str:
    if code == 137:
        return "exit 137: the container was killed, most likely out of memory; raise [sdk] memory in config.toml"
    if code == 124:
        return "exit 124: timed out; the container run was stopped"
    if code == 127:
        return "exit 127: runtime binary or shim missing; run `editz doctor`, or rebuild the image with `editz build-image`"
    if code == 130:
        return "interrupted"
    return f"exit {code}"
