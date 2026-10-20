"""Copy legacy looks/graphics into the asset library without changing their rendering.

Migration never edits its source folders. Every new object is validated through the
normal gate runner; a missing visual QA verdict remains an unpublished diagnostic.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import re
import tempfile
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

from editz.assetlib.canonical import canonical_json, content_sha256
from editz.assetlib.models import CostEstimate, Manifest, Provenance, parse_ref
from editz.assetlib.store import AVAILABLE, Library, LibraryError, StoredAsset, _directory, _json, _read, _regular, _root
from editz.graphics import GraphicsError, Library as GraphicsLibrary, TemplateSpec
from editz.library import Entry, finish_matches
from editz.looks import Finish, Look, colour_filter, slugify, validate_look_name
from editz.lut import CubeError, parse_cube, sha256_text, table_distance


@dataclass
class MigrationReport:
    assets: list[StoredAsset] = field(default_factory=list)
    aliases: dict[str, str] = field(default_factory=dict)
    broken: list[str] = field(default_factory=list)
    reused: int = 0


@dataclass(frozen=True)
class ResolvedLook:
    entry: Entry
    cube: Path
    seed_name: str

    def __iter__(self):
        return iter((self.entry, self.cube, self.seed_name))


def _text(raw: bytes) -> str:
    """Match Python's legacy read_text newline normalization, while storing the original bytes."""
    return raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")


def _entry_payload(payload: Mapping[str, bytes]) -> Entry:
    look = Look.model_validate_json(payload["look.json"])
    table = parse_cube(_text(payload["look.cube"]))
    if "legacy-entry.json" in payload:
        entry = Entry.model_validate_json(payload["legacy-entry.json"])
        if entry.look != look or entry.cube != f"{look.name}.cube":
            raise LibraryError("legacy look metadata disagrees with its look")
        if entry.cube_sha256 != sha256_text(_text(payload["look.cube"])) or entry.lut_size != table.shape[0]:
            raise LibraryError("legacy look cube hash or LUT size mismatch")
        return entry
    return Entry(look=look, cube="look.cube", cube_sha256=sha256_text(_text(payload["look.cube"])),
                 lut_size=table.shape[0], filter=colour_filter(look.colour))


def resolved_look(asset: StoredAsset) -> ResolvedLook:
    """The legacy look identity is the grain seed; the asset slug/ref must never replace it."""
    if asset.manifest.kind != "look" or asset.manifest.engine not in {"look", "graph"}:
        raise LibraryError("resolved_look requires a look asset")
    payload = asset.payload()  # verifies bytes and gate report again before exposing a render path
    if asset.manifest.engine == "graph":
        from editz.fx import validate_graph
        if set(payload) != {"graph.json", "look.cube"} or asset.manifest.params:
            raise LibraryError("graph looks require a frozen generated cube and no tunable params")
        validate_graph(json.loads(payload["graph.json"]), "look")
        table = parse_cube(_text(payload["look.cube"]))
        entry = Entry(look=Look(name=asset.manifest.name), cube="look.cube",
                      cube_sha256=sha256_text(_text(payload["look.cube"])),
                      lut_size=table.shape[0], filter="null")
    else:
        entry = _entry_payload(payload)
    return ResolvedLook(entry, asset.path / "payload" / "look.cube", entry.look.name)


def augment_graphics(library: GraphicsLibrary, assets: Mapping[str, StoredAsset]) -> GraphicsLibrary:
    """Add ref aliases to a copy of a legacy library, preserving v1 template semantics."""
    from editz.graphics import _load

    result = GraphicsLibrary(dict(library.templates), list(library.broken))
    for ref, asset in sorted(assets.items()):
        if asset.manifest.kind != "graphic":
            continue
        if asset.manifest.engine != "svg":
            raise LibraryError(f"{ref}: graphic asset requires the svg engine")
        alias = parse_ref(ref)
        if (alias.name != asset.manifest.name or alias.version != asset.manifest.version or
                alias.hash_prefix and not asset.manifest.content_sha256.startswith(alias.hash_prefix)):
            raise LibraryError(f"{ref}: graphic alias does not identify its asset")
        payload = asset.payload()
        spec = TemplateSpec.model_validate_json(payload["template.json"])
        # _load performs the existing SVG sanitization and computes the same legacy SHA.
        template = _load(spec.name, _text(payload["template.svg"]), _text(payload["template.json"]), "asset")
        if ref in result.templates and result.templates[ref].sha256 != template.sha256:
            raise LibraryError(f"{ref}: graphic alias collides with another template")
        result.templates[ref] = template
    return result


def load_graphics(user_dir: Path | None, assets: Mapping[str, StoredAsset]) -> GraphicsLibrary:
    from editz.graphics import load_library

    return augment_graphics(load_library(user_dir), assets)


