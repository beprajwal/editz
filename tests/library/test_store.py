"""Immutable library persistence and hostile filesystem cases."""
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest


def sample(name="test-effect", kind="effect", requires=(), value=1):
    from editz.assetlib.models import Manifest
    from editz.assetlib.canonical import content_sha256
    payload = {"graph.json": json.dumps({"value": value}, sort_keys=True).encode()}
    raw = {"schema_version": 1, "kind": kind, "name": name, "version": 1, "tier": 1,
           "engine": "graph" if kind in ("effect", "filter") else "macro" if kind == "recipe" else "format",
           "title": name, "description": "A library test", "tags": ["calm"], "moods": ["calm"],
           "requires": list(requires), "cost": {"cost_class": 1, "est_ms_per_frame_1080": 0.1},
           "content_sha256": "0" * 64, "created": datetime.now(UTC).isoformat(),
           "provenance": {"origin": "user"}}
    manifest = Manifest.model_validate_json(json.dumps(raw))
    digest = content_sha256(manifest, payload)
    manifest = manifest.model_copy(update={"content_sha256": digest})
    validation = {"content_sha256": digest, "passed": True,
                  "gates": {f"G{i}": {"passed": True} for i in range(11)}, "flags": []}
    return manifest, payload, validation


def library(path, **kwargs):
    from editz.assetlib.store import Library
    return Library(path, **kwargs)


def test_publish_is_immutable_idempotent_and_verified(tmp_path):
    lib = library(tmp_path / "lib")
    first = lib.publish(*sample())
    again = lib.publish(*sample())
    assert again.ref == first.ref and first.manifest.version == 1
    second = lib.publish(*sample(value=2))
    assert second.manifest.version == 2
    assert lib.get(first.ref).payload() == {"graph.json": b'{"value": 1}'}
    assert len(lib.list()) == 2
    (first.path / "payload" / "graph.json").write_bytes(b"tampered")
    with pytest.raises(ValueError, match="hash|integrity"):
        lib.get(first.ref)


def test_shared_publication_preserves_explicit_overlay_and_global_version_sequence(tmp_path):
    lib = library(tmp_path / "shared", overlay=tmp_path / "project" / "library")
    local = lib.publish(*sample(value=10))
    first = lib.publish_global(*sample())
    second = lib.publish_global(*sample(value=2))
    assert local.path.is_relative_to(lib.overlay)
    assert first.path.is_relative_to(lib.root) and first.manifest.version == 1
    assert second.path.is_relative_to(lib.root) and second.manifest.version == 2
    assert lib.publish_global(*sample()).ref == first.ref
    (lib.overlay / "pins.json").write_text(json.dumps({"test-effect": local.ref}))
    assert lib.get("test-effect@1").ref == local.ref
    assert library(lib.root).get("test-effect@1").ref == first.ref


@pytest.mark.parametrize("review_scope", ["project", "global"])
def test_shared_publication_rejects_project_only_dependencies_without_writing(tmp_path, review_scope):
    lib = library(tmp_path / "shared", overlay=tmp_path / "project" / "library")
    local = lib.publish(*sample(name="local-filter", kind="filter"))
    with pytest.raises(ValueError, match="globally available dependenc"):
        lib.publish_global(*sample(name="dependent", requires=[local.ref]))
    assert library(lib.root).list() == []
    global_filter = lib.publish_global(*sample(name="shared-filter", kind="filter"))
    asset = lib.publish_global(*sample(name="dependent", requires=[global_filter.ref]))
    assert library(lib.root).get(asset.ref).manifest.requires == [global_filter.ref]
    (lib if review_scope == "project" else library(lib.root)).review(global_filter.ref, "reject")
    with pytest.raises(ValueError, match="reject|dependenc"):
        lib.publish_global(*sample(name="another-dependent", requires=[global_filter.ref]))


@pytest.mark.parametrize("mutation", ["missing", "failed", "hash", "g10", "fake-skip"])
def test_validation_cannot_be_bypassed(tmp_path, mutation):
    manifest, payload, validation = sample()
    if mutation == "missing":
        validation["gates"].pop("G5")
    elif mutation == "failed":
        validation["gates"]["G3"]["passed"] = False
    elif mutation == "hash":
        validation["content_sha256"] = "f" * 64
    elif mutation == "g10":
        validation["gates"].pop("G10")
    else:
        validation["gates"]["G10"] = {"passed": True, "skipped": "other"}
        validation["flags"] = ["qa-skipped"]
    with pytest.raises(ValueError, match="validation|gate|G10"):
        library(tmp_path / "lib").publish(manifest, payload, validation)


def test_budget_skipped_qa_is_explicit(tmp_path):
    manifest, payload, validation = sample()
    validation["gates"]["G10"] = {"passed": True, "skipped": "budget"}
    validation["flags"] = ["qa-skipped"]
    assert "qa-skipped" in library(tmp_path / "lib").publish(manifest, payload, validation).flags


