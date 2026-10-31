""".editzpack: share library assets between machines (spec §13.5).

A pack is a zip: `pack.json` plus `objects/<kind>/<name>/<version>-<hash12>/{manifest.json, payload/...}`. Packs are
unsigned (owner decision); trust comes from the importer, which:

- refuses symlinks, absolute paths, `..`, backslashes and anything outside that layout, more than 200 MB in total,
  5,000 entries or a 100:1 compression ratio (sizes are counted while reading, never taken from the zip header);
- recomputes every content_sha256 and refuses the whole pack on a mismatch;
- re-runs G0 and re-renders and re-validates every object locally (G1-G9; shipped previews and validation.json are
  never read: the exporter doesn't ship them and the importer refuses them);
- imports as `unreviewed` with provenance origin `imported` and the pack's sha256;
- applies the pack's review states only with --with-reviews, and never favourite/kept to a Tier 2 or role asset;
- skips Tier 2 and role assets unless --allow-tier2 / --allow-roles.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import stat
import tempfile
import zipfile
from dataclasses import dataclass, field

from pathlib import Path

from editz.assetlib.canonical import canonical_json, validate_payload, verify_content
from editz.assetlib.models import Manifest
from editz.assetlib.store import Library, LibraryError

PACK_VERSION = 1
MAX_TOTAL = 200 * 1024 * 1024
MAX_ENTRIES = 5000
MAX_RATIO = 100
MAX_PACK_JSON = 4 * 1024 * 1024
SUFFIX = ".editzpack"
_OBJECT = re.compile(r"^objects/([a-z-]{3,10})/([a-z0-9][a-z0-9-]{0,47})/([1-9][0-9]{0,3})-([0-9a-f]{12})/"
                     r"(manifest\.json|payload/[A-Za-z0-9._/-]{1,200})$")
REVIEWABLE = {"favourite": "favourite", "kept": "keep", "rejected": "reject"}


class PackError(LibraryError):
    pass


# ---- export --------------------------------------------------------------------------------------------------


def export_pack(library: Library, out: Path, *, kinds: list[str] | None = None,
                statuses: tuple[str, ...] = ("favourite", "kept"), with_reviews: bool = False) -> dict:
    """Write the matching assets (and, with_reviews, their review states) into a pack; previews and validation
    evidence stay behind (the importer re-renders). Built-in assets are never exported."""
    assets = [a for a in library.list(status="all")
              if a.status in statuses and (not kinds or a.manifest.kind in kinds)
              and a.manifest.provenance.origin != "builtin"]
    if not assets:
        raise PackError("no assets match the export filter")
    objects, reviews = [], []
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for a in sorted(assets, key=lambda x: (x.manifest.kind, x.manifest.name, x.manifest.version)):
            m = a.manifest
            base = f"objects/{m.kind}/{m.name}/{m.version}-{m.content_sha256[:12]}"
            z.writestr(_info(f"{base}/manifest.json"), m.model_dump_json(indent=2))
            for name, data in sorted(a.payload().items()):
                z.writestr(_info(f"{base}/payload/{name}"), data)
            objects.append({"kind": m.kind, "name": m.name, "version": m.version, "content_sha256": m.content_sha256})
            if with_reviews and a.status in REVIEWABLE:
                reviews.append({"content_sha256": m.content_sha256, "status": a.status})
        pack = {"editzpack": PACK_VERSION, "objects": objects,
                **({"reviews": reviews} if with_reviews else {})}
        z.writestr(_info("pack.json"), json.dumps(pack, indent=1, sort_keys=True))
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(buf.getvalue())
    return {"path": str(out), "sha256": hashlib.sha256(buf.getvalue()).hexdigest(), "objects": len(objects),
            "reviews": len(reviews)}


def _info(name: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))  # stable bytes for the same assets
    info.external_attr = (stat.S_IFREG | 0o644) << 16
    info.compress_type = zipfile.ZIP_DEFLATED
    return info


# ---- reading, with every guard ---------------------------------------------------------------------------------


@dataclass
class PackObject:
    manifest: Manifest
    payload: dict[str, bytes]


@dataclass
class Pack:
    sha256: str
    objects: list[PackObject] = field(default_factory=list)
    reviews: dict[str, str] = field(default_factory=dict)  # content_sha256 -> status


def _safe_name(name: str) -> None:
    parts = name.split("/")
    if (not name or name.startswith("/") or "\\" in name or ":" in name or "\x00" in name
            or any(p in ("", ".", "..") for p in parts)):
        raise PackError(f"unsafe entry name {name!r}")


def read_pack(path: Path) -> Pack:
    """Every guard of §13.5 before anything is trusted: layout, symlinks, sizes, ratio, hashes, schema."""
    raw = Path(path).read_bytes() if Path(path).stat().st_size <= MAX_TOTAL else None
    if raw is None:
        raise PackError(f"pack is larger than {MAX_TOTAL // (1024 * 1024)} MB")
    digest = hashlib.sha256(raw).hexdigest()
    try:
        z = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as e:
        raise PackError(f"not a zip: {e}") from e
    infos = z.infolist()
    if len(infos) > MAX_ENTRIES:
        raise PackError(f"pack has {len(infos)} entries; at most {MAX_ENTRIES}")
    names, files, total, packed = set(), {}, 0, 0
    for info in infos:
        name = info.filename
        _safe_name(name)
        if name in names:
            raise PackError(f"duplicate entry {name!r}")
        names.add(name)
        kind = stat.S_IFMT(info.external_attr >> 16)  # 0: a zip tool that records no file type
        if kind and kind not in (stat.S_IFREG, stat.S_IFDIR):
            raise PackError(f"{name!r} is a symlink or special file")
        if info.is_dir():
            continue
        if name != "pack.json" and not _OBJECT.match(name):
            raise PackError(f"unexpected entry {name!r} (previews and validation are never imported)")
        data = _read_bounded(z, info, MAX_TOTAL - total)
        total += len(data)
        packed += info.compress_size
        if info.compress_size and len(data) > MAX_RATIO * max(info.compress_size, 1) and len(data) > 1024 * 1024:
            raise PackError(f"{name!r} expands more than {MAX_RATIO}:1")
        files[name] = data
    if packed and total > MAX_RATIO * packed and total > 1024 * 1024:
        raise PackError(f"the pack expands more than {MAX_RATIO}:1")
    if "pack.json" not in files or len(files["pack.json"]) > MAX_PACK_JSON:
        raise PackError("pack.json is missing or too large")
    try:
        meta = json.loads(files.pop("pack.json"))
    except ValueError as e:
        raise PackError(f"pack.json: {e}") from e
    if not isinstance(meta, dict) or meta.get("editzpack") != PACK_VERSION or not isinstance(meta.get("objects"), list):
        raise PackError("pack.json is not an editz pack (version 1)")
    grouped: dict[str, dict[str, bytes]] = {}
    for name, data in files.items():
        m = _OBJECT.match(name)
        grouped.setdefault(name[:name.index(m.group(5))], {})[m.group(5)] = data
    pack = Pack(digest)
    listed = {(o.get("kind"), o.get("name"), o.get("content_sha256")) for o in meta["objects"] if isinstance(o, dict)}
    for base, entries in sorted(grouped.items()):
        if "manifest.json" not in entries:
            raise PackError(f"{base}: no manifest.json")
        try:
            manifest = Manifest.model_validate_json(entries.pop("manifest.json"))
        except ValueError as e:
            raise PackError(f"{base}manifest.json: {str(e)[:300]}") from e
        kind, name, version, h12 = _OBJECT.match(base + "manifest.json").groups()[:4]
        if (manifest.kind, manifest.name, str(manifest.version), manifest.content_sha256[:12]) != (kind, name, version, h12):
            raise PackError(f"{base}: the manifest doesn't match its folder")
        payload = {k[len("payload/"):]: v for k, v in entries.items()}
        try:
            validate_payload(payload)
            verify_content(manifest, payload)  # re-hash: a mismatch refuses the whole pack
        except ValueError as e:
            raise PackError(f"{base}: content hash mismatch or bad payload: {str(e)[:300]}") from e
        if (manifest.kind, manifest.name, manifest.content_sha256) not in listed:
            raise PackError(f"{base}: not listed in pack.json")
        pack.objects.append(PackObject(manifest, payload))
    for row in meta.get("reviews", []) or []:
        if isinstance(row, dict) and row.get("status") in REVIEWABLE and isinstance(row.get("content_sha256"), str):
            pack.reviews[row["content_sha256"]] = row["status"]
    return pack


def _read_bounded(z: zipfile.ZipFile, info: zipfile.ZipInfo, limit: int) -> bytes:
    """Decompress counting real bytes (a forged header can't hide a zip bomb)."""
    out = bytearray()
    with z.open(info) as f:
        while chunk := f.read(1024 * 1024):
            out += chunk
            if len(out) > limit:
                raise PackError(f"the pack expands beyond {MAX_TOTAL // (1024 * 1024)} MB")
    return bytes(out)


# ---- import -------------------------------------------------------------------------------------------------------


def _order(objects: list[PackObject]) -> list[PackObject]:
    """Dependencies first (requires inside the pack); a cycle is refused."""
    by_hash = {o.manifest.content_sha256: o for o in objects}
    done, out, visiting = set(), [], set()

    def visit(o: PackObject):
        h = o.manifest.content_sha256
        if h in done:
            return
        if h in visiting:
            raise PackError(f"dependency cycle at {o.manifest.name}")
        visiting.add(h)
        for ref in o.manifest.requires:
            dep = next((d for k, d in by_hash.items() if "#" in ref and k.startswith(ref.split("#")[1])), None)
            if dep is not None:
                visit(dep)
        visiting.discard(h)
        done.add(h)
        out.append(o)

    for o in objects:
        visit(o)
    return out


def default_validator(cfg, render=None):
    """Local re-validation: roles statically plus their dry run; visual kinds re-rendered (G0-G9) with `render`
    (a ValidationConfig; default: the config's own)."""
    def validate(manifest: Manifest, payload: dict[str, bytes], workdir: Path) -> dict:
        if manifest.kind == "role":
            from editz.agents.roles import validate as validate_role
            return validate_role(manifest, payload, allow_tier2=cfg.roles.allow_tier2)
        if manifest.kind not in ("transition", "effect", "filter", "graphic", "look"):
            raise PackError(f"this editz can't validate {manifest.kind} assets yet")
        from editz.fx.validation import validate_asset
        report = validate_asset(manifest, payload, workdir, config=render or cfg)
        g10 = report["gates"]["G10"]
        if g10.get("status") == "pending" and all(report["gates"][f"G{i}"]["passed"] for i in range(10)):
            report["gates"]["G10"] = {"passed": True, "status": "not-run",
                                      "reason": "imported: re-rendered and re-validated locally (G1-G9) without --qa"}
            report["passed"] = True
        return report
    return validate


def import_pack(library: Library, path: Path, *, validator, allow_tier2: bool = False, allow_roles: bool = False,
                with_reviews: bool = False, dry_run: bool = False) -> dict:
    """Import a pack; returns {"sha256", "imported": [...], "skipped": [...], "failed": [...]}. Nothing is
    published from a pack that fails a guard or a hash; an object that fails local validation is reported."""
    pack = read_pack(path)
    out = {"sha256": pack.sha256, "imported": [], "skipped": [], "failed": [], "dry_run": dry_run}
    by_hash = {}
    for obj in _order(pack.objects):
        m = obj.manifest
        label = f"{m.kind} {m.name}@{m.version}"
        if m.provenance.origin == "builtin":
            out["skipped"].append(f"{label}: built-in assets come with editz")
            continue
        if m.tier == 2 and not allow_tier2:
            out["skipped"].append(f"{label}: Tier 2 needs --allow-tier2")
            continue
        if m.kind == "role" and not allow_roles:
            out["skipped"].append(f"{label}: roles need --allow-roles")
            continue
        if m.tier == 2 and not library.tier2_available:
            out["skipped"].append(f"{label}: Tier 2 is unavailable here (no editz-fx sandbox)")
            continue
        imported = m.model_copy(update={"provenance": m.provenance.model_copy(update={
            "origin": "imported", "imported_from": pack.sha256})})
        imported = Manifest.model_validate_json(imported.model_dump_json())
        with tempfile.TemporaryDirectory(prefix="editz-import-") as tmp:
            try:
                report = validator(imported, obj.payload, Path(tmp))
            except (ValueError, OSError) as e:
                out["failed"].append(f"{label}: {str(e)[:300]}")
                continue
            if not report.get("passed"):
                bad = sorted(k for k, g in report.get("gates", {}).items() if not g.get("passed"))
                out["failed"].append(f"{label}: failed {', '.join(bad) or 'validation'}")
                continue
            report = {**report, "flags": sorted(set(report.get("flags", [])) | {"imported"})}
            previews = {}
            for key, name in (("video", "clip.mp4"), ("still", "still.png"), ("sheet", "sheet.png")):
                p = (report.get("preview") or {}).get(key)
                if p and Path(p).is_file():
                    previews[name] = Path(p).read_bytes()
            report.pop("preview", None)
            if dry_run:
                out["imported"].append({"kind": m.kind, "name": m.name, "ref": None, "would": True})
                continue
            try:
                asset = library.publish(imported, obj.payload, json.loads(canonical_json(report)), previews=previews)
            except (ValueError, OSError) as e:
                out["failed"].append(f"{label}: {str(e)[:300]}")
                continue
        by_hash[m.content_sha256] = asset
        out["imported"].append({"kind": m.kind, "name": m.name, "ref": asset.ref, "status": asset.status})
    if with_reviews and not dry_run:
        out["reviews"] = []
        for h, status in sorted(pack.reviews.items()):
            asset = by_hash.get(h)
            if asset is None:
                continue
            if status in ("favourite", "kept") and (asset.manifest.tier == 2 or asset.manifest.kind == "role"):
                out["reviews"].append(f"{asset.ref}: {status} not applied (Tier 2 and roles start unreviewed)")
                continue
            library.review(asset.ref, REVIEWABLE[status], note=f"imported from pack {pack.sha256[:12]}")
            out["reviews"].append(f"{asset.ref}: {status}")
    return out
