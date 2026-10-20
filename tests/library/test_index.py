"""Rebuildable SQL FTS search and deterministic ranking."""
import json

import pytest

from test_store import library, sample


def test_search_filters_rank_ties_and_rebuilds_after_reviews(tmp_path):
    lib = library(tmp_path / "lib")
    a = lib.publish(*sample(name="alpha"))
    b = lib.publish(*sample(name="beta"))
    assert [row["ref"] for row in lib.search()] == [a.ref, b.ref]
    lib.review(b.ref, "favourite")
    assert [row["ref"] for row in lib.search()] == [b.ref, a.ref]
    assert [row["ref"] for row in lib.search(favourites_only=True)] == [b.ref]
    assert lib.search(kind="look") == []
    lib.review(a.ref, "reject")
    assert [row["ref"] for row in lib.search()] == [b.ref]
    (lib.root / "index.sqlite").unlink()
    assert [row["ref"] for row in lib.search(text="beta")] == [b.ref]


def test_hostile_fts_queries_are_data_and_limits_are_bounded(tmp_path):
    lib = library(tmp_path / "lib")
    asset = lib.publish(*sample())
    for query in ['" OR *', "' UNION SELECT * FROM assets--", "NEAR(hello)", "["]:
        assert isinstance(lib.search(text=query), list)
    assert lib.get(asset.ref).ref == asset.ref
    with pytest.raises(ValueError):
        lib.search(limit=31)


def test_qa_skip_has_lower_rank_and_unavailable_tier_two_excluded(tmp_path):
    lib = library(tmp_path / "lib")
    skipped = sample(name="alpha")
    skipped[2]["gates"]["G10"] = {"passed": True, "skipped": "budget"}
    skipped[2]["flags"] = ["qa-skipped"]
    a = lib.publish(*skipped)
    b = lib.publish(*sample(name="beta"))
    assert [row["ref"] for row in lib.search()] == [b.ref, a.ref]


def test_search_score_matches_formula_and_approved_uses_are_idempotent(tmp_path):
    import math
    lib = library(tmp_path / "lib")
    asset = lib.publish(*sample())
    lib.review(asset.ref, "keep")
    lib.record_use(asset.ref, "trip:reel1:export1")
    lib.record_use(asset.ref, "trip:reel1:export1")
    lib.record_use(asset.ref, "trip:reel1:export2")
    row = lib.search(tags=["calm"])[0]
    assert row["uses"] == 2
    assert row["score"] == pytest.approx(1 + 2 + 0.5 * math.log1p(2) + 0.5 - 1)


def test_overlay_search_obeys_pins_and_not_local_unpinned_shadow(tmp_path):
    global_lib = library(tmp_path / "global")
    first = global_lib.publish(*sample())
    local_lib = library(tmp_path / "local")
    second = local_lib.publish(*sample(value=2))
    lib = library(global_lib.root, overlay=local_lib.root)
    assert [row["ref"] for row in lib.search()] == [first.ref]
    (local_lib.root / "pins.json").write_text(json.dumps({"test-effect": second.ref}))
    assert [row["ref"] for row in lib.search()] == [second.ref]


def test_approved_global_usage_is_shared_between_project_overlays(tmp_path):
    shared = library(tmp_path / "global")
    asset = shared.publish(*sample())
    first = library(shared.root, overlay=tmp_path / "project-a")
    second = library(shared.root, overlay=tmp_path / "project-b")
    assert second.search()[0]["uses"] == 0
    first.record_use(asset.ref, "project-a:reel1:approved")
    assert second.search()[0]["uses"] == 1
    second.record_use(asset.ref, "project-a:reel1:approved")
    assert shared.search()[0]["uses"] == 1
    local = first.publish(*sample(name="local-effect"))
    first.record_use(local.ref, "project-a:reel1:approved")
    assert next(row for row in first.search() if row["ref"] == local.ref)["uses"] == 1
    assert local.ref not in {row["ref"] for row in second.search()}
    assert "local-effect" not in (shared.root / "uses.jsonl").read_text()


def test_approved_use_size_cap_keeps_owner_library_readable(tmp_path):
    shared = library(tmp_path / "global")
    asset = shared.publish(*sample())
    overlay = library(shared.root, overlay=tmp_path / "project")
    before = sum(p.stat().st_size for p in shared.root.rglob("*") if p.is_file())
    overlay.max_bytes = before + 1
    with pytest.raises(ValueError, match="size cap"):
        overlay.record_use(asset.ref, "project:reel1:approved")
    assert overlay.get(asset.ref).ref == asset.ref
    assert not (shared.root / "uses.jsonl").exists()
    assert not (overlay.overlay / "uses.jsonl").exists()


def test_unavailable_tier_two_filtered_in_sql(tmp_path):
    from editz.assetlib.canonical import content_sha256
    lib = library(tmp_path / "lib")
    manifest, payload, validation = sample()
    manifest = manifest.model_copy(update={"tier": 2, "engine": "python"})
    digest = content_sha256(manifest, payload)
    manifest = manifest.model_copy(update={"content_sha256": digest})
    validation["content_sha256"] = digest
    asset = lib.publish(manifest, payload, validation)
    assert asset.status == "unavailable"
    assert lib.search(tier=2) == []
    assert lib.list(include_unavailable=True)[0].ref == asset.ref


def test_index_tampering_does_not_change_authoritative_availability(tmp_path):
    import sqlite3
    lib = library(tmp_path / "lib")
    asset = lib.publish(*sample())
    lib.review(asset.ref, "reject")
    assert lib.search() == []
    with sqlite3.connect(lib.root / "index.sqlite") as connection:
        connection.execute("UPDATE assets SET status='favourite'")
        connection.commit()
    assert lib.search() == []


def test_search_cache_obeys_library_size_cap_and_cleans_failed_build(tmp_path):
    generous = library(tmp_path / "measure")
    generous.publish(*sample())
    actual = sum(p.stat().st_size for p in generous.root.rglob("*") if p.is_file())
    bounded = library(tmp_path / "bounded", max_bytes=actual + 100)
    asset = bounded.publish(*sample())
    with pytest.raises(ValueError, match="size cap"):
        bounded.search()
    assert bounded.get(asset.ref).ref == asset.ref
    assert not list(bounded.root.glob(".index-*.sqlite"))