@pytest.mark.parametrize("component", [".lock", "objects", "refs", "reviews.jsonl", "index.sqlite"])
def test_managed_symlinks_are_refused(tmp_path, component):
    root = tmp_path / "lib"
    root.mkdir()
    elsewhere = tmp_path / "outside"
    elsewhere.write_text("leave me alone")
    (root / component).symlink_to(elsewhere)
    with pytest.raises(ValueError, match="symlink|regular|directory"):
        library(root).publish(*sample())
    assert elsewhere.read_text() == "leave me alone"


def test_reserved_name_or_origin_is_not_a_seed_api(tmp_path):
    from editz.assetlib.canonical import content_sha256
    for name, origin in [("dissolve", "user"), ("custom", "builtin")]:
        manifest, payload, validation = sample(name=name)
        manifest = manifest.model_copy(update={"provenance": manifest.provenance.model_copy(update={"origin": origin})})
        with pytest.raises(ValueError, match="reserved|builtin|trusted"):
            library(tmp_path / name).publish(manifest, payload, validation)


def test_reindex_repairs_refs_after_publication_interruption(tmp_path):
    lib = library(tmp_path / "lib")
    first = lib.publish(*sample())
    refs = lib.root / "refs" / "effect" / "test-effect.json"
    refs.unlink()
    lib.reindex()
    assert json.loads(refs.read_text())["latest"] == 1
    assert lib.get(first.ref).ref == first.ref
    assert lib.publish(*sample(value=2)).manifest.version == 2


def test_payload_paths_and_caps_are_checked(tmp_path):
    manifest, payload, validation = sample()
    with pytest.raises(ValueError):
        library(tmp_path / "lib").publish(manifest, {"../escape": b"x"}, validation)
    with pytest.raises(ValueError, match="size|bytes|cap"):
        library(tmp_path / "small", max_bytes=8).publish(manifest, payload, validation)


def _concurrent_publish(root, value, output):
    try:
        asset = library(Path(root)).publish(*sample(value=value))
        output.put((asset.manifest.version, asset.ref))
    except BaseException as exc:
        output.put(("error", repr(exc)))


def test_concurrent_publish_allocates_unique_versions_and_deduplicates(tmp_path):
    import multiprocessing
    ctx = multiprocessing.get_context("fork")
    root = tmp_path / "lib"
    library(root)
    output = ctx.Queue()
    workers = [ctx.Process(target=_concurrent_publish, args=(str(root), value, output))
               for value in [1, 1, 2, 3]]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(10)
        assert worker.exitcode == 0
    rows = [output.get(timeout=2) for _ in workers]
    assert all(version != "error" for version, _ in rows), rows
    assert sorted(set(version for version, _ in rows)) == [1, 2, 3]
    assert len(library(root).list()) == 3


def test_recovery_after_rename_before_ref_update(tmp_path, monkeypatch):
    lib = library(tmp_path / "lib")
    original = lib._repair_refs
    calls = 0

    def crash(root):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("simulated interruption after object commit")
        return original(root)

    monkeypatch.setattr(lib, "_repair_refs", crash)
    with pytest.raises(OSError, match="interruption"):
        lib.publish(*sample())
    reopened = library(lib.root)
    assert len(reopened.list()) == 1
    assert reopened.publish(*sample()).manifest.version == 1
    assert reopened.publish(*sample(value=2)).manifest.version == 2