def find_duplicate_look(library: Library, table: np.ndarray, finish: Finish,
                        threshold: float) -> tuple[StoredAsset, float] | None:
    """Propose the closest reusable LUT/finish, with deterministic ref tie-breaking.

    The caller decides whether to reuse it: migration preserves separate legacy grain
    seeds even when LUTs look similar, so it does not silently merge those entries.
    """
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not math.isfinite(threshold) or threshold < 0:
        raise LibraryError("LUT duplicate threshold must be finite and nonnegative")
    table = np.asarray(table)
    if table.ndim != 4 or table.shape[-1] != 3 or len(set(table.shape[:3])) != 1 or not np.isfinite(table).all():
        raise LibraryError("invalid LUT table for duplicate comparison")
    best = None
    for asset in library.list(kind="look"):
        if asset.manifest.engine not in {"look", "graph"}:
            continue
        entry = resolved_look(asset).entry
        if not finish_matches(entry.look.finish, finish):
            continue
        other = parse_cube(_text(asset.payload()["look.cube"]))
        if table.shape != other.shape:
            continue  # table_distance is a same-grid metric; do not invent a resampling tolerance
        distance = table_distance(table, other)
        if distance <= threshold and (best is None or (distance, asset.ref) < (best[1], best[0].ref)):
            best = (asset, distance)
    return best


@contextmanager
def _source_lock(root: Path):
    """Read an old look pair under its existing shared lock, without creating or recovering anything."""
    parent = _directory(root)
    fd = None
    try:
        try:
            fd = os.open(".lock", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise LibraryError("unsafe legacy library lock") from exc
        if fd is not None:
            _regular(os.fstat(fd), ".lock")
            fcntl.flock(fd, fcntl.LOCK_SH)
        yield
    finally:
        if fd is not None:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        os.close(parent)


def _metadata(text: str, limit: int) -> str:
    # Search metadata must satisfy the new text contract; payload retains the exact legacy content.
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())[:limit]


def _legacy_name(asset: StoredAsset) -> str | None:
    if asset.manifest.provenance.origin != "migrated":
        return None
    try:
        payload = asset.payload()
        if asset.manifest.kind == "look":
            return Look.model_validate_json(payload["look.json"]).name
        if asset.manifest.kind == "graphic":
            return TemplateSpec.model_validate_json(payload["template.json"]).name
    except (KeyError, ValueError, OSError):
        return None
    return None


def _name(library: Library, kind: str, original: str) -> str:
    entries = library.list(include_unavailable=True)
    # Once a collision has been resolved, keep that name even if the colliding asset disappears.
    prior = sorted(a.manifest.name for a in entries if a.manifest.kind == kind and _legacy_name(a) == original)
    if prior:
        return prior[0]
    occupied = {a.manifest.name for a in entries}
    reserved = library._reserved()
    if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,47}", original) and original not in occupied | reserved:
        return original
    base = slugify(original) or "legacy"
    for attempt in range(100):
        digest = hashlib.sha256(f"{kind}\0{original}\0{attempt}".encode()).hexdigest()[:12]
        prefix = f"migrated-{kind}-"
        name = prefix + base[:48 - len(prefix) - len(digest) - 1].rstrip("-") + "-" + digest
        if name not in occupied | reserved:
            return name
    raise LibraryError("could not allocate a collision-free migrated asset name")


def _manifest(library: Library, kind: str, original: str, payload: dict[str, bytes], *, description: str,
              created: datetime, tags=(), project: str | None = None) -> Manifest:
    name = _name(library, kind, original)
    manifest = Manifest(schema_version=1, kind=kind, name=name, version=1, tier=1,
                        engine="look" if kind == "look" else "svg", title=_metadata(original, 80),
                        description=_metadata(description, 600), tags=list(tags),
                        cost=CostEstimate(cost_class=1, est_ms_per_frame_1080=1.0),
                        content_sha256="0" * 64, created=created,
                        provenance=Provenance(origin="migrated", project=_metadata(project, 200) if project else None,
                                              request=f"Migrate legacy {kind} {original}"))
    return manifest.model_copy(update={"content_sha256": content_sha256(manifest, payload)})


