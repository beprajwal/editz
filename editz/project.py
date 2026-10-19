"""Projects: projects/<name>/ with sources/ symlinks and a project.json manifest.

Insta360 file naming (assumed; see the plan's "Assumptions"):
  VID_<YYYYMMDD>_<HHMMSS>_<LL>_<NNN>.insv   LL = 00 (lens/stream 1), 10 (stream 2 on dual-file modes)
  LRV_<YYYYMMDD>_<HHMMSS>_01_<NNN>.lrv      low-res proxy of the same recording
  IMG_<YYYYMMDD>_<HHMMSS>_<LL>_<NNN>.insp   photo
Files sharing (date, time, NNN) are one recording. Extensions are matched case-insensitively.
"""
import os
import re
import shutil
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict

from editz.fsutil import read_json, write_json
from editz.runtime import Mount

VIDEO_EXT = ".insv"
PHOTO_EXT = ".insp"
LRV_EXT = ".lrv"
SOURCE_EXTS = (VIDEO_EXT, PHOTO_EXT, LRV_EXT)


def _ext(path: Path) -> str:
    """Lower-case extension of the last dot; Path.suffix of '...insv' changed between Python versions."""
    return "." + path.name.rpartition(".")[2].lower() if "." in path.name else ""

# Assumption 1 (see the plan): VID_/IMG_/LRV_ names. Insta360 also writes a "PRO_" prefix for Pro-mode
# recordings (PRO_VID_..., PRO_LRV_...); unconfirmed on X5, accepted here so those still group with their LRV.
_NAME_RE = re.compile(r"^(?:PRO_)?(?P<prefix>VID|IMG|LRV)_(?P<date>\d{8})_(?P<time>\d{6})_(?P<lens>\d{2})_(?P<seq>\d{3})$", re.I)
_SOURCE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_PROJECT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class ProjectError(Exception):
    pass


def check_mountable(path: Path) -> None:
    """Reject paths the container bind-mount syntax can't express (see runtime.Mount)."""
    try:
        Mount(path, "/check")
    except ValueError as e:
        raise ProjectError(f"{path}: {e}; rename it or move it to a path without ',' or '='") from e


def validate_source_id(source_id: str) -> str:
    """Source ids become folder names under the project (telemetry/<id>), so they must be plain and safe."""
    if not _SOURCE_ID_RE.match(source_id):
        raise ProjectError(f"invalid source id {source_id!r}: letters, digits, '_' or '-', starting with a letter/digit")
    return source_id


def source_dir(root: Path, kind: str, source_id: str) -> Path:
    """root/<kind>/<id>, checked to resolve to a direct child of root/<kind> (no '..', no symlink escape).

    Every place that turns an id (or cache key) into a path, and every rmtree of such a path, goes through here.
    """
    validate_source_id(source_id)
    base = (root / kind).resolve()
    path = base / source_id  # the leaf is never resolved: a symlink there could alias another source's folder
    if os.path.islink(path):
        raise ProjectError(f"{path} is a symlink; refusing to use it (it could point at another source's data)")
    if path.exists() and (not path.is_dir() or path.resolve() != path):
        raise ProjectError(f"{path} is not a plain folder inside {base}; refusing to use source id {source_id!r}")
    return path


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
    key: str  # original recording identity (not sanitised): what `add` and LRV attachment match on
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


def _safe_stem(stem: str) -> str:
    """File stem -> safe id: other characters become '_', and the id never starts with a non-alphanumeric."""
    s = re.sub(r"[^A-Za-z0-9_-]", "_", stem)[:120]
    return s if s and s[0].isalnum() else f"src_{s}"[:128]


def _rec_key(kind: str, rec: tuple[str, ...]) -> str:
    """Identity of a recording as the camera/filename gave it: date_time_seq, or the exact original stem."""
    return f"{kind}:stem:{rec[1]}" if rec[0] == "stem" else f"{kind}:{rec[0]}_{rec[1]}_{rec[2]}"


def source_key(source: "Source") -> str:
    """The recording key of a source. Manifests written before keys existed derive it from the original
    file names (never from the sanitised id, which loses characters)."""
    if source.key:
        return source.key
    keys = {_rec_key(kind, rec) for kind, rec, _ in (_key(Path(n)) for n in source.files)}
    if len(keys) != 1:
        raise ProjectError(f"source {source.id}: its files disagree about which recording they belong to: {sorted(keys)}")
    return keys.pop()


def _unique_id(base: str, taken: set[str]) -> str:
    """base, or base_2, base_3... when distinct recordings sanitise to the same id."""
    if base not in taken:
        return base
    n = 2
    while f"{base}_{n}" in taken:
        n += 1
    return f"{base}_{n}"[:128]


def _group_id(kind: str, rec: tuple[str, ...]) -> str:
    if rec[0] == "stem":
        # clip.insv and clip.insp must both survive: photos of an unrecognised name get a suffix
        return _safe_stem(rec[1]) + ("_photo" if kind == "photo" else "")
    prefix = "IMG" if kind == "photo" else "VID"
    return f"{prefix}_{rec[0]}_{rec[1]}_{rec[2]}"


