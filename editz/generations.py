"""Crash-consistent outputs: write <base>/gen-<n>/ completely, then repoint <base>/current.json.

The atomic write of current.json (fsutil.write_json: temp file + rename) is the ONLY commit point.
Readers always resolve the live generation through it, so a failure or crash at any moment leaves
either the old generation or the new one live, never a mix. Publication and cleanup are separate:
- commit() writes the manifest; only then does collect() remove *other* generations, best-effort.
- discard() (the writer's error path) re-reads the manifest and never deletes the live generation, so an
  interrupt that lands after the manifest switched (e.g. Ctrl-C during cleanup) can't remove what is live.
Leftover generations (a crash mid-build or mid-cleanup) are harmless and swept by the next commit.
"""
import re
import shutil
from pathlib import Path

from editz.fsutil import read_json, write_json

MANIFEST = "current.json"
_GEN_RE = re.compile(r"^gen-(\d+)$")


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
    """A fresh, empty gen-<n> folder (n above every existing one)."""
    base.mkdir(parents=True, exist_ok=True)
    numbers = [int(m.group(1)) for p in base.iterdir() if (m := _GEN_RE.match(p.name))]
    gen = base / f"gen-{max(numbers, default=0) + 1}"
    gen.mkdir()
    return gen


def commit(base: Path, gen: Path) -> None:
    """Make gen live (the commit point), then best-effort remove the other generations."""
    write_json(base / MANIFEST, {"generation": gen.name})
    collect(base)


def collect(base: Path) -> None:
    """Remove every generation except the live one. Never touches the live one; failures are ignored."""
    live = current(base)
    if live is None:
        return
    for p in base.iterdir():
        if _GEN_RE.match(p.name) and p != live:
            shutil.rmtree(p, ignore_errors=True)


def discard(gen: Path) -> None:
    """Throw away an unpublished generation; a no-op if the manifest already points at it."""
    if current(gen.parent) == gen:
        return
    shutil.rmtree(gen, ignore_errors=True)