def test_payload_directory_symlink_and_fifo_refused(tmp_path):
    lib = library(tmp_path / "lib")
    first = lib.publish(*sample())
    external = tmp_path / "outside"
    external.mkdir()
    payload = first.path / "payload"
    (payload / "graph.json").unlink()
    payload.rmdir()
    payload.symlink_to(external, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink|regular|directory"):
        lib.get(first.ref)
    payload.unlink()
    payload.mkdir()
    import os
    os.mkfifo(payload / "graph.json")
    with pytest.raises(ValueError, match="regular"):
        lib.get(first.ref)


def test_corrupt_validation_is_never_offered(tmp_path):
    lib = library(tmp_path / "lib")
    first = lib.publish(*sample())
    path = first.path / "validation.json"
    report = json.loads(path.read_text())
    report["gates"]["G7"]["passed"] = False
    path.write_text(json.dumps(report))
    assert lib.inspect(first.ref).status == "unvalidated"
    assert not lib.search()
    with pytest.raises(ValueError, match="unvalidated"):
        lib.get(first.ref)


def test_republish_deleted_or_rejected_asset_never_revives_it(tmp_path):
    lib = library(tmp_path / "lib")
    first = lib.publish(*sample())
    lib.rm(first.ref)
    assert lib.publish(*sample()).status == "deleted"
    assert not lib.search()


def test_incomplete_staging_object_is_never_visible(tmp_path):
    lib = library(tmp_path / "lib")
    stage = lib.root / ".staging" / "interrupted"
    (stage / "payload").mkdir(parents=True)
    (stage / "payload" / "graph.json").write_bytes(b"not committed")
    assert lib.list() == []
    assert lib.publish(*sample()).manifest.version == 1


def test_saved_handle_rechecks_manifest_and_validation_before_payload_read(tmp_path):
    lib = library(tmp_path / "lib")
    asset = lib.publish(*sample())
    report = json.loads((asset.path / "validation.json").read_text())
    report["gates"]["G0"]["passed"] = False
    (asset.path / "validation.json").write_text(json.dumps(report))
    with pytest.raises(ValueError, match="validation|gate"):
        asset.payload()


def test_size_cap_accounts_for_pretty_manifest_and_refs(tmp_path):
    generous = library(tmp_path / "measurement")
    generous.publish(*sample())
    actual = sum(p.stat().st_size for p in generous.root.rglob("*") if p.is_file())
    bounded = library(tmp_path / "bounded", max_bytes=actual - 1)
    with pytest.raises(ValueError, match="size cap"):
        bounded.publish(*sample())
    assert bounded.list() == []


def measured_filter():
    from editz.assetlib.canonical import content_sha256
    manifest, _, report = sample(kind="filter")
    payload = {"graph.json": json.dumps({
        "engine": "graph", "inputs": 1, "frames": "same",
        "nodes": [{"id": "tone", "filter": "eq", "params": {"brightness": .05}, "in": ["in0"]}],
        "out": "tone",
    }).encode()}
    manifest = manifest.model_copy(update={"content_sha256": content_sha256(manifest, payload)})
    report["content_sha256"] = manifest.content_sha256
    report["gates"]["G9"] = {"passed": True, "samples": [
        {"passed": True, "cost_class": 1, "est_ms_per_frame_1080": 1.,
         "measured_ms_per_frame_1080": measured, "temporal_frames": 1}
        for measured in (18., 35., 22.)
    ]}
    return manifest, payload, report


def test_publication_keeps_maximum_measured_cost_without_mutating_caller(tmp_path):
    manifest, payload, report = measured_filter()
    before = manifest.model_dump_json()
    asset = library(tmp_path / "lib").publish(manifest, payload, report)
    assert asset.manifest.cost.measured_ms_per_frame_1080 == 35.
    stored = json.loads((asset.path / "manifest.json").read_text())
    assert stored["cost"]["measured_ms_per_frame_1080"] == 35.
    assert manifest.model_dump_json() == before
    assert asset.manifest.content_sha256 == manifest.content_sha256


def test_published_measurement_enforces_whole_reel_filter_cap(tmp_path):
    from editz.assetlib.plan import AssetUse
    from editz.assetlib.rendering import compile_program
    from editz.fx.graph import RenderContext
    asset = library(tmp_path / "lib").publish(*measured_filter())
    context = RenderContext(width=1080, height=1920, fps=30., frames=120, kind="filter")
    with pytest.raises(ValueError, match="measured"):
        compile_program(asset, AssetUse(ref=asset.ref), context, ["source"], "out", "review",
                        whole_reel=True)


def test_legacy_cost_is_derived_on_read_without_rewriting_immutable_manifest(tmp_path):
    lib = library(tmp_path / "lib")
    asset = lib.publish(*measured_filter())
    path = asset.path / "manifest.json"
    legacy = json.loads(path.read_text())
    legacy["cost"]["measured_ms_per_frame_1080"] = None
    path.write_text(json.dumps(legacy))
    before = path.read_bytes()
    assert lib.get(asset.ref).manifest.cost.measured_ms_per_frame_1080 == 35.
    assert path.read_bytes() == before


def test_builtin_seed_retains_previews_and_never_revalidates_an_existing_hash(tmp_path, monkeypatch):
    from editz.fx import validation as module
    calls = []
    expected = {"clip.mp4": b"measured native clip", "still.png": b"native still", "sheet.png": b"native sheet"}

    def validate(manifest, payload, workdir):
        calls.append(manifest.name)
        workdir.mkdir(parents=True, exist_ok=True)
        for name, data in expected.items():
            (workdir / name).write_bytes(data)
        return {"content_sha256": manifest.content_sha256, "passed": True,
                "gates": {f"G{i}": {"passed": True} for i in range(11)}, "flags": [],
                "preview": {key: str(workdir / name) for key, name in
                            (("video", "clip.mp4"), ("still", "still.png"), ("sheet", "sheet.png"))}}

    monkeypatch.setattr(module, "validate_asset", validate)
    lib = library(tmp_path / "lib")
    asset = lib.seed_builtin("cut")
    assert {name: (asset.path / "previews" / name).read_bytes() for name in expected} == expected
    assert lib.seed_builtin("cut").ref == asset.ref
    lib.review(asset.ref, "reject")
    assert lib.seed_builtin("cut").status == "rejected"
    assert calls == ["cut"]
