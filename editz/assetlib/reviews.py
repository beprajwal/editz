"""Append-only owner decisions, tombstone audit and conservative garbage collection."""
from __future__ import annotations

import json
import fcntl
import os
import re
import shutil
from datetime import UTC, datetime, timedelta
from contextlib import ExitStack
from pathlib import Path

from editz.assetlib.models import parse_ref

ACTIONS = {"fav": "favourite", "favorite": "favourite", "favourite": "favourite", "keep": "kept",
           "kept": "kept", "reject": "rejected", "rejected": "rejected", "delete": "deleted",
           "deleted": "deleted", "rm": "deleted", "restore": "unreviewed"}


class ReviewLog:
    def __init__(self, path: Path):
        from editz.assetlib.store import LibraryError, MAX_LOG, _read
        self.path = path
        self.rows = []
        if not path.exists() and not path.is_symlink():
            return
        raw = _read(path, MAX_LOG)
        if raw and not raw.endswith(b"\n"):
            raise LibraryError("incomplete review audit tail; repair required before reuse")
        def unique(items):
            result = {}
            for key, value in items:
                if key in result:
                    raise ValueError("duplicate review key")
                result[key] = value
            return result
        for line in raw.splitlines():
            try:
                row = json.loads(line, object_pairs_hook=unique)
                if (not isinstance(row, dict) or set(row) - {"ts", "ref", "action", "by", "note", "all_versions"}
                        or row.get("action") not in ACTIONS or not isinstance(row.get("note", ""), str)
                        or not isinstance(row.get("by"), str) or not isinstance(row.get("all_versions", False), bool)):
                    raise ValueError("invalid review record")
                parse_ref(row["ref"])
                timestamp = datetime.fromisoformat(row["ts"])
                if timestamp.tzinfo is None:
                    raise ValueError("review timestamp requires timezone")
                if row.get("all_versions") and ACTIONS[row["action"]] != "rejected":
                    raise ValueError("only rejection can apply to all versions")
            except (ValueError, TypeError, KeyError, UnicodeError) as exc:
                raise LibraryError(f"corrupt review audit: {exc}") from exc
            self.rows.append(row)

    def status(self, asset, default: str | None = None) -> str:
        status = default or asset.status
        name, version = asset.manifest.name, asset.manifest.version
        reject_name = False
        for row in self.rows:
            parsed = parse_ref(row["ref"])
            if parsed.name != name:
                continue
            if row.get("all_versions"):
                reject_name = True
            elif parsed.version == version and (not parsed.hash_prefix or
                                               asset.manifest.content_sha256.startswith(parsed.hash_prefix)):
                action = ACTIONS[row["action"]]
                # Moving an object into or out of trash is not an approval.
                # A later explicit keep/favourite may reverse a version rejection.
                if status != "rejected" or action not in {"deleted", "unreviewed"}:
                    status = action
        return "rejected" if reject_name else status

    def changed_at(self, asset) -> datetime:
        result = asset.manifest.created
        if result.tzinfo is None:
            result = result.replace(tzinfo=UTC)
        for row in self.rows:
            parsed = parse_ref(row["ref"])
            if parsed.name == asset.manifest.name and (row.get("all_versions") or
                    parsed.version == asset.manifest.version and (not parsed.hash_prefix or
                    asset.manifest.content_sha256.startswith(parsed.hash_prefix))):
                result = max(result, datetime.fromisoformat(row["ts"]))
        return result

    def append(self, ref: str, action: str, note: str = "", all_versions: bool = False, by: str = "owner") -> dict:
        from editz.assetlib.store import LibraryError, MAX_LOG, _directory, _regular
        parse_ref(ref)
        if action not in ACTIONS or (all_versions and ACTIONS[action] != "rejected"):
            raise LibraryError("invalid review action or all_versions")
        if not isinstance(note, str) or len(note) > 2000 or any(ord(c) < 32 and c not in "\n\t" for c in note):
            raise LibraryError("review note is too long or contains controls")
        row = {"ts": datetime.now(UTC).isoformat(), "ref": ref, "action": action, "by": by,
               "note": note, "all_versions": all_versions}
        data = (json.dumps(row, ensure_ascii=True, allow_nan=False, sort_keys=True) + "\n").encode()
        parent = _directory(self.path.parent, create=True)
        try:
            fd = os.open(self.path.name, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                         0o600, dir_fd=parent)
            try:
                _regular(os.fstat(fd), self.path.name)
                if os.fstat(fd).st_size + len(data) > MAX_LOG:
                    raise LibraryError("review audit size cap exceeded")
                with os.fdopen(fd, "ab", closefd=False) as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(fd)
                os.fsync(parent)
            finally:
                os.close(fd)
        finally:
            os.close(parent)
        self.rows.append(row)
        return row


