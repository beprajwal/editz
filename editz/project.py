"""Projects: projects/<name>/ with sources/ symlinks and a project.json manifest.

Insta360 file naming (assumed; see the plan's "Assumptions"):
  VID_<YYYYMMDD>_<HHMMSS>_<LL>_<NNN>.insv   LL = 00 (lens/stream 1), 10 (stream 2 on dual-file modes)
  LRV_<YYYYMMDD>_<HHMMSS>_01_<NNN>.lrv      low-res proxy of the same recording
  IMG_<YYYYMMDD>_<HHMMSS>_<LL>_<NNN>.insp   photo
Files sharing (date, time, NNN) are one recording. Extensions are matched case-insensitively.
"""
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from editz.runtime import Mount

VIDEO_EXT = ".insv"
PHOTO_EXT = ".insp"
LRV_EXT = ".lrv"
SOURCE_EXTS = (VIDEO_EXT, PHOTO_EXT, LRV_EXT)

_NAME_RE = re.compile(r"^(?P<prefix>VID|IMG|LRV)_(?P<date>\d{8})_(?P<time>\d{6})_(?P<lens>\d{2})_(?P<seq>\d{3})$", re.I)
_PROJECT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class ProjectError(Exception):
    pass


def check_mountable(path: Path) -> None:
    """Reject paths the container bind-mount syntax can't express (see runtime.Mount)."""
    try:
        Mount(path, "/check")
    except ValueError as e:
        raise ProjectError(f"{path}: {e}; rename it or move it to a path without ',' or '='") from e


def validate_name(name: str) -> None:
    if not _PROJECT_NAME_RE.match(name):
        raise ProjectError(f"invalid project name {name!r}: use letters, digits, '.', '_' or '-' (max 64)")


def collect_files(srcs: Sequence[Path]) -> list[Path]:
    """Expand folders (non-recursive), keep Insta360 files, resolve, de-duplicate, keep order stable."""
    out: list[Path] = []
    seen: set[Path] = set()
    for src in srcs:
        p = src.expanduser()
        if not p.exists():
            raise ProjectError(f"not found: {p}")
        if p.is_dir():
            found = sorted(f for f in p.iterdir() if f.is_file() and f.suffix.lower() in SOURCE_EXTS)
            if not found:
                raise ProjectError(f"no .insv/.insp/.lrv files in {p}")
        elif p.suffix.lower() in SOURCE_EXTS:
            found = [p]
        else:
            raise ProjectError(f"unsupported file (want .insv, .insp or .lrv): {p}")
        for f in found:
            r = f.resolve()
            check_mountable(r)
            if r not in seen:
                seen.add(r)
                out.append(r)
    return out


@dataclass
class SourceGroup:
    id: str
    kind: Literal["video", "photo"]
    files: list[Path]
    lrv: Path | None = None


def _key(path: Path) -> tuple[str, tuple[str, ...], str]:
    """(kind, recording key, lens) for a file. Unrecognised names are their own recording."""
    ext = path.suffix.lower()
    kind = "photo" if ext == PHOTO_EXT else "video"
    m = _NAME_RE.match(path.stem)
    if m and (m["prefix"].upper() == "LRV") == (ext == LRV_EXT):
        return kind, (m["date"], m["time"], m["seq"]), m["lens"]
    return kind, ("stem", path.stem), "00"


def _group_id(kind: str, rec: tuple[str, ...]) -> str:
    if rec[0] == "stem":
        return rec[1]
    prefix = "IMG" if kind == "photo" else "VID"
    return f"{prefix}_{rec[0]}_{rec[1]}_{rec[2]}"


def group_sources(files: Sequence[Path]) -> tuple[list[SourceGroup], list[str]]:
    """Group files into recordings: multi-stream .insv/.insp in lens order, plus the matching .lrv."""
    mains: dict[tuple, list[tuple[str, Path]]] = {}
    lrvs: dict[tuple, list[Path]] = {}
    warnings: list[str] = []
    for f in files:
        kind, rec, lens = _key(f)
        if f.suffix.lower() == LRV_EXT:
            lrvs.setdefault((kind, rec), []).append(f)
        else:
            mains.setdefault((kind, rec), []).append((lens, f))
    groups: list[SourceGroup] = []
    for (kind, rec), members in mains.items():
        members.sort(key=lambda lf: (lf[0], lf[1].name))
        lrv_list = sorted(lrvs.pop((kind, rec), []))
        if len(lrv_list) > 1:
            warnings.append(f"several LRVs for {_group_id(kind, rec)}; using {lrv_list[0].name}")
        groups.append(SourceGroup(
            id=_group_id(kind, rec), kind=kind, files=[f for _, f in members], lrv=lrv_list[0] if lrv_list else None,
        ))
    for lrv_list in lrvs.values():
        for f in lrv_list:
            warnings.append(f"skipping {f.name}: no matching .insv")
    groups.sort(key=lambda g: g.id)
    return groups, warnings
