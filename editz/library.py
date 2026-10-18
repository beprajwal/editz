"""The look library: luts/<name>.cube + luts/<name>.json (+ luts/<name>.thumb.png).

Safety rules (same as Plan 2a's caches):
- Names are slugs (looks.validate_look_name) and every path is checked to be a plain file directly inside
  the library folder, never a symlink.
- Publishing writes both files to temp names first, then renames the .cube and finally the .json. The .json is
  the commit point and records the .cube's sha256, so a crash can leave at worst an orphan .cube or a .json
  whose sha doesn't match; both are reported as broken and never listed or used as looks.
- One publish at a time (flock on luts/.lock), so two bakes can't interleave their pairs.
"""
import fcntl
import json
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, ValidationError

from editz.looks import Finish, Look, colour_filter, validate_look_name
from editz.lut import LUT_SIZE, CubeError, bake_table, cube_text, parse_cube, sha256_text, table_distance
from editz.raster import BytesRunner, run_bytes


class LibraryError(Exception):
    pass


class Entry(BaseModel):
    """luts/<name>.json"""

    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    look: Look
    lut_size: int = LUT_SIZE
    cube: str  # file name inside the library
    cube_sha256: str
    filter: str  # the colour chain that was baked


@dataclass
class Listing:
    entries: list[Entry] = field(default_factory=list)
    broken: list[str] = field(default_factory=list)  # "<file>: why"


@dataclass
class BakeResult:
    entry: Entry
    reused: bool
    distance: float | None = None  # to the reused entry, in 0..255 units


def _plain_child(root: Path, name: str) -> Path:
    path = root / name
    if os.path.islink(path):
        raise LibraryError(f"{path} is a symlink; refusing to use it")
    if path.exists() and not path.is_file():
        raise LibraryError(f"{path} is not a regular file")
    return path


def entry_paths(root: Path, name: str) -> tuple[Path, Path, Path]:
    """(cube, json, thumbnail) for a look name, after validating the name and the paths."""
    try:
        validate_look_name(name)
    except ValueError as e:
        raise LibraryError(str(e)) from e
    root = root.resolve()
    return (_plain_child(root, f"{name}.cube"), _plain_child(root, f"{name}.json"),
            _plain_child(root, f"{name}.thumb.png"))


def _read_entry(root: Path, json_path: Path) -> tuple[Entry, np.ndarray]:
    """Load and verify one entry (json valid, cube present and matching its recorded sha256)."""
    try:
        entry = Entry.model_validate_json(json_path.read_text())
    except (OSError, ValidationError, ValueError) as e:
        raise LibraryError(f"{json_path.name}: unreadable entry ({str(e).splitlines()[0]})") from e
    name = json_path.name.removesuffix(".json")
    if entry.look.name != name or entry.cube != f"{name}.cube":
        raise LibraryError(f"{json_path.name}: names inside don't match the file name")
    cube_path, _, _ = entry_paths(root, name)
    try:
        text = cube_path.read_text()
    except OSError as e:
        raise LibraryError(f"{json_path.name}: its cube {entry.cube} is missing") from e
    if sha256_text(text) != entry.cube_sha256:
        raise LibraryError(f"{json_path.name}: {entry.cube} doesn't match the recorded sha256 (interrupted write?)")
    try:
        return entry, parse_cube(text)
    except CubeError as e:
        raise LibraryError(f"{entry.cube}: {e}") from e


def _iter(root: Path) -> Iterator[tuple[Entry | None, np.ndarray | None, str | None]]:
    if not root.is_dir():
        return
    names = sorted(p.name for p in root.iterdir() if not p.name.startswith("."))
    jsons = {n.removesuffix(".json") for n in names if n.endswith(".json")}
    for n in names:
        if n.endswith(".cube") and n.removesuffix(".cube") not in jsons:
            yield None, None, f"{n}: no matching .json (interrupted bake?)"
    for stem in sorted(jsons):
        try:
            entry, table = _read_entry(root, entry_paths(root, stem)[1])
        except LibraryError as e:
            yield None, None, str(e)
            continue
        yield entry, table, None


