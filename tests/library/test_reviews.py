"""Durable review audit and garbage collection."""
import json
import os
from datetime import UTC, datetime, timedelta

import pytest

from test_store import library, sample


def test_reviews_replay_and_reject_all_covers_future_versions(tmp_path):
    lib = library(tmp_path / "lib")
    first = lib.publish(*sample())
    lib.review(first.ref, "favourite", note="Useful")
    assert library(lib.root).get(first.ref).status == "favourite"
    lib.review(first.ref, "reject", all_versions=True)
    second = lib.publish(*sample(value=2))
    assert lib.inspect(second.ref).status == "rejected"
    with pytest.raises(ValueError, match="rejected"):
        lib.get(second.ref)
    assert lib.search() == []
    records = [json.loads(line) for line in (lib.root / "reviews.jsonl").read_text().splitlines()]
    assert len(records) == 2 and records[-1]["all_versions"] is True and records[0]["note"] == "Useful"


def test_corrupt_review_tail_refuses_reuse(tmp_path):
    lib = library(tmp_path / "lib")
    first = lib.publish(*sample())
    (lib.root / "reviews.jsonl").write_text('{"ref":')
    with pytest.raises(ValueError, match="review|audit"):
        lib.get(first.ref)


def test_delete_restore_and_hash_locked_trash(tmp_path):
    lib = library(tmp_path / "lib")
    first = lib.publish(*sample())
    payload = first.payload()
    lib.rm(first.ref)
    assert lib.inspect(first.ref).status == "deleted"
    with pytest.raises(ValueError):
        lib.get("test-effect@1", allow_deleted=True)
    assert lib.get(first.ref, allow_deleted=True).payload() == payload
    lib.restore(first.ref)
    assert lib.get(first.ref).status == "unreviewed"
    assert lib.get(first.ref).path.is_relative_to(lib.root / "objects")


@pytest.mark.parametrize("overlay", [False, True])
@pytest.mark.parametrize("all_versions", [False, True])
@pytest.mark.parametrize("actions", [
    ("reject", "delete", "restore"),
    ("delete", "reject", "restore"),
])
def test_delete_and_restore_preserve_rejection(tmp_path, overlay, all_versions, actions):
    lib = library(tmp_path / "lib", overlay=tmp_path / "project" if overlay else None)
    asset = lib.publish(*sample())
    rejected = False
    for action in actions:
        lib.review(asset.ref, action, all_versions=all_versions if action == "reject" else False)
        rejected |= action == "reject"
        if rejected:
            reopened = library(lib.root, overlay=lib.overlay)
            assert reopened.inspect(asset.ref).status == "rejected"
            with pytest.raises(ValueError, match="rejected"):
                reopened.get(asset.ref, allow_deleted=True)
    assert lib.inspect(asset.ref).path.is_relative_to((lib.overlay or lib.root) / "objects")
    assert lib.search() == []


def test_explicit_keep_can_reverse_only_a_single_version_rejection(tmp_path):
    lib = library(tmp_path / "lib")
    asset = lib.publish(*sample())
    lib.review(asset.ref, "reject")
    assert lib.review(asset.ref, "keep").status == "kept"
    lib.review(asset.ref, "reject", all_versions=True)
    assert lib.review(asset.ref, "keep").status == "rejected"