def _look_source(root: Path, path: Path, library: Library):
    name = path.stem
    validate_look_name(name)
    with _source_lock(root):
        _json(path)  # refuses duplicate keys and non-finite JSON, in addition to model validation
        raw = _read(path)
        entry = Entry.model_validate_json(raw)
        if entry.look.name != name or entry.cube != f"{name}.cube":
            raise LibraryError("legacy look filenames and metadata disagree")
        cube = _read(root / entry.cube, 200 * 1024 * 1024)
        payload = {"look.json": canonical_json(entry.look.model_dump(mode="json")), "look.cube": cube,
                   "legacy-entry.json": raw}
        _entry_payload(payload)
        created = entry.look.created_at or datetime.fromtimestamp(path.stat().st_mtime, UTC)
    return _manifest(library, "look", name, payload, description=entry.look.note or f"Migrated legacy look {name}",
                     created=created, tags=entry.look.tags, project=entry.look.source.project), payload


def _graphic_source(root: Path, path: Path, library: Library):
    from editz.graphics import MAX_MANIFEST, _load

    name = path.stem
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", name):
        raise LibraryError("invalid legacy graphic name")
    _json(path, MAX_MANIFEST)
    raw = _read(path, MAX_MANIFEST)
    svg = _read(root / f"{name}.svg", 1024 * 1024)
    template = _load(name, _text(svg), _text(raw), "user")
    payload = {"template.json": raw, "template.svg": svg}
    return _manifest(library, "graphic", name, payload, description=template.spec.description,
                     created=datetime.fromtimestamp(path.stat().st_mtime, UTC)), payload


def _preview_bytes(report: dict, workdir: Path) -> dict[str, bytes]:
    """Copy only known preview filenames below the validator's private output directory."""
    result = {}
    previews = dict(report.get("previews", {})) if isinstance(report.get("previews", {}), dict) else {}
    measured = report.get("preview", {})
    if isinstance(measured, dict):
        previews.update({name: measured[key] for key, name in
                         (("video", "clip.mp4"), ("still", "still.png"), ("sheet", "sheet.png")) if key in measured})
    for name, source in previews.items():
        if name not in {"still.png", "clip.mp4", "sheet.png", "audio.wav", "waveform.png"}:
            continue
        if not isinstance(source, (str, Path)):
            continue
        path = Path(source)
        if not path.is_absolute():
            path = workdir / path
        if not path.is_relative_to(workdir) or ".." in path.parts:
            raise LibraryError("validator preview escapes its work directory")
        result[name] = _read(path, 200 * 1024 * 1024)
    return result


def migrate(library: Library, luts_dir: Path | None = None, graphics_dir: Path | None = None, *,
            validator=None, qa=None, workdir: Path | None = None) -> MigrationReport:
    """Migrate readable sources; return per-entry failures without weakening validation.

    `validator` is an injectable test seam. With no override, the production gate
    runner is imported lazily. `qa` is forwarded unchanged for the G10 verdict.
    """
    report = MigrationReport()
    for kind, given, loader in (("look", luts_dir, _look_source), ("graphic", graphics_dir, _graphic_source)):
        if given is None:
            continue
        try:
            root = _root(Path(given))
            if not root.exists():
                continue
            os.close(_directory(root))
            paths = sorted(root.glob("*.json"), key=lambda path: path.name)
            if len(paths) > 5000:
                raise LibraryError("legacy library entry count exceeds cap")
        except (ValueError, OSError) as exc:
            report.broken.append(f"{kind} source: {exc}")
            continue
        for path in paths:
            try:
                manifest, payload = loader(root, path, library)
                existing = next((a for a in library.list(include_unavailable=True)
                                 if a.manifest.content_sha256 == manifest.content_sha256), None)
                if existing is not None:
                    if existing.status == "unvalidated":
                        raise LibraryError("existing migrated asset is unvalidated; explicit revalidation required")
                    asset = existing
                    report.reused += 1
                else:
                    gate = validator
                    if gate is None:
                        from editz.fx.validation import validate_asset
                        gate = validate_asset
                    # Every entry gets an isolated validator output folder, kept only when explicitly requested.
                    with tempfile.TemporaryDirectory(prefix="editz-migration-") as temporary:
                        folder = (Path(workdir).absolute() / manifest.content_sha256) if workdir else Path(temporary)
                        folder = _root(folder)
                        validation = gate(manifest, payload, folder, qa=qa)
                        if isinstance(validation, dict) and validation.get("passed") is not True:
                            failures = [f"{name}: {value.get('reason') or value.get('status') or 'failed'}"
                                        for name, value in validation.get("gates", {}).items()
                                        if isinstance(value, dict) and value.get("passed") is not True]
                            raise LibraryError("validation incomplete: " + "; ".join(failures)[:2000])
                        asset = library.publish(manifest, payload, validation, _preview_bytes(validation, folder))
                report.assets.append(asset)
                report.aliases[f"{kind}:{path.stem}"] = asset.ref
            except (ValueError, OSError, UnicodeError, GraphicsError, CubeError, KeyError, ImportError) as exc:
                report.broken.append(f"{kind} {path.name}: {exc}")
    return report