def list_entries(root: Path) -> Listing:
    listing = Listing()
    for entry, _, problem in _iter(root):
        if entry is not None:
            listing.entries.append(entry)
        else:
            listing.broken.append(problem)
    return listing


def load_entry(root: Path, name: str) -> Entry:
    _, json_path, _ = entry_paths(root, name)
    if not json_path.is_file():
        known = ", ".join(e.look.name for e in list_entries(root).entries) or "none"
        raise LibraryError(f"no look {name!r} in {root} (known: {known})")
    return _read_entry(root, json_path)[0]


def cube_path(root: Path, name: str) -> Path:
    """The verified .cube of a library look."""
    load_entry(root, name)
    return entry_paths(root, name)[0]


def finish_matches(a: Finish, b: Finish) -> bool:
    return abs(a.grain - b.grain) <= 1 and abs(a.vignette - b.vignette) <= 0.05


def find_duplicate(root: Path, table: np.ndarray, finish: Finish, threshold: float) -> tuple[Entry, float] | None:
    """The closest library entry whose LUT is within `threshold` and whose grain/vignette match."""
    best: tuple[Entry, float] | None = None
    for entry, other, _ in _iter(root):
        if entry is None or not finish_matches(entry.look.finish, finish):
            continue
        d = table_distance(table, other)
        if d <= threshold and (best is None or d < best[1]):
            best = (entry, d)
    return best


@contextmanager
def _locked(root: Path) -> Iterator[None]:
    root.mkdir(parents=True, exist_ok=True)
    with open(root / ".lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _stage(root: Path, final: Path, text: str) -> Path:
    fd, tmp = tempfile.mkstemp(dir=root, prefix=f".{final.name}.", suffix=".tmp")
    with os.fdopen(fd, "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
        os.fchmod(f.fileno(), 0o644)
    return Path(tmp)


def publish(root: Path, look: Look, table: np.ndarray, filters: str, replace: bool = False) -> Entry:
    """Write luts/<name>.cube + .json as one unit (see the module docstring)."""
    with _locked(root):
        cube, json_path, thumb = entry_paths(root, look.name)
        if (json_path.exists() or cube.exists()) and not replace:
            raise LibraryError(f"a look named {look.name!r} already exists in {root}; pick another name or "
                               "pass --replace")
        text = cube_text(table, look.name)
        entry = Entry(look=look, lut_size=table.shape[0], cube=cube.name, cube_sha256=sha256_text(text),
                      filter=filters)
        staged: list[Path] = []
        try:
            staged.append(_stage(root, cube, text))
            staged.append(_stage(root, json_path, json.dumps(entry.model_dump(mode="json"), indent=2,
                                                             sort_keys=True) + "\n"))
            os.replace(staged[0], cube)
            os.replace(staged[1], json_path)
        finally:
            for p in staged:
                p.unlink(missing_ok=True)
        thumb.unlink(missing_ok=True)  # stale after a replace; `editz looks thumb` re-renders it
        return entry


def bake_look(
    root: Path,
    look: Look,
    threshold: float,
    dedupe: bool = True,
    replace: bool = False,
    run: BytesRunner = run_bytes,
    now: datetime | None = None,
) -> BakeResult:
    """Bake the look's colour chain to a 33^3 table; reuse a near-duplicate entry, else publish a new one."""
    filters = colour_filter(look.colour)
    table = bake_table(filters, run=run)
    if dedupe:
        dup = find_duplicate(root, table, look.finish, threshold)
        if dup is not None and dup[0].look.name != look.name:
            return BakeResult(dup[0], reused=True, distance=dup[1])
    stamped = look.model_copy(update={"created_at": look.created_at or now or datetime.now(UTC)})
    return BakeResult(publish(root, stamped, table, filters, replace=replace), reused=False)