def _group(files: Sequence[Path]) -> tuple[list[SourceGroup], list[tuple[str, Path]], list[str]]:
    """Group files into recordings. Returns (groups, orphan LRVs as (recording id, path), warnings)."""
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
        gid = _group_id(kind, rec)
        for (lens_a, a), (lens_b, b) in zip(members, members[1:]):
            if lens_a == lens_b:
                raise ProjectError(
                    f"{gid}: two files for lens {lens_a}: {a} and {b} (the same name from two folders?); "
                    "add them separately or remove one"
                )
        if members[0][0] != "00":
            warnings.append(f"{gid}: no lens 00 stream (have {', '.join(f.name for _, f in members)})")
        lrv_list = sorted(lrvs.pop((kind, rec), []))
        if len(lrv_list) > 1:
            warnings.append(f"several LRVs for {_group_id(kind, rec)}; using {lrv_list[0].name}")
        groups.append(SourceGroup(
            id=_group_id(kind, rec), key=_rec_key(kind, rec), kind=kind, files=[f for _, f in members], lrv=lrv_list[0] if lrv_list else None,
        ))
    orphans = [(_rec_key(kind, rec), f) for (kind, rec), fl in lrvs.items() for f in fl]
    groups.sort(key=lambda g: (g.id, g.key))
    taken: set[str] = set()
    for g in groups:  # distinct recordings that sanitise alike (a.b / a b) both survive, as a_b and a_b_2
        g.id = _unique_id(g.id, taken)
        taken.add(g.id)
    return groups, orphans, warnings


def group_sources(files: Sequence[Path]) -> tuple[list[SourceGroup], list[str]]:
    """Group files into recordings: multi-stream .insv/.insp in lens order, plus the matching .lrv."""
    groups, orphans, warnings = _group(files)
    warnings += [f"skipping {f.name}: no matching .insv" for _, f in orphans]
    return groups, warnings


