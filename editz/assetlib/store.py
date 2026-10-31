"""Immutable, verified assets with an append-only review history.

Objects and reviews are authoritative; refs and SQLite are repairable caches. All
managed file operations reject symlinks, special files and oversized input.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import stat
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from editz.assetlib.canonical import canonical_json, content_sha256, validate_payload, verify_content
from editz.assetlib.models import CostEstimate, Manifest, parse_ref

MAX_FILE = 200 * 1024 * 1024
MAX_JSON = 4 * 1024 * 1024
MAX_LOG = 16 * 1024 * 1024
MAX_FILES = 5000
AVAILABLE = frozenset({"unreviewed", "kept", "favourite"})
RESERVED = frozenset({"cut", "dissolve", "slide", "zoom", "blur", "whip", "push-in", "vignette-pulse",
                      "flash", "glow", "grain", "motion-designer", "sound-designer"})  # + the packaged seed roles
_OBJECT = re.compile(r"^([1-9][0-9]{0,3})-([0-9a-f]{12})$")


class LibraryError(ValueError):
    pass


def _root(path: Path) -> Path:
    path = Path(path).expanduser().absolute()
    if path.is_symlink():
        raise LibraryError("library root must not be a symlink")
    return path.parent.resolve() / path.name


def _directory(path: Path, create: bool = False) -> int:
    """Open every component without following symlinks; caller closes the fd."""
    path = Path(path).absolute()
    fd = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:]:
            if create:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=fd)
                    os.fsync(fd)
                except FileExistsError:
                    pass
            try:
                new = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except OSError as exc:
                raise LibraryError(f"unsafe or missing directory component: {part}") from exc
            os.close(fd)
            fd = new
        return fd
    except BaseException:
        os.close(fd)
        raise


def _mkdir(path: Path) -> None:
    os.close(_directory(path, create=True))


def _regular(st, label: str) -> None:
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise LibraryError(f"{label}: expected a regular file, never a symlink or hard link")


def _read(path: Path, limit: int = MAX_JSON) -> bytes:
    parent = _directory(path.parent)
    try:
        try:
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        except OSError as exc:
            raise LibraryError(f"unsafe or missing file: {path.name}") from exc
        try:
            _regular(os.fstat(fd), path.name)
            if os.fstat(fd).st_size > limit:
                raise LibraryError(f"{path.name}: size cap exceeded")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                data = stream.read(limit + 1)
            if len(data) > limit:
                raise LibraryError(f"{path.name}: size cap exceeded")
            return data
        finally:
            os.close(fd)
    finally:
        os.close(parent)


def _json(path: Path, limit: int = MAX_JSON):
    def pairs(items):
        out = {}
        for key, value in items:
            if key in out:
                raise ValueError("duplicate JSON key")
            out[key] = value
        return out
    try:
        return json.loads(_read(path, limit), object_pairs_hook=pairs,
                          parse_constant=lambda x: (_ for _ in ()).throw(ValueError("non-finite JSON")))
    except (UnicodeError, ValueError) as exc:
        raise LibraryError(f"invalid JSON in {path.name}: {exc}") from exc


def _write(path: Path, data: bytes) -> None:
    fd = _directory(path.parent, create=True)
    temp = ".tmp-" + uuid.uuid4().hex
    try:
        try:
            _regular(os.stat(path.name, dir_fd=fd, follow_symlinks=False), path.name)
        except FileNotFoundError:
            pass
        out = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        try:
            with os.fdopen(out, "wb", closefd=False) as stream:
                stream.write(data)
                stream.flush()
                os.fsync(out)
        finally:
            os.close(out)
        os.replace(temp, path.name, src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)
    finally:
        try:
            os.unlink(temp, dir_fd=fd)
        except FileNotFoundError:
            pass
        os.close(fd)


def _rename(source: Path, target: Path) -> None:
    """Move a directory under opened parents, without following replaced path components."""
    source_fd = _directory(source.parent)
    target_fd = _directory(target.parent, create=True)
    try:
        if not stat.S_ISDIR(os.stat(source.name, dir_fd=source_fd, follow_symlinks=False).st_mode):
            raise LibraryError("rename source is not a safe directory")
        try:
            os.stat(target.name, dir_fd=target_fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise LibraryError("rename target already exists")
        os.rename(source.name, target.name, src_dir_fd=source_fd, dst_dir_fd=target_fd)
        os.fsync(target_fd)
        os.fsync(source_fd)
    finally:
        os.close(source_fd)
        os.close(target_fd)


def _write_json(path: Path, data) -> None:
    _write(path, canonical_json(data))


def _walk(path: Path, max_file: int | None = MAX_FILE, depth: int = 0):
    """Yield regular files, refusing any unsafe descendant (including unused files)."""
    if depth > 32:
        raise LibraryError("managed directory depth cap exceeded")
    if not path.exists() and not path.is_symlink():
        return
    fd = _directory(path)
    try:
        names = sorted(os.listdir(fd))
    finally:
        os.close(fd)
    for name in names:
        child = path / name
        st = child.lstat()
        if stat.S_ISDIR(st.st_mode):
            yield from _walk(child, max_file, depth + 1)
        else:
            _regular(st, name)
            if max_file is not None and st.st_size > max_file:
                raise LibraryError(f"{name}: size cap exceeded")
            yield child


def _payload(path: Path) -> dict[str, bytes]:
    files = {}
    total = 0
    for item in _walk(path):
        data = _read(item, MAX_FILE)
        total += len(data)
        if len(files) >= MAX_FILES or total > MAX_FILE:
            raise LibraryError("payload file count or size cap exceeded")
        files[item.relative_to(path).as_posix()] = data
    validate_payload(files)
    return files


def _validation(report: dict, digest: str) -> None:
    if not isinstance(report, dict) or report.get("passed") is not True or report.get("content_sha256") != digest:
        raise LibraryError("validation must pass and match the content hash")
    gates = report.get("gates")
    if not isinstance(gates, dict):
        raise LibraryError("validation gates are missing")
    for n in range(11):
        gate = gates.get(f"G{n}")
        if not isinstance(gate, dict) or gate.get("passed") is not True:
            raise LibraryError(f"validation gate G{n} must explicitly pass")
    g10 = gates["G10"]
    flags = report.get("flags", [])
    if not isinstance(flags, list) or any(not isinstance(x, str) for x in flags):
        raise LibraryError("validation flags must be strings")
    if "skipped" in g10 and (g10["skipped"] != "budget" or "qa-skipped" not in flags):
        raise LibraryError("G10 may skip only for budget, with qa-skipped")
    if "qa-skipped" in flags and g10.get("skipped") != "budget":
        raise LibraryError("qa-skipped requires G10 skipped for budget")


def _measured_cost(cost: CostEstimate, report: dict) -> CostEstimate:
    """Derive a conservative measurement from the verified G9 sample results."""
    samples = report["gates"]["G9"].get("samples", [])
    if not isinstance(samples, list) or len(samples) > 9:
        raise LibraryError("invalid G9 cost samples")
    measurements = []
    if cost.measured_ms_per_frame_1080 is not None:
        measurements.append(cost.measured_ms_per_frame_1080)
    for sample in samples:
        if not isinstance(sample, dict) or sample.get("passed") is not True:
            raise LibraryError("G9 cost sample must pass")
        try:
            measured = CostEstimate.model_validate({
                **cost.model_dump(),
                "measured_ms_per_frame_1080": sample.get("measured_ms_per_frame_1080"),
            }).measured_ms_per_frame_1080
        except ValueError as exc:
            raise LibraryError("invalid G9 measured cost") from exc
        if measured is not None:
            measurements.append(measured)
    return cost.model_copy(update={"measured_ms_per_frame_1080": max(measurements)}) if measurements else cost


@dataclass(frozen=True)
class StoredAsset:
    manifest: Manifest
    path: Path
    ref: str
    status: str
    validation: dict
    flags: tuple[str, ...] = ()
    blocked_by: tuple[str, ...] = ()

    def payload(self) -> dict[str, bytes]:
        manifest = Manifest.model_validate_json(_read(self.path / "manifest.json"))
        if manifest.content_sha256 != self.manifest.content_sha256:
            raise LibraryError("asset manifest identity changed")
        _validation(_json(self.path / "validation.json"), manifest.content_sha256)
        data = _payload(self.path / "payload")
        verify_content(manifest, data)
        return data


class Library:
    def __init__(self, root: Path, overlay: Path | None = None, builtin_root: Path | None = None,
                 max_bytes: int = 5 * 1024 ** 3):
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
            raise LibraryError("max_bytes must be positive")
        self.root = _root(root)
        self.overlay = _root(overlay) if overlay is not None else None
        self.builtin_root = _root(builtin_root) if builtin_root is not None else None
        self.max_bytes = max_bytes
        self.tier2_available = False  # set by callers when [fx] is enabled and the sandbox selftest passes
        for path in self._writable_roots():
            _mkdir(path)

    def _writable_roots(self) -> list[Path]:
        return sorted(set([self.root, *([self.overlay] if self.overlay else [])]), key=str)

    def _roots(self) -> list[Path]:
        return list(dict.fromkeys([*([self.overlay] if self.overlay else []), self.root,
                                  *([self.builtin_root] if self.builtin_root else [])]))

    @contextmanager
    def _locked(self):
        locks = []
        try:
            for root in self._writable_roots():
                parent = _directory(root)
                try:
                    fd = os.open(".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                                 0o600, dir_fd=parent)
                except OSError as exc:
                    raise LibraryError("unsafe .lock file (symlink or nonregular)") from exc
                finally:
                    os.close(parent)
                try:
                    _regular(os.fstat(fd), ".lock")
                    fcntl.flock(fd, fcntl.LOCK_EX)
                except BaseException:
                    os.close(fd)
                    raise
                locks.append(fd)
                total = 0
                for file in _walk(root):
                    total += file.stat().st_size
                    if total > self.max_bytes:
                        raise LibraryError("library size cap exceeded")
            yield
        finally:
            for fd in reversed(locks):
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)

    def _load_object(self, path: Path) -> StoredAsset:
        try:
            manifest = Manifest.model_validate_json(_read(path / "manifest.json"))
            expected = f"{manifest.version}-{manifest.content_sha256[:12]}"
            if path.name != expected or path.parent.name != manifest.name or path.parent.parent.name != manifest.kind:
                raise LibraryError("object path and manifest identity differ")
            data = _payload(path / "payload")
            verify_content(manifest, data)
            validation = _json(path / "validation.json")
            try:
                _validation(validation, manifest.content_sha256)
                # Older immutable manifests may predate measured-cost persistence.
                # Expose derived metadata without rewriting their on-disk bytes.
                manifest = manifest.model_copy(update={"cost": _measured_cost(manifest.cost, validation)})
                status = "unreviewed"
            except LibraryError:
                status = "unvalidated"
            return StoredAsset(manifest, path, f"{manifest.name}@{manifest.version}#{manifest.content_sha256}",
                               status, validation, tuple(validation.get("flags", [])))
        except (ValueError, OSError) as exc:
            raise LibraryError(f"asset integrity failure: {path.name}: {exc}") from exc

    def _objects(self, root: Path) -> list[StoredAsset]:
        assets = []
        for section in ("objects", "trash"):
            for path in _walk(root / section):
                if path.name == "manifest.json" and len(path.relative_to(root / section).parts) == 4:
                    assets.append(self._load_object(path.parent))
        return assets

    def _all(self, locked_dependencies: dict[str, str] | None = None) -> list[StoredAsset]:
        from editz.assetlib.reviews import ReviewLog
        from editz.assetlib.resolve import blocked_assets
        assets = []
        local = ReviewLog(self.overlay / "local-reviews.jsonl") if self.overlay else None
        shared_review = ReviewLog(self.root / "reviews.jsonl")
        shared_refs = [parse_ref(row["ref"]) for row in shared_review.rows] if self.overlay or self.builtin_root else []

        def globally_rejected(asset):
            # The same content can have a different overlay version. Replay its
            # shared identities so explicit global keep/favourite still works,
            # including after GC removed the original shared object.
            versions = {asset.manifest.version} | {
                ref.version for ref in shared_refs if ref.name == asset.manifest.name and
                ref.hash_prefix and asset.manifest.content_sha256.startswith(ref.hash_prefix)}
            return any(shared_review.status(
                replace(asset, manifest=asset.manifest.model_copy(update={"version": version})),
                default="unreviewed") == "rejected" for version in versions)

        for root in self._roots():
            review = shared_review if root == self.root else ReviewLog(root / "reviews.jsonl")
            for asset in self._objects(root):
                status = review.status(asset)
                if root != self.root and globally_rejected(asset):
                    status = "rejected"
                if local:
                    local_status = local.status(asset, default=status)
                    # Local choices may narrow availability, but cannot revive a globally rejected asset.
                    if (status not in {"rejected", "deleted", "unvalidated"} or
                            status == "deleted" and local_status == "rejected"):
                        status = local_status
                if asset.status == "unvalidated":
                    status = "unvalidated"
                elif asset.path.is_relative_to(root / "trash") and status in AVAILABLE:
                    # A crash after moving but before a matching restore may never make it available.
                    status = "deleted"
                elif asset.manifest.tier == 2 and not self.tier2_available and status in AVAILABLE:
                    status = "unavailable"
                assets.append(replace(asset, status=status))
        return blocked_assets(assets, locked_dependencies)

    def _select(self, ref: str, kind: str | None = None, inspect: bool = False,
                allow_deleted: bool = False, locked_dependencies: dict[str, str] | None = None) -> StoredAsset:
        from editz.assetlib.resolve import select_asset
        result = select_asset(self, self._all(locked_dependencies), ref, kind)
        if not inspect and result.status not in AVAILABLE:
            parsed = parse_ref(ref)
            if not (allow_deleted and result.status == "deleted" and parsed.hash_prefix and
                    result.manifest.content_sha256.startswith(parsed.hash_prefix)):
                if result.status == "unavailable" and result.manifest.tier == 2:
                    raise LibraryError(f"Tier 2 asset {ref} needs `editz build-image --fx` and Tier 2 enabled "
                                       "([fx] enabled = true or `editz run --tier2`); see `editz doctor`")
                raise LibraryError(f"asset {ref} is {result.status}")
        return result

    def get(self, ref: str, kind: str | None = None, allow_deleted: bool = False,
            locked_dependencies: dict[str, str] | None = None) -> StoredAsset:
        with self._locked():
            return self._select(ref, kind, allow_deleted=allow_deleted, locked_dependencies=locked_dependencies)

    def inspect(self, ref: str, kind: str | None = None) -> StoredAsset:
        """Read verified metadata for a review, even when the asset cannot be rendered."""
        with self._locked():
            return self._select(ref, kind, inspect=True)

    def list(self, kind: str | None = None, status: str | None = None,
             include_unavailable: bool = False) -> list[StoredAsset]:
        with self._locked():
            result = self._all()
            if kind:
                result = [a for a in result if a.manifest.kind == kind]
            if status and status != "all":
                result = [a for a in result if a.status == ("unreviewed" if status == "new" else status)]
            elif not include_unavailable and status != "all":
                result = [a for a in result if a.status in AVAILABLE]
            return sorted(result, key=lambda a: (a.ref, str(a.path)))

    def pin_dependencies(self, manifest: Manifest) -> Manifest:
        """Return the semantic manifest to hash and validate, before publish()."""
        from editz.assetlib.resolve import pin_dependencies
        with self._locked():
            return pin_dependencies(self, manifest)

    def publish(self, manifest: Manifest, payload: dict[str, bytes], validation: dict,
                previews: dict[str, bytes] | None = None) -> StoredAsset:
        with self._locked():
            return self._publish(manifest, payload, validation, previews)

    def publish_global(self, manifest: Manifest, payload: dict[str, bytes], validation: dict,
                       previews: dict[str, bytes] | None = None) -> StoredAsset:
        """Publish reusable content without changing project discovery, pins or reviews."""
        from editz.assetlib.resolve import pin_dependencies
        shared = Library(self.root, builtin_root=self.builtin_root, max_bytes=self.max_bytes)
        with self._locked():
            if any(a.manifest.name == manifest.name and a.manifest.kind != manifest.kind for a in self._all()):
                raise LibraryError("asset name is ambiguous across kinds")
            # Project reviews still constrain this authoring call. The complete dependency
            # closure must also exist and be available independently of this project.
            pin_dependencies(self, manifest)
            try:
                pin_dependencies(shared, manifest)
            except LibraryError as exc:
                raise LibraryError(f"shared publication requires globally available dependencies: {exc}") from exc
            # Both roots are already locked. Do not acquire a second flock on the shared root.
            return shared._publish(manifest, payload, validation, previews)

    def _publish(self, manifest: Manifest, payload: dict[str, bytes], validation: dict,
                 previews: dict[str, bytes] | None = None, trusted: bool = False) -> StoredAsset:
        from editz.assetlib.resolve import pin_dependencies
        manifest = Manifest.model_validate_json(manifest.model_dump_json())
        validate_payload(payload)
        if not trusted and (manifest.name in self._reserved() or manifest.provenance.origin == "builtin"):
            raise LibraryError("reserved builtin name or origin requires the trusted seed API")
        pinned = pin_dependencies(self, manifest)
        digest = content_sha256(pinned, payload)
        if digest != manifest.content_sha256:
            raise LibraryError("pin dependencies before hashing and validation; content hash mismatch")
        _validation(validation, digest)
        manifest = manifest.model_copy(update={"cost": _measured_cost(manifest.cost, validation)})
        pinned = pinned.model_copy(update={"cost": manifest.cost})
        old = self._all()
        same_name = [a for a in old if a.manifest.name == manifest.name]
        if any(a.manifest.kind != manifest.kind for a in same_name):
            raise LibraryError("asset name is ambiguous across kinds")
        target = self.overlay or self.root
        own = [a for a in same_name if a.path.is_relative_to(target)]
        for asset in own:
            if asset.manifest.content_sha256 == digest:
                return asset
        refs = self._repair_refs(target)
        record = refs.get((manifest.kind, manifest.name), {"latest": 0, "versions": {}})
        version = record["latest"] + 1
        if version > 9999:
            raise LibraryError("asset version limit 9999 reached")
        manifest = pinned.model_copy(update={"version": version, "content_sha256": digest})
        previews = previews or {}
        if previews:
            validate_payload(previews)
            allowed = {"still.png", "clip.mp4", "sheet.png", "audio.wav", "waveform.png"}
            if set(previews) - allowed:
                raise LibraryError("unsupported preview filename")
        total = sum(p.stat().st_size for p in _walk(target))
        added = sum(map(len, payload.values())) + sum(map(len, previews.values()))
        manifest_bytes = manifest.model_dump_json(indent=2).encode()
        added += len(manifest_bytes) + len(canonical_json(validation))
        ref_path = target / "refs" / manifest.kind / f"{manifest.name}.json"
        projected_refs = {"latest": version, "versions": {**record["versions"], str(version): digest[:12]}}
        added += len(canonical_json(projected_refs)) - (ref_path.stat().st_size if ref_path.exists() else 0)
        if total + added > self.max_bytes:
            raise LibraryError("library size cap exceeded")
        staging = target / ".staging" / uuid.uuid4().hex
        dest = target / "objects" / manifest.kind / manifest.name / f"{version}-{digest[:12]}"
        try:
            for name, data in payload.items():
                _write(staging / "payload" / name, data)
            for name, data in previews.items():
                _write(staging / "previews" / name, data)
            _write_json(staging / "validation.json", validation)
            # Manifest is the final file; readers see the directory only after atomic rename.
            _write(staging / "manifest.json", manifest_bytes)
            _mkdir(dest.parent)
            _rename(staging, dest)
            self._repair_refs(target)
        finally:
            if staging.exists():
                shutil.rmtree(staging)
        return self._select(f"{manifest.name}@{version}#{digest}", manifest.kind, inspect=True)

    @staticmethod
    def _reserved() -> set[str]:
        names = set(RESERVED)
        from editz.assetlib.builtins import BUILTIN_NAMES
        names.update(BUILTIN_NAMES)
        from importlib import resources
        names.update(p.name.removesuffix(".svg") for p in resources.files("editz").joinpath(
            "graphics_templates").iterdir() if p.name.endswith(".svg"))
        return names

    def seed_builtin(self, name: str, validation: dict | None = None) -> StoredAsset:
        """Only package-owned generators may seed reserved names; caller bytes are never accepted."""
        from editz.assetlib.builtins import builtin_asset
        manifest, payload = builtin_asset(name)
        with self._locked():
            for asset in self._all():
                if asset.manifest.content_sha256 == manifest.content_sha256:
                    return asset  # Includes unavailable objects; seeding never revives an owner decision.
            workdir = (self.overlay or self.root) / ".validation" / name
            if validation is None and manifest.kind in ("recipe", "format"):
                from editz.assetlib.macro_validation import validate_macro_asset
                validation = validate_macro_asset(manifest, payload)
            elif validation is None and manifest.kind == "text-style":
                from editz.assetlib.textstyle import validate_text_style
                validation = validate_text_style(manifest, payload)
            elif validation is None:
                from editz.fx.validation import validate_asset
                validation = validate_asset(manifest, payload, workdir)
            _validation(validation, manifest.content_sha256)
            previews = {}
            if "preview" in validation:
                preview = validation["preview"]
                if not isinstance(preview, dict):
                    raise LibraryError("invalid builtin preview metadata")
                keys = ((("audio", "audio.wav"), ("waveform", "waveform.png")) if manifest.kind == "sound" else
                        (("video", "clip.mp4"), ("still", "still.png"), ("sheet", "sheet.png")))
                for key, filename in keys:
                    if not isinstance(preview.get(key), str):
                        raise LibraryError("missing builtin preview path")
                    path = Path(preview[key]).absolute()
                    if ".." in path.parts or not path.is_relative_to(workdir):
                        raise LibraryError("builtin preview escaped its validation directory")
                    previews[filename] = _read(path, 64 * 1024 * 1024)
            return self._publish(manifest, payload, validation, previews, trusted=True)

    def _repair_refs(self, root: Path) -> dict:
        records = {}
        # Preserve counters even after GC, so deleted versions are never reassigned.
        for path in _walk(root / "refs"):
            if path.suffix != ".json" or len(path.relative_to(root / "refs").parts) != 2:
                raise LibraryError("invalid refs path")
            value = _json(path)
            if (not isinstance(value, dict) or not isinstance(value.get("latest"), int) or
                    isinstance(value["latest"], bool) or not 0 <= value["latest"] <= 9999 or
                    not isinstance(value.get("versions"), dict)):
                raise LibraryError("corrupt refs record")
            for version, digest in value["versions"].items():
                if (not re.fullmatch(r"[1-9][0-9]{0,3}", version) or not isinstance(digest, str) or
                        not re.fullmatch(r"[0-9a-f]{12,64}", digest) or int(version) > value["latest"]):
                    raise LibraryError("corrupt refs version")
            records[(path.parent.name, path.stem)] = value
        for asset in self._objects(root):
            m = asset.manifest
            row = records.setdefault((m.kind, m.name), {"latest": 0, "versions": {}})
            previous = row["versions"].get(str(m.version))
            if previous and not m.content_sha256.startswith(previous):
                raise LibraryError("conflicting immutable version in refs")
            row["latest"] = max(row["latest"], m.version)
            row["versions"][str(m.version)] = m.content_sha256[:12]
        for (kind, name), row in records.items():
            path = root / "refs" / kind / f"{name}.json"
            wanted = canonical_json(row)
            if not path.exists() or _read(path) != wanted:
                _write(path, wanted)
        return records

    def review(self, ref: str, action: str, note: str = "", all_versions: bool = False) -> StoredAsset:
        if action in ("delete", "rm"):
            return self.rm(ref, note=note)
        if action == "restore":
            return self.restore(ref, note=note)
        from editz.assetlib.reviews import ReviewLog
        with self._locked():
            asset = self._select(ref, inspect=True)
            path = self.overlay / "local-reviews.jsonl" if self.overlay else self.root / "reviews.jsonl"
            ReviewLog(path).append(asset.ref, action, note, all_versions)
            return self._select(asset.ref, inspect=True)

    def rm(self, ref: str, note: str = "") -> StoredAsset:
        from editz.assetlib.reviews import ReviewLog
        with self._locked():
            asset = self._select(ref, inspect=True)
            target = self.overlay or self.root
            if not asset.path.is_relative_to(target):
                raise LibraryError("cannot delete an asset owned by another library")
            ReviewLog(target / "reviews.jsonl").append(asset.ref, "delete", note)
            dest = target / "trash" / asset.manifest.kind / asset.manifest.name / asset.path.name
            if asset.path != dest:
                _mkdir(dest.parent)
                _rename(asset.path, dest)
            return self._select(asset.ref, inspect=True)

    def restore(self, ref: str, note: str = "") -> StoredAsset:
        from editz.assetlib.reviews import ReviewLog
        with self._locked():
            asset = self._select(ref, inspect=True)
            target = self.overlay or self.root
            if not asset.path.is_relative_to(target):
                raise LibraryError("cannot restore an asset owned by another library")
            dest = target / "objects" / asset.manifest.kind / asset.manifest.name / asset.path.name
            if asset.path != dest:
                _mkdir(dest.parent)
                _rename(asset.path, dest)
            ReviewLog(target / "reviews.jsonl").append(asset.ref, "restore", note)
            return self._select(asset.ref, inspect=True)

    def reindex(self) -> int:
        from editz.assetlib.index import rebuild
        with self._locked():
            for root in self._writable_roots():
                self._repair_refs(root)
            return rebuild(self)

    def search(self, **kwargs) -> list[dict]:
        from editz.assetlib.index import search
        with self._locked():
            return search(self, **kwargs)

    def record_use(self, ref: str, export_id: str, *, allow_deleted: bool = False,
                   locked_dependencies: dict[str, str] | None = None) -> None:
        """Record an owner-approved export once; call only after checkpoint 2 approval."""
        from editz.assetlib.index import _uses
        if (not isinstance(export_id, str) or not 1 <= len(export_id) <= 200 or
                any(ord(char) < 32 for char in export_id)):
            raise LibraryError("invalid approved export id")
        with self._locked():
            asset = self._select(ref, allow_deleted=allow_deleted, locked_dependencies=locked_dependencies)
            _uses(self)  # malformed audit data must not be overwritten or silently ignored
            # Usage follows the asset's owner so shared assets retain their
            # popularity across projects; project-only assets stay local.
            owner = self.overlay if self.overlay and asset.path.is_relative_to(self.overlay) else self.root
            path = owner / "uses.jsonl"
            raw = _read(path, MAX_LOG) if path.exists() else b""
            if any(row.get("ref") == asset.ref and row.get("export_id") == export_id
                   for row in (json.loads(line) for line in raw.splitlines())):
                return
            row = {"ref": asset.ref, "export_id": export_id, "approved": True,
                   "ts": datetime.now(UTC).isoformat()}
            data = raw + canonical_json(row) + b"\n"
            if len(data) > MAX_LOG:
                raise LibraryError("approved-uses audit size cap exceeded")
            total = sum(item.stat().st_size for item in _walk(owner))
            if total + len(data) - len(raw) > self.max_bytes:
                raise LibraryError("library size cap exceeded by approved-uses audit")
            _write(path, data)

    def gc(self, project_roots, dry_run: bool = True, now: datetime | None = None) -> list[dict]:
        from editz.assetlib.reviews import collect
        with self._locked():
            return collect(self, project_roots, dry_run=dry_run, now=now)