def test_gc_preserves_kept_favourites_pins_and_recent_assets(tmp_path):
    lib = library(tmp_path / "lib")
    now = datetime.now(UTC)
    old = now - timedelta(days=40)
    assets = {}
    for name in ["kept", "favourite", "pinned", "rejected", "recent"]:
        manifest, payload, validation = sample(name=name)
        manifest = manifest.model_copy(update={"created": old})
        asset = lib.publish(manifest, payload, validation)
        assets[name] = asset
        lib.review(asset.ref, "keep" if name == "kept" else "favourite" if name == "favourite" else "reject")
    # Age the audit decisions rather than asset creation: a recent rejection must not be collected.
    log = lib.root / "reviews.jsonl"
    rows = [json.loads(line) for line in log.read_text().splitlines()]
    for row in rows:
        if not row["ref"].startswith("recent@"):
            row["ts"] = old.isoformat()
    log.write_text("".join(json.dumps(row) + "\n" for row in rows))
    project = tmp_path / "project"
    reel = project / "reels" / "1"
    reel.mkdir(parents=True)
    (reel / "assets.lock.json").write_text(json.dumps({"pinned@1": assets["pinned"].manifest.content_sha256}))
    planned = lib.gc([project], now=now)
    assert [row["ref"] for row in planned] == [assets["rejected"].ref]
    assert assets["rejected"].path.exists()
    lib.gc([project], dry_run=False, now=now)
    assert not assets["rejected"].path.exists()
    assert all(asset.path.exists() for name, asset in assets.items() if name != "rejected")
    # Collected versions are never reused.
    assert lib.publish(*sample(name="rejected", value=2)).manifest.version == 2


def test_gc_does_not_delete_newly_deleted_kept_asset_or_pinned_trash(tmp_path):
    lib = library(tmp_path / "lib")
    manifest, payload, validation = sample()
    manifest = manifest.model_copy(update={"created": datetime.now(UTC) - timedelta(days=80)})
    asset = lib.publish(manifest, payload, validation)
    lib.review(asset.ref, "keep")
    lib.rm(asset.ref)
    assert lib.gc([]) == []  # retention starts when it is removed, not when it was created


def test_gc_ignores_large_reel_media_but_reads_lockfiles(tmp_path):
    lib = library(tmp_path / "lib")
    project = tmp_path / "project"
    reel = project / "reels" / "1"
    reel.mkdir(parents=True)
    with (reel / "draft.mp4").open("wb") as stream:
        stream.truncate(201 * 1024 * 1024)
    (reel / "assets.lock.json").write_text('{"version":1,"assets":{}}')
    assert lib.gc([project]) == []


def test_duplicate_review_keys_are_corruption(tmp_path):
    lib = library(tmp_path / "lib")
    asset = lib.publish(*sample())
    row = ('{"ts":"2026-10-20T00:00:00+00:00","ref":' + json.dumps(asset.ref) +
           ',"action":"reject","action":"keep","by":"owner","note":""}\n')
    (lib.root / "reviews.jsonl").write_text(row)
    with pytest.raises(ValueError, match="audit|duplicate"):
        lib.get(asset.ref)


def test_gc_preserves_hash_referenced_inside_draft_manifest(tmp_path):
    now = datetime.now(UTC)
    old = (now - timedelta(days=40)).timestamp()
    lib = library(tmp_path / "lib")
    asset = lib.publish(*sample())
    project = tmp_path / "project"
    reel = project / "reels" / "1"
    reel.mkdir(parents=True)
    (reel / "assets.lock.json").write_text(json.dumps({"assets": {"test-effect@1": asset.manifest.content_sha256}}))
    draft = project / "runs" / "old" / "drafts" / "draft-uuid"
    draft.mkdir(parents=True)
    manifest_file = draft / "manifest.json"
    manifest_file.write_text(asset.manifest.model_dump_json())
    os.utime(manifest_file, (old, old))
    os.utime(draft, (old, old))
    assert lib.gc([project], now=now) == []


def test_gc_keeps_drafts_of_a_waiting_interactive_project(tmp_path):
    now = datetime.now(UTC)
    old = (now - timedelta(days=40)).timestamp()
    lib = library(tmp_path / "lib")
    project = tmp_path / "project"
    draft = project / "runs" / "old" / "drafts" / "draft-uuid"
    draft.mkdir(parents=True)
    os.utime(draft, (old, old))
    (project / "interactive").mkdir()
    (project / "interactive" / "pending.json").write_text('{"kind":"agent"}')
    assert lib.gc([project], now=now) == []