def _pinned_hashes(project_roots) -> set[str]:
    from editz.assetlib.store import LibraryError, _json, _walk, _root
    hashes = set()

    def visit(value):
        if isinstance(value, dict):
            for key, child in value.items():
                visit(key)
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)
        elif isinstance(value, str):
            hashes.update(re.findall(r"(?<![0-9a-f])[0-9a-f]{12,64}(?![0-9a-f])", value))

    for project in project_roots:
        root = _root(Path(project))
        # Reels hold lockfiles. Do not walk raw media (unrelated multi-GB footage).
        for file in _walk(root / "reels", max_file=None):
            if file.name == "assets.lock.json":
                visit(_json(file))
        if (root / "assets.lock.json").exists():
            visit(_json(root / "assets.lock.json"))
    return hashes


def _old_unpinned(path, cutoff, pins):
    from editz.assetlib.store import _walk, _read, MAX_JSON, LibraryError
    if path.is_symlink():
        raise LibraryError("symlink draft")
    files = list(_walk(path, max_file=None)) if path.is_dir() else [path]
    latest = max([path.stat().st_mtime, *(file.stat().st_mtime for file in files)])
    if datetime.fromtimestamp(latest, UTC) > cutoff or any(pin in path.name for pin in pins):
        return False
    return not any(any(pin.encode() in _read(file, MAX_JSON) for pin in pins)
                   for file in files if file.suffix == ".json")