class Source(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: Annotated[str, AfterValidator(validate_source_id)]
    kind: Literal["video", "photo"]
    files: list[str]  # names inside sources/, stitch inputs in order (lens 00 first)
    lrv: str | None = None  # name inside sources/
    key: str | None = None  # original recording identity; None in manifests from before keys existed
    added_at: datetime
    sizes: dict[str, int] = {}  # file name -> bytes when linked; lets `relink` refuse a different file


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    name: str
    created_at: datetime
    sources: list[Source] = []


@dataclass
class Project:
    root: Path
    manifest: Manifest

    @property
    def name(self) -> str:
        return self.manifest.name

    @property
    def manifest_path(self) -> Path:
        return self.root / "project.json"

    @property
    def sources_dir(self) -> Path:
        return self.root / "sources"

    @property
    def probe_path(self) -> Path:
        return self.root / "probe.json"

    @property
    def telemetry_dir(self) -> Path:
        return self.root / "telemetry"

    @property
    def stitched_dir(self) -> Path:
        return self.root / "stitched"

    def source(self, source_id: str) -> Source:
        for s in self.manifest.sources:
            if s.id == source_id:
                return s
        known = ", ".join(s.id for s in self.manifest.sources) or "none"
        raise ProjectError(f"no source {source_id!r} in project {self.name} (known: {known})")

    def host_path(self, name: str) -> Path:
        """Resolve a sources/ symlink to the real file; fail clearly if its target is gone."""
        link = self.sources_dir / name
        target = link.resolve()
        if not target.exists():
            raise ProjectError(f"source file missing: {link} -> {target} (is the drive mounted?)")
        return target

    def save(self) -> None:
        write_json(self.manifest_path, self.manifest.model_dump(mode="json"))


@dataclass
class AddReport:
    added: list[str] = field(default_factory=list)
    lrv_attached: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    extended: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def project_dir(root: Path, name: str) -> Path:
    validate_name(name)
    return root / name


def load_project(root: Path, name_or_path: str) -> Project:
    """Load by name under `root`, or by a path to a project folder."""
    candidate = Path(name_or_path).expanduser()
    if "/" in name_or_path:
        pdir = candidate.resolve()
    else:
        pdir = project_dir(root, name_or_path)
    manifest_path = pdir / "project.json"
    if not manifest_path.is_file():
        hint = "" if "/" in name_or_path else f" (create it with `editz new {name_or_path} <src>...`)"
        raise ProjectError(f"no project at {pdir}{hint}")
    return Project(pdir, Manifest.model_validate(read_json(manifest_path)))


def _link(project: Project, target: Path, sizes: dict[str, int] | None = None) -> str:
    """Create sources/<name> -> target. Re-linking the same target is a no-op. Records the size in `sizes`."""
    link = project.sources_dir / target.name
    if link.is_symlink() or link.exists():
        if link.resolve() != target:
            raise ProjectError(f"{link} already links to {link.resolve()}, not {target}")
    else:
        link.symlink_to(target)
    if sizes is not None:
        sizes.setdefault(target.name, target.stat().st_size)
    return target.name


def _apply(project: Project, groups: Sequence[SourceGroup], now: datetime, report: AddReport) -> None:
    by_key = {source_key(s): s for s in project.manifest.sources}
    taken = {s.id for s in project.manifest.sources}
    for g in groups:
        existing = by_key.get(g.key)
        if existing is None:
            sizes: dict[str, int] = {}
            new_id = _unique_id(g.id, taken)
            taken.add(new_id)
            src = Source(
                id=new_id, key=g.key, kind=g.kind, files=[_link(project, f, sizes) for f in g.files],
                lrv=_link(project, g.lrv, sizes) if g.lrv else None, added_at=now, sizes=sizes,
            )
            project.manifest.sources.append(src)
            by_key[g.key] = src
            report.added.append(new_id)
            continue
        try:
            current = [project.host_path(n) for n in existing.files]
        except ProjectError as e:
            report.warnings.append(f"{g.id}: {e}; skipped (re-point links with `editz relink`)")
            continue
        if current != g.files:
            if set(current) < set(g.files):  # strict subset: the recording gained streams
                existing.files = [_link(project, f, existing.sizes) for f in g.files]
                report.extended.append(existing.id)
                if g.lrv and existing.lrv is None:
                    existing.lrv = _link(project, g.lrv, existing.sizes)
                    report.lrv_attached.append(existing.id)
                continue
            report.warnings.append(f"{g.id} is already in the project with different files; skipped")
            continue
        if g.lrv and existing.lrv is None:
            existing.lrv = _link(project, g.lrv, existing.sizes)
            report.lrv_attached.append(existing.id)
        else:
            report.unchanged.append(existing.id)


def create_project(
    root: Path, name: str, srcs: Sequence[Path], now: Callable[[], datetime] = lambda: datetime.now(UTC)
) -> tuple[Project, AddReport]:
    pdir = project_dir(root, name)
    if pdir.exists():
        raise ProjectError(f"project already exists: {pdir} (use `editz add {name} <src>...`)")
    check_mountable(pdir.absolute())
    groups, warnings = group_sources(collect_files(srcs))
    if not groups:
        raise ProjectError("no usable sources (an .lrv alone can't be a source)")
    t = now()
    (pdir / "sources").mkdir(parents=True)
    try:
        project = Project(pdir.resolve(), Manifest(name=name, created_at=t))
        report = AddReport(warnings=warnings)
        _apply(project, groups, t, report)
        project.save()
    except BaseException:
        shutil.rmtree(pdir, ignore_errors=True)
        raise
    return project, report


def add_sources(
    project: Project, srcs: Sequence[Path], now: Callable[[], datetime] = lambda: datetime.now(UTC)
) -> AddReport:
    groups, orphans, warnings = _group(collect_files(srcs))
    report = AddReport(warnings=warnings)
    project.sources_dir.mkdir(exist_ok=True)
    by_key = {source_key(s): s for s in project.manifest.sources}
    for rec_key, lrv in orphans:  # an LRV alone can complete a recording that is already in the project
        existing = by_key.get(rec_key)  # matched on the original recording key, never the sanitised id
        if existing is None:
            report.warnings.append(f"skipping {lrv.name}: no matching .insv")
        elif existing.lrv is None:
            existing.lrv = _link(project, lrv, existing.sizes)
            report.lrv_attached.append(existing.id)
        else:
            report.unchanged.append(existing.id)
    _apply(project, groups, now(), report)
    project.save()
    return report


def relink(
    project: Project, dirs: Sequence[Path], warnings: list[str] | None = None
) -> tuple[list[str], list[str]]:
    """Re-point sources/ symlinks whose target is gone at same-named files in `dirs` (non-recursive).

    The first folder holding a name wins (a duplicate elsewhere is reported in `warnings`). A candidate whose size
    differs from the size recorded when the file was added is not used. Returns (relinked, still missing).
    """
    warnings = warnings if warnings is not None else []
    found: dict[str, Path] = {}
    for d in dirs:
        d = d.expanduser()
        if not d.is_dir():
            raise ProjectError(f"not a folder: {d}")
        for f in sorted(d.iterdir()):
            if f.is_file() and f.suffix.lower() in SOURCE_EXTS:
                if f.name in found:
                    warnings.append(f"{f.name} also found in {d}; using {found[f.name].parent}")
                else:
                    found[f.name] = f.resolve()
    relinked: list[str] = []
    missing: list[str] = []
    recorded = {n: s.sizes.get(n) for s in project.manifest.sources for n in s.files + ([s.lrv] if s.lrv else [])}
    for name, want in recorded.items():
        link = project.sources_dir / name
        if link.exists():  # target present
            continue
        target = found.get(name)
        if target is not None and want is not None and target.stat().st_size != want:
            warnings.append(f"{name}: {target} has {target.stat().st_size} bytes, expected {want}; not relinked")
            target = None
        if target is None:
            missing.append(name)
            continue
        check_mountable(target)
        link.unlink(missing_ok=True)
        link.symlink_to(target)
        relinked.append(name)
    return relinked, missing
