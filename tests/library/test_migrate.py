"""Migration preserves legacy bytes and renders; fake validators only isolate adapter tests."""
import json
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest

from editz.assetlib.store import Library
from editz.library import load_entry, publish
from editz.looks import Finish, Look, look_seed
from editz.lut import identity_grid


def checked(manifest, payload, workdir, *, qa=None):
    """Tests inject measured reports; production must use fx.validation.validate_asset."""
    return {"content_sha256": manifest.content_sha256, "passed": True,
            "gates": {f"G{i}": {"passed": True} for i in range(11)}, "flags": []}


def legacy_look(root, name="warm-film", offset=0.0):
    look = Look(name=name, finish=Finish(grain=10, vignette=.1), tags=["warm"], note="Legacy tone",
                created_at=datetime(2026, 10, 18, tzinfo=UTC))
    table = np.clip(identity_grid(5).reshape(5, 5, 5, 3) + offset, 0, 1)
    return publish(root, look, table, "null")


def graphic(root, name="custom-panel"):
    root.mkdir(exist_ok=True)
    spec = {"version": 1, "name": name, "description": "Test panel", "width": 320, "height": 100,
            "anchor": "bottom", "params": {"opacity": {"type": "number", "default": .75,
                                                      "minimum": 0, "maximum": 1}}}
    raw = (json.dumps(spec, indent=2) + "\n").encode()
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="320" height="100"><rect width="320" height="100" fill="#ffffff" opacity="{{opacity}}"/></svg>\n'
    (root / f"{name}.json").write_bytes(raw)
    (root / f"{name}.svg").write_bytes(svg)
    return raw, svg


def test_look_migration_preserves_bytes_metadata_seed_and_source(tmp_path):
    from editz.assetlib.migrate import migrate, resolved_look
    legacy = tmp_path / "luts"
    old = legacy_look(legacy)
    snapshot = {p.name: p.read_bytes() for p in legacy.iterdir()}
    lib = Library(tmp_path / "new")
    report = migrate(lib, legacy, validator=checked)
    assert not report.broken and len(report.assets) == 1
    asset = lib.get(report.aliases["look:warm-film"])
    assert asset.manifest.provenance.origin == "migrated"
    assert asset.payload()["look.cube"] == snapshot["warm-film.cube"]
    assert asset.payload()["legacy-entry.json"] == snapshot["warm-film.json"]
    resolved = resolved_look(asset)
    assert resolved.entry == old and resolved.seed_name == old.look.name
    assert resolved.cube.read_bytes() == snapshot["warm-film.cube"]
    assert look_seed(resolved.seed_name, salt="trip/reel-1") == look_seed("warm-film", salt="trip/reel-1")
    assert load_entry(legacy, "warm-film") == old
    assert {p.name: p.read_bytes() for p in legacy.iterdir()} == snapshot


def test_rerun_reuses_identical_asset_without_rerender(tmp_path):
    from editz.assetlib.migrate import migrate
    legacy = tmp_path / "luts"
    legacy_look(legacy)
    lib = Library(tmp_path / "new")
    first = migrate(lib, legacy, validator=checked)

    def no_render(*args, **kwargs):
        raise AssertionError("unchanged migrated content should not be rendered twice")

    again = migrate(lib, legacy, validator=no_render)
    assert again.aliases == first.aliases and again.reused == 1 and not again.broken
    assert len(lib.list()) == 1


def test_graphic_v1_and_alias_adapter_preserve_bytes_and_defaults(tmp_path):
    from editz.assetlib.migrate import migrate, augment_graphics, load_graphics
    from editz.graphics import load_library
    root = tmp_path / "graphics"
    raw, svg = graphic(root)
    lib = Library(tmp_path / "new")
    report = migrate(lib, graphics_dir=root, validator=checked)
    assert not report.broken
    ref = report.aliases["graphic:custom-panel"]
    asset = lib.get(ref)
    assert asset.payload() == {"template.json": raw, "template.svg": svg}
    old = load_library(root)
    combined = augment_graphics(old, {ref: asset})
    assert ref not in old.templates
    assert combined.get(ref).spec == old.get("custom-panel").spec
    assert combined.get(ref).sha256 == old.get("custom-panel").sha256
    assert combined.get(ref).svg == old.get("custom-panel").svg
    assert combined.get(ref).spec.params["opacity"].default == .75
    assert load_graphics(root, {ref: asset}).get(ref).spec.version == 1


@pytest.mark.parametrize("name", ["dissolve", "a" * 64])
def test_names_are_safe_and_deterministic_without_changing_seed(tmp_path, name):
    from editz.assetlib.migrate import migrate, resolved_look
    root = tmp_path / "luts"
    legacy_look(root, name)
    lib = Library(tmp_path / "new")
    first = migrate(lib, root, validator=checked)
    second = migrate(lib, root, validator=checked)
    assert not first.broken and first.aliases == second.aliases
    asset = lib.get(first.aliases[f"look:{name}"])
    assert len(asset.manifest.name) <= 48 and asset.manifest.name != name
    assert resolved_look(asset).seed_name == name