def _authoring_rows(project, cutoff, pins, leases):
    from editz.assetlib.store import _directory, _regular, _root, _json, _walk, LibraryError
    root = project / "authoring"
    if not root.exists():
        return []
    _root(root)
    rows = []
    for session in sorted(root.iterdir()):
        if session.is_symlink():
            raise LibraryError("symlink in project authoring")
        if not re.fullmatch(r"[0-9a-f]{32}", session.name):
            continue  # spend and QA audits are never draft garbage
        state_path = session / "state.json"
        if not state_path.exists():
            raise LibraryError("authoring state is missing; refusing garbage collection")
        files = list(_walk(session, max_file=None))
        if datetime.fromtimestamp(state_path.stat().st_mtime, UTC) > cutoff:
            continue  # an active controller refreshes its durable session state
        held = ExitStack()
        try:
            # Library.gc already holds the library lock. Never wait on an authoring
            # lock: the writer may hold it while waiting to publish to this library.
            for path in [session / ".lock", *[p for p in files if p.parent != session and
                                             p.name in {".lock", ".controller.lock"}]]:
                parent = _directory(path.parent)
                try:
                    fd = os.open(path.name, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
                finally:
                    os.close(parent)
                held.callback(os.close, fd)
                _regular(os.fstat(fd), path.name)
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if datetime.fromtimestamp(state_path.stat().st_mtime, UTC) > cutoff:
                continue  # a writer may have refreshed state before we acquired its lock
            state = _json(state_path)
            if not isinstance(state, dict) or state.get("version") != 1 or not isinstance(state.get("drafts"), dict):
                raise LibraryError("corrupt authoring state; refusing garbage collection")
            records = state["drafts"]
            if any(not isinstance(row, dict) for row in records.values()):
                raise LibraryError("corrupt authoring draft records")
            if any(row.get("status") in {"pending_qa", "publishing"} for row in records.values()):
                continue
            drafts = session / "drafts"
            for draft in sorted(drafts.iterdir()) if drafts.exists() else []:
                if records.get(draft.name, {}).get("status") not in {"draft", "rejected"}:
                    continue
                if _old_unpinned(draft, cutoff, pins):
                    rows.append({"ref": None, "path": str(draft), "reason": "unused authoring draft"})
            # An old preview is disposable cache, but preserve the whole cache if
            # this scope contains a pinned draft whose preview identity is opaque.
            protected_scope = any(any(pin.encode() in raw for pin in pins)
                                  for raw in (_read_manifest(path) for path in files if path.name == "manifest.json"))
            if not protected_scope:
                previews = session / "previews"
                for preview in sorted(previews.iterdir()) if previews.exists() else []:
                    if _old_unpinned(preview, cutoff, pins):
                        rows.append({"ref": None, "path": str(preview), "reason": "unused authoring preview"})
            for staging in sorted(session.iterdir()):
                if staging.name.startswith((".draft-", ".preview-", ".validate-", ".look-")) and \
                        _old_unpinned(staging, cutoff, pins):
                    rows.append({"ref": None, "path": str(staging), "reason": "interrupted authoring render"})
            leases.enter_context(held.pop_all())
        except BlockingIOError:
            continue
        finally:
            held.close()
    return rows


def _read_manifest(path):
    from editz.assetlib.store import _read, MAX_JSON
    return _read(path, MAX_JSON)


def collect(library, project_roots, dry_run: bool = True, now: datetime | None = None) -> list[dict]:
    with ExitStack() as leases:
        return _collect(library, project_roots, dry_run, now, leases)


def _collect(library, project_roots, dry_run, now, leases):
    from editz.assetlib.store import _walk, _root, _json, _read, MAX_JSON, LibraryError
    now = now or datetime.now(UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    cutoff = now - timedelta(days=30)
    roots = [Path(p) for p in project_roots]
    pins = _pinned_hashes(roots)
    rows = []
    target = library.overlay or library.root
    reviews = ReviewLog(target / "reviews.jsonl")
    local = ReviewLog(target / "local-reviews.jsonl")
    assets = library._all()
    protected = pins | {asset.manifest.content_sha256 for asset in assets if asset.status in {"kept", "favourite"}}
    for asset in assets:
        if not asset.path.is_relative_to(target) or asset.status not in {"rejected", "deleted"}:
            continue
        digest = asset.manifest.content_sha256
        if any(digest.startswith(pin) for pin in pins):
            continue
        if max(reviews.changed_at(asset), local.changed_at(asset)) > cutoff:
            continue
        rows.append({"ref": asset.ref, "path": str(asset.path), "reason": asset.status})
    # Drafts are eligible only when older than the retention period and not named by a lock hash.
    for project in roots:
        project = _root(project)
        pending = project / "interactive" / "pending.json"
        if pending.exists():
            _json(pending)  # never discard work that a suspended agent may still use
            continue
        rows += _authoring_rows(project, cutoff, protected, leases)
        runs = project / "runs"
        if not runs.exists():
            continue
        for run in sorted(runs.iterdir()):
            if run.is_symlink():
                raise LibraryError("symlink in project runs")
            if not run.is_dir():
                continue
            drafts = run / "drafts"
            if not drafts.exists():
                continue
            for draft in sorted(drafts.iterdir()):
                if _old_unpinned(draft, cutoff, protected):
                    rows.append({"ref": None, "path": str(draft), "reason": "unused draft"})
    rows.sort(key=lambda row: (row["ref"] or "", row["path"]))
    if not dry_run:
        library._repair_refs(target)
        for row in rows:
            path = Path(row["path"])
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
    return rows
