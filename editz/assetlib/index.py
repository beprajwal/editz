"""Disposable SQLite FTS cache with deterministic ranking and SQL availability filters."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import uuid
from pathlib import Path

SCHEMA = 1


def _records(library):
    from editz.assetlib.resolve import select_asset
    from editz.assetlib.store import LibraryError
    assets = library._all()
    rows = []
    for asset in assets:
        short = f"{asset.manifest.name}@{asset.manifest.version}"
        try:
            selected = select_asset(library, assets, short, asset.manifest.kind)
        except LibraryError:
            continue
        if selected.path == asset.path:
            rows.append(asset)
    return rows


def _fingerprint(library, assets) -> str:
    from editz.assetlib.canonical import canonical_json
    data = [{"manifest": a.manifest.model_dump(mode="json"), "path": str(a.path), "status": a.status,
             "flags": a.flags, "validation": a.validation, "blocked_by": a.blocked_by} for a in assets]
    return hashlib.sha256(canonical_json({"schema": SCHEMA, "assets": data,
                                        "tier2": library.tier2_available, "uses": _uses(library)})).hexdigest()


def _uses(library):
    from editz.assetlib.store import LibraryError, MAX_LOG, _read
    result = {}
    for root in library._roots():
        path = root / "uses.jsonl"
        if not path.exists():
            continue
        raw = _read(path, MAX_LOG)
        if raw and not raw.endswith(b"\n"):
            raise LibraryError("incomplete approved-uses audit")
        try:
            for line in raw.splitlines():
                row = json.loads(line)
                if row.get("approved") is not True or not isinstance(row.get("export_id"), str):
                    raise ValueError("invalid approved export")
                result.setdefault(row["ref"], set()).add(row["export_id"])
        except (ValueError, KeyError, TypeError) as exc:
            raise LibraryError("corrupt approved-uses audit") from exc
    return {ref: len(ids) for ref, ids in result.items()}


def _rows(assets, uses):
    rows = []
    for asset in assets:
        m = asset.manifest
        rows.append((asset.ref, m.kind, m.title, m.description, json.dumps(m.tags), json.dumps(m.moods),
                     json.dumps({k: v.model_dump(mode="json") for k, v in m.params.items()}), asset.status, m.tier,
                     uses.get(asset.ref, 0), m.cost.cost_class, 1.0 if asset.status != "unvalidated" else 0.0,
                     int("qa-skipped" in asset.flags)))
    return sorted(rows)


def _cache_matches(connection, library, assets, fingerprint):
    if connection.execute("SELECT fingerprint FROM meta").fetchone() != (fingerprint,):
        return False
    rows = connection.execute("SELECT ref,kind,title,description,tags,moods,params,status,tier,uses,cost_class,"
                              "quality,qa_skipped FROM assets ORDER BY ref").fetchall()
    fts = connection.execute("SELECT ref,title,description,tags FROM search_text ORDER BY ref").fetchall()
    expected_fts = sorted((a.ref, a.manifest.title, a.manifest.description, " ".join(a.manifest.tags)) for a in assets)
    return rows == _rows(assets, _uses(library)) and fts == expected_fts


def rebuild(library, assets=None) -> int:
    from editz.assetlib.store import _directory, _regular, _walk, LibraryError
    assets = _records(library) if assets is None else assets
    path = (library.overlay or library.root) / "index.sqlite"
    if path.exists() or path.is_symlink():
        _regular(path.lstat(), path.name)
    temporary = path.with_name(".index-" + uuid.uuid4().hex + ".sqlite")
    # EXCL creates a private regular database before SQLite opens it.
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    os.close(fd)
    connection = sqlite3.connect(temporary)
    try:
        connection.executescript("""
            PRAGMA journal_mode=DELETE;
            CREATE TABLE meta (fingerprint TEXT NOT NULL);
            CREATE TABLE assets (ref TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL,
                description TEXT NOT NULL, tags TEXT NOT NULL, moods TEXT NOT NULL, params TEXT NOT NULL,
                status TEXT NOT NULL, tier INTEGER NOT NULL, uses INTEGER NOT NULL, cost_class INTEGER NOT NULL,
                quality REAL NOT NULL, qa_skipped INTEGER NOT NULL);
            CREATE VIRTUAL TABLE search_text USING fts5(ref UNINDEXED, title, description, tags);
        """)
        connection.executemany("INSERT INTO assets VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", _rows(assets, _uses(library)))
        connection.executemany("INSERT INTO search_text VALUES (?,?,?,?)", [
            (a.ref, a.manifest.title, a.manifest.description, " ".join(a.manifest.tags)) for a in assets])
        connection.execute("INSERT INTO meta VALUES (?)", (_fingerprint(library, assets),))
        connection.commit()
    finally:
        connection.close()
    total = sum(item.stat().st_size for item in _walk(path.parent) if item != path)
    if total > library.max_bytes:
        temporary.unlink()
        raise LibraryError("library size cap exceeded by search index")
    fd = os.open(temporary, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(temporary, path)
    parent = _directory(path.parent)
    try:
        os.fsync(parent)
    finally:
        os.close(parent)
    return len(assets)


def _connect(path):
    from editz.assetlib.store import _regular
    _regular(path.lstat(), path.name)
    # Read-only mode never follows SQL attached filenames or creates journal sidecars.
    con = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    con.execute("PRAGMA query_only=ON")
    return con


def search(library, kind=None, tags=(), moods=(), text=None, favourites_only=False, tier=None, limit=30):
    from editz.assetlib.store import LibraryError
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 30:
        raise LibraryError("search limit must be between 1 and 30")
    if tier not in (None, 1, 2) or isinstance(tier, bool):
        raise LibraryError("search tier must be 1 or 2")
    if not isinstance(favourites_only, bool):
        raise LibraryError("favourites_only must be boolean")
    if text is not None and (not isinstance(text, str) or len(text) > 2000):
        raise LibraryError("search text exceeds the length cap")
    for terms in (tags, moods):
        if not isinstance(terms, (list, tuple)) or len(terms) > 32 or any(
                not isinstance(t, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", t) for t in terms):
            raise LibraryError("invalid search tags/moods")
    assets = _records(library)
    fingerprint = _fingerprint(library, assets)
    path = (library.overlay or library.root) / "index.sqlite"
    stale = True
    if path.exists():
        try:
            con = _connect(path)
            try:
                stale = not _cache_matches(con, library, assets, fingerprint)
            finally:
                con.close()
        except sqlite3.DatabaseError:
            stale = True
    if stale:
        rebuild(library, assets)
    con = _connect(path)
    try:
        con.row_factory = sqlite3.Row
        query_terms = set(tags) | set(moods) | set(re.findall(r"[\w-]+", text.lower() if text else ""))

        def score(status, own_tags, own_moods, uses, quality, cost, skipped):
            own = set(json.loads(own_tags)) | set(json.loads(own_moods))
            union = own | query_terms
            overlap = len(own & query_terms) / len(union) if union else 0.0
            return (3 * (status == "favourite") + (status == "kept") + 2 * overlap + 0.5 * math.log1p(uses)
                    + 0.5 * quality - cost - 0.5 * (status == "unreviewed" and uses == 0) - 0.5 * skipped)

        con.create_function("rank_asset", 7, score, deterministic=True)
        clauses = ["status IN ('unreviewed','kept','favourite')", "(tier = 1 OR ?)"]
        args = [int(library.tier2_available)]
        if kind:
            clauses.append("kind = ?")
            args.append(kind)
        if tier:
            clauses.append("tier = ?")
            args.append(tier)
        if favourites_only:
            clauses.append("status = 'favourite'")
        for field, values in (("tags", tags), ("moods", moods)):
            for value in values:
                clauses.append(f"EXISTS (SELECT 1 FROM json_each(assets.{field}) WHERE value = ?)")
                args.append(value)
        if text:
            tokens = re.findall(r"[\w-]+", text.lower())[:64]
            if tokens:
                clauses.append("ref IN (SELECT ref FROM search_text WHERE search_text MATCH ?)")
                args.append(" OR ".join('"' + token.replace('"', '""') + '"' for token in tokens))
            else:
                clauses.append("0")
        sql = ("SELECT *, rank_asset(status,tags,moods,uses,quality,cost_class,qa_skipped) AS score FROM assets WHERE "
               + " AND ".join(clauses) + " ORDER BY score DESC, ref ASC LIMIT ?")
        rows = [dict(row) for row in con.execute(sql, [*args, limit])]
        for row in rows:
            for name in ("tags", "moods", "params"):
                row[name] = json.loads(row[name])
        return rows
    finally:
        con.close()