def test_gc_collects_persistent_unused_drafts_without_refilling_scope(tmp_path):
    from editz.assetlib.authoring import AuthoringSession
    from test_authoring import graph, measured, fake_preview
    now = datetime.now(UTC)
    old = (now - timedelta(days=40)).timestamp()
    project = tmp_path / "project"
    lib = library(tmp_path / "library")
    session = AuthoringSession(project / "authoring", lib, scope_id="stable-scope",
                               allowed_kinds={"effect"}, invention="normal",
                               validator=measured, previewer=fake_preview)
    drafts = {name: session.draft(kind="effect", engine="graph", name=name, payload=graph())["draft_id"]
              for name in ("unused", "recent", "pinned", "rejected", "published")}
    session.save(drafts["rejected"])
    session.finalize(drafts["rejected"], {"passed": False, "reason": "broken"})
    session.save(drafts["published"])
    session.finalize(drafts["published"], {"passed": True})
    session.preview(draft_id=drafts["unused"])
    pinned_hash = session.draft_info(drafts["pinned"])["manifest"].content_sha256
    state = json.loads((session.session_dir / "state.json").read_text())
    for file in sorted(session.session_dir.rglob("*"), reverse=True):
        os.utime(file, (old, old))
    os.utime(session.session_dir / "drafts" / drafts["recent"], None)
    reel = project / "reels" / "1"
    reel.mkdir(parents=True)
    (reel / "assets.lock.json").write_text(json.dumps({"assets": {"pinned@1": pinned_hash}}))
    paths = {row["path"] for row in lib.gc([project], now=now)}
    for name in ("unused", "rejected"):
        assert str(session.session_dir / "drafts" / drafts[name]) in paths
    for name in ("recent", "pinned", "published"):
        assert str(session.session_dir / "drafts" / drafts[name]) not in paths
    lib.gc([project], dry_run=False, now=now)
    assert not (session.session_dir / "drafts" / drafts["unused"]).exists()
    assert json.loads((session.session_dir / "state.json").read_text()) == state
    # State and audit survive collection: a replay cannot silently create the
    # same expired draft again and reset its original counters.
    with pytest.raises((ValueError, OSError)):
        session.draft(kind="effect", engine="graph", name="unused", payload=graph())


def test_gc_skips_busy_pending_and_queued_persistent_sessions(tmp_path):
    from editz.assetlib.authoring import AuthoringSession
    from test_authoring import graph, measured
    now = datetime.now(UTC)
    old = (now - timedelta(days=40)).timestamp()
    project = tmp_path / "project"
    lib = library(tmp_path / "library")
    session = AuthoringSession(project / "authoring", lib, scope_id="scope",
                               allowed_kinds={"effect"}, invention="normal", validator=measured)
    made = session.draft(kind="effect", engine="graph", name="unused", payload=graph())
    for file in session.session_dir.rglob("*"):
        os.utime(file, (old, old))
    with session._locked():
        assert lib.gc([project], now=now) == []
    session.save(made["draft_id"])
    for file in session.session_dir.rglob("*"):
        os.utime(file, (old, old))
    assert lib.gc([project], now=now) == []
    (project / "interactive").mkdir()
    (project / "interactive" / "pending.json").write_text('{"kind":"agent"}')
    assert lib.gc([project], now=now) == []


def test_gc_discards_old_preview_cache_but_preserves_its_charge(tmp_path):
    from editz.assetlib.authoring import AuthoringSession
    from test_authoring import graph, fake_preview
    now = datetime.now(UTC)
    old = (now - timedelta(days=40)).timestamp()
    project = tmp_path / "project"
    lib = library(tmp_path / "library")
    session = AuthoringSession(project / "authoring", lib, scope_id="scope",
                               allowed_kinds={"effect"}, invention="normal", previewer=fake_preview)
    made = session.draft(kind="effect", engine="graph", name="unused", payload=graph())
    session.preview(draft_id=made["draft_id"])
    state = json.loads((session.session_dir / "state.json").read_text())
    for file in session.session_dir.rglob("*"):
        os.utime(file, (old, old))
    planned = lib.gc([project], now=now)
    assert any(row["reason"] == "unused authoring preview" for row in planned)
    lib.gc([project], dry_run=False, now=now)
    assert list((session.session_dir / "previews").iterdir()) == []
    assert json.loads((session.session_dir / "state.json").read_text())["previews"] == state["previews"]
