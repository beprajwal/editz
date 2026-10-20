"""Pinned dependencies and explicit project shadowing."""
import json

import pytest

from test_store import library, sample


def test_dependency_kind_pinning_and_transitive_rejection(tmp_path):
    lib = library(tmp_path / "lib")
    filt = lib.publish(*sample(name="base-filter", kind="filter"))
    # Gate hash is computed over pinned dependency content, never silently re-used after pinning.
    effect = lib.publish(*sample(requires=[filt.ref]))
    recipe = lib.publish(*sample(name="recipe", kind="recipe", requires=[effect.ref]))
    assert effect.manifest.requires == [filt.ref]
    lib.review(filt.ref, "reject")
    assert lib.inspect(effect.ref).status == "blocked-by"
    assert lib.inspect(recipe.ref).status == "blocked-by"
    with pytest.raises(ValueError, match="blocked"):
        lib.get(recipe.ref)
    assert not lib.search()


def test_unpinned_dependency_requires_new_validation(tmp_path):
    lib = library(tmp_path / "lib")
    lib.publish(*sample(name="base-filter", kind="filter"))
    with pytest.raises(ValueError, match="pin|hash|validation"):
        lib.publish(*sample(requires=["base-filter@1"]))


def test_invalid_dependency_kinds_and_missing_refs(tmp_path):
    lib = library(tmp_path / "lib")
    effect = lib.publish(*sample())
    with pytest.raises(ValueError, match="depend|kind"):
        lib.publish(*sample(name="bad", kind="filter", requires=[effect.ref]))
    with pytest.raises(ValueError, match="missing|unknown|found"):
        lib.publish(*sample(name="bad", requires=["missing@1#" + "a" * 64]))


def test_global_names_cannot_be_ambiguous_across_kinds(tmp_path):
    lib = library(tmp_path / "lib")
    lib.publish(*sample())
    with pytest.raises(ValueError, match="ambig|kind|name"):
        lib.publish(*sample(kind="filter"))


def test_overlay_only_shadows_with_explicit_pin_and_local_review(tmp_path):
    global_lib = library(tmp_path / "global")
    global_asset = global_lib.publish(*sample())
    local_lib = library(tmp_path / "overlay")
    local_asset = local_lib.publish(*sample(value=2))
    combined = library(global_lib.root, overlay=local_lib.root)
    assert combined.get("test-effect@1").ref == global_asset.ref
    (local_lib.root / "pins.json").write_text(json.dumps({"test-effect": local_asset.ref}))
    assert combined.get("test-effect@1").ref == local_asset.ref
    combined.review(local_asset.ref, "reject")
    assert combined.inspect(local_asset.ref).status == "rejected"
    assert global_lib.get(global_asset.ref).status == "unreviewed"


def test_pinning_helper_runs_before_content_hash_and_validation(tmp_path):
    from editz.assetlib.canonical import content_sha256
    lib = library(tmp_path / "lib")
    filt = lib.publish(*sample(name="base-filter", kind="filter"))
    manifest, payload, report = sample(requires=["base-filter@1"])
    manifest = lib.pin_dependencies(manifest)
    assert manifest.requires == [filt.ref]
    digest = content_sha256(manifest, payload)
    manifest = manifest.model_copy(update={"content_sha256": digest})
    report["content_sha256"] = digest
    assert lib.publish(manifest, payload, report).manifest.requires == [filt.ref]


def test_overlay_cannot_restore_a_globally_rejected_asset_with_local_favourite(tmp_path):
    global_lib = library(tmp_path / "global")
    asset = global_lib.publish(*sample())
    global_lib.review(asset.ref, "reject")
    combined = library(global_lib.root, overlay=tmp_path / "overlay")
    combined.review(asset.ref, "favourite")
    assert combined.search() == []
    with pytest.raises(ValueError, match="rejected"):
        combined.get(asset.ref)


@pytest.mark.parametrize("different_version", [False, True])
def test_global_rejection_blocks_overlay_duplicate_and_its_dependents(tmp_path, different_version):
    shared = library(tmp_path / "shared")
    source = shared.publish(*sample(name="shared-filter", kind="filter"))
    combined = library(shared.root, overlay=tmp_path / "project" / "library")
    if different_version:
        combined.publish(*sample(name="shared-filter", kind="filter", value=2))
    duplicate = combined.publish(*sample(name="shared-filter", kind="filter"))
    parent = combined.publish(*sample(requires=[duplicate.ref]))
    (combined.overlay / "pins.json").write_text(json.dumps({"shared-filter": duplicate.ref}))
    shared.review(source.ref, "reject")
    combined.review(duplicate.ref, "favourite")
    with pytest.raises(ValueError, match="rejected"):
        combined.get(duplicate.ref, allow_deleted=True)
    assert combined.inspect(parent.ref).status == "blocked-by"
    assert duplicate.ref not in {row["ref"] for row in combined.search()}
    shared.review(source.ref, "keep")
    assert combined.get(duplicate.ref).status == "favourite"
    assert combined.get(parent.ref).status == "unreviewed"


def test_global_name_rejection_covers_distinct_overlay_versions(tmp_path):
    shared = library(tmp_path / "shared")
    source = shared.publish(*sample())
    combined = library(shared.root, overlay=tmp_path / "project" / "library")
    first = combined.publish(*sample(value=2))
    shared.review(source.ref, "reject", all_versions=True)
    second = combined.publish(*sample(value=3))
    for asset in (first, second):
        combined.review(asset.ref, "favourite")
        with pytest.raises(ValueError, match="rejected"):
            combined.get(asset.ref)
    assert combined.search() == []


def test_global_rejection_audit_blocks_duplicate_after_shared_gc(tmp_path):
    from datetime import UTC, datetime, timedelta
    shared = library(tmp_path / "shared")
    source = shared.publish(*sample())
    combined = library(shared.root, overlay=tmp_path / "project" / "library")
    duplicate = combined.publish(*sample())
    shared.review(source.ref, "reject")
    shared.gc([], dry_run=False, now=datetime.now(UTC) + timedelta(days=31))
    assert not source.path.exists()
    with pytest.raises(ValueError, match="rejected"):
        combined.get(duplicate.ref)


def test_global_review_applies_to_readonly_library_layer(tmp_path):
    packaged = library(tmp_path / "packaged")
    asset = packaged.publish(*sample())
    combined = library(tmp_path / "shared", builtin_root=packaged.root)
    combined.review(asset.ref, "reject")
    with pytest.raises(ValueError, match="rejected"):
        combined.get(asset.ref)
    assert packaged.get(asset.ref).status == "unreviewed"


def test_missing_dependency_becomes_blocked_after_dependency_gc(tmp_path):
    lib = library(tmp_path / "lib")
    filt = lib.publish(*sample(name="base-filter", kind="filter"))
    effect = lib.publish(*sample(requires=[filt.ref]))
    lib.rm(filt.ref)
    assert lib.inspect(effect.ref).status == "blocked-by"
    assert not lib.search()
