"""Crash-consistent outputs: write <base>/gen-<n>/ completely, then repoint <base>/current.json.

The atomic write of current.json (fsutil.write_json: temp file + rename) is the ONLY commit point.
Readers always resolve the live generation through it, so a failure or crash at any moment leaves
either the old generation or the new one live, never a mix. Publication and cleanup are separate:
- commit() writes the manifest; only then does collect() remove *other* generations, best-effort.
- discard() (the writer's error path) re-reads the manifest and never deletes the live generation, so an
  interrupt that lands after the manifest switched (e.g. Ctrl-C during cleanup) can't remove what is live.
Leftover generations (a crash mid-build or mid-cleanup) are harmless and swept by the next commit.

Concurrency: new() takes an exclusive flock on <gen>/.building and holds it until commit()/discard(), so a
writer that is still building is "locked in progress" and collect() (run by any other writer's commit) never
deletes it. The OS drops the lock if the writer crashes, so its folder is then collectable. Numbering,
the manifest switch and collect() are serialised by a short flock on <base>/.lock. collect() also keeps the
previous generation, the one recorded as "previous" in current.json (readers that just resolved it may still be using it) and sweeps stray manifest temp files.
"""
import fcntl
import os
import re
import shutil
import time
from pathlib import Path

from editz.fsutil import read_json, write_json

MANIFEST = "current.json"
_GEN_RE = re.compile(r"^gen-(\d+)$")
BUILDING = ".building"
_STALE_TMP_S = 60.0
_held: dict[Path, int] = {}  # gen folder -> fd holding its .building flock


class _BaseLock:
    def __init__(self, base: Path):
        base.mkdir(parents=True, exist_ok=True)
        self.fd = os.open(base / ".lock", os.O_RDWR | os.O_CREAT, 0o644)

    def __enter__(self):
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        os.close(self.fd)  # closing releases the flock


def _fsync_path(path: Path, directory: bool = False) -> None:
    fd = os.open(path, os.O_RDONLY | (os.O_DIRECTORY if directory else 0))
    try:
        if hasattr(fcntl, "F_FULLFSYNC"):  # macOS: fsync alone doesn't flush the drive cache
            try:
                fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
                return
            except OSError:
                pass
        os.fsync(fd)
    finally:
        os.close(fd)


def _fsync_tree(gen: Path) -> None:
    for root, dirs, files in os.walk(gen):
        for name in files:
            if name != BUILDING:
                _fsync_path(Path(root) / name)
        _fsync_path(Path(root), directory=True)


def _release(gen: Path) -> None:
    fd = _held.pop(gen, None)
    if fd is not None:
        os.close(fd)
        (gen / BUILDING).unlink(missing_ok=True)


def _in_progress(gen: Path) -> bool:
    """True if some writer holds the gen's .building lock."""
    marker = gen / BUILDING
    if not marker.exists():
        return False
    try:
        fd = os.open(marker, os.O_RDWR)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True
    finally:
        os.close(fd)
    return False


def current(base: Path) -> Path | None:
    """The live generation folder, or None if nothing was ever committed (or the manifest is damaged)."""
    manifest = base / MANIFEST
    if not manifest.is_file():
        return None
    try:
        name = read_json(manifest).get("generation", "")
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(name, str) or not _GEN_RE.match(name) or not (base / name).is_dir():
        return None
    return base / name


def new(base: Path) -> Path:
    """A fresh gen-<n> folder (n above every existing one), marked as being built until commit/discard."""
    with _BaseLock(base):
        numbers = [int(m.group(1)) for p in base.iterdir() if (m := _GEN_RE.match(p.name))]
        gen = base / f"gen-{max(numbers, default=0) + 1}"
        gen.mkdir()
        fd = os.open(gen / BUILDING, os.O_RDWR | os.O_CREAT, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX)
        _held[gen] = fd
    return gen


def commit(base: Path, gen: Path) -> None:
    """Flush gen to disk, make it live (the commit point), then best-effort remove stale generations."""
    _fsync_tree(gen)
    with _BaseLock(base):
        before = current(base)
        data = {"generation": gen.name}
        if before is not None and before != gen:
            data["previous"] = before.name  # kept by collect(): readers that just resolved it may still use it
        write_json(base / MANIFEST, data)
        _fsync_path(base, directory=True)
        _release(gen)
        _collect_locked(base)


def collect(base: Path) -> None:
    """Remove stale generations. Never touches the live one, the previous one or a build in progress."""
    if not base.is_dir():
        return
    with _BaseLock(base):
        _collect_locked(base)


def _collect_locked(base: Path) -> None:
    now = time.time()
    for p in base.glob(f".{MANIFEST}.*.tmp"):
        try:
            if now - p.stat().st_mtime > _STALE_TMP_S:
                p.unlink()
        except OSError:
            pass
    live = current(base)
    if live is None:
        return
    keep = {live.name}
    try:
        previous = read_json(base / MANIFEST).get("previous")
    except (OSError, ValueError, AttributeError):
        previous = None
    if isinstance(previous, str) and _GEN_RE.match(previous):
        keep.add(previous)
    for p in base.iterdir():
        if _GEN_RE.match(p.name) and p.name not in keep and not _in_progress(p):
            shutil.rmtree(p, ignore_errors=True)


def discard(gen: Path) -> None:
    """Throw away an unpublished generation; a no-op if the manifest already points at it."""
    _release(gen)
    if current(gen.parent) == gen:
        return
    shutil.rmtree(gen, ignore_errors=True)