def test_failed_validation_and_missing_g10_never_publish(tmp_path):
    from editz.assetlib.migrate import migrate
    legacy = tmp_path / "luts"
    legacy_look(legacy)
    lib = Library(tmp_path / "new")

    def no_qa(*args, **kwargs):
        report = checked(*args, **kwargs)
        report["gates"].pop("G10")
        return report

    report = migrate(lib, legacy, validator=no_qa)
    assert report.broken and not report.assets and not lib.list()
    assert (legacy / "warm-film.cube").is_file()


def test_source_symlinks_and_bad_cube_reported_without_following(tmp_path):
    from editz.assetlib.migrate import migrate
    root = tmp_path / "luts"
    legacy_look(root)
    (root / "warm-film.cube").write_bytes(b"tampered")
    outside = tmp_path / "outside"
    outside.write_text("private")
    (root / "evil.json").symlink_to(outside)
    report = migrate(Library(tmp_path / "new"), root, validator=checked)
    assert len(report.broken) == 2 and not report.assets
    assert outside.read_text() == "private"


def test_duplicate_look_proposal_checks_lut_and_finish(tmp_path):
    from editz.assetlib.migrate import migrate, find_duplicate_look
    root = tmp_path / "luts"
    legacy_look(root)
    lib = Library(tmp_path / "new")
    migrated = migrate(lib, root, validator=checked)
    table = np.clip(identity_grid(5).reshape(5, 5, 5, 3) + .5 / 255, 0, 1)
    hit = find_duplicate_look(lib, table, Finish(grain=10, vignette=.1), 1.0)
    assert hit and hit[0].ref == migrated.aliases["look:warm-film"] and hit[1] < 1
    assert find_duplicate_look(lib, table, Finish(grain=30), 1.0) is None
    assert find_duplicate_look(lib, table, Finish(grain=10, vignette=.1), .01) is None


def test_validator_preview_artifacts_are_copied_before_temp_cleanup(tmp_path):
    from editz.assetlib.migrate import migrate
    root = tmp_path / "luts"
    legacy_look(root)

    def with_previews(manifest, payload, workdir, *, qa=None):
        report = checked(manifest, payload, workdir, qa=qa)
        workdir.mkdir(parents=True, exist_ok=True)
        paths = {}
        for key, name in [("video", "clip.mp4"), ("still", "still.png"), ("sheet", "sheet.png")]:
            path = workdir / name
            path.write_bytes(name.encode())
            paths[key] = str(path)
        report["preview"] = paths
        return report

    report = migrate(Library(tmp_path / "new"), root, validator=with_previews)
    assert not report.broken
    asset = report.assets[0]
    assert (asset.path / "previews" / "sheet.png").read_bytes() == b"sheet.png"
    assert (asset.path / "previews" / "clip.mp4").read_bytes() == b"clip.mp4"


def test_qa_callable_is_forwarded_and_pending_verdict_is_explained(tmp_path):
    from editz.assetlib.migrate import migrate
    root = tmp_path / "luts"
    legacy_look(root)
    qa = object()

    def pending(manifest, payload, workdir, *, qa=None):
        assert qa is sentinel
        result = checked(manifest, payload, workdir)
        result["gates"]["G10"] = {"passed": False, "reason": "visual QA pending"}
        result["passed"] = False
        return result

    sentinel = qa
    report = migrate(Library(tmp_path / "new"), root, validator=pending, qa=qa)
    assert len(report.broken) == 1 and "G10" in report.broken[0] and "pending" in report.broken[0]


def test_changed_source_creates_new_version_and_collision_keeps_seed(tmp_path):
    from editz.assetlib.migrate import migrate, resolved_look
    from test_store import sample
    root = tmp_path / "luts"
    legacy_look(root)
    lib = Library(tmp_path / "new")
    occupied = lib.publish(*sample(name="warm-film"))
    first = migrate(lib, root, validator=checked).assets[0]
    assert first.manifest.name != occupied.manifest.name
    old = load_entry(root, "warm-film")
    table = np.clip(identity_grid(5).reshape(5, 5, 5, 3) + .02, 0, 1)
    publish(root, old.look, table, old.filter, replace=True)
    second = migrate(lib, root, validator=checked).assets[0]
    assert first.manifest.name == second.manifest.name and second.manifest.version == 2
    assert resolved_look(second).seed_name == "warm-film"


def test_two_long_names_with_same_prefix_do_not_collide(tmp_path):
    from editz.assetlib.migrate import migrate
    root = tmp_path / "luts"
    legacy_look(root, "a" * 63 + "b")
    legacy_look(root, "a" * 63 + "c")
    report = migrate(Library(tmp_path / "new"), root, validator=checked)
    assert not report.broken and len(set(report.aliases.values())) == 2


def test_graphic_alias_must_identify_its_asset(tmp_path):
    from editz.assetlib.migrate import migrate, augment_graphics
    from editz.graphics import load_library
    root = tmp_path / "graphics"
    graphic(root)
    asset = migrate(Library(tmp_path / "new"), graphics_dir=root, validator=checked).assets[0]
    with pytest.raises(ValueError, match="alias|reference"):
        augment_graphics(load_library(None), {"wrong-name@1": asset})
