""".editzpack export/import (#111): guards (zip-slip, symlinks, size, ratio, entries), re-hash, local
re-validation, unreviewed imports, --allow-tier2/--allow-roles/--with-reviews."""
import io
import json
import shutil
import stat
import zipfile
from pathlib import Path

import pytest

from editz.agents import roles
from editz.assetlib import packs
from editz.assetlib.models import Provenance
from editz.assetlib.packs import PackError, export_pack, import_pack, read_pack
from editz.assetlib.roles import RoleSpec
from editz.assetlib.store import Library
from editz.config import Config
from tests.library.test_store import sample

ROLE = {"slug": "pack-critic", "title": "Pack Critic", "what": "notes things", "hook": "before-qa",
        "inputs": ["plan"], "tools": ["check_plan"], "output": "notes"}


def ok_validator(manifest, payload, workdir):
    return {"content_sha256": manifest.content_sha256, "passed": True, "flags": [],
            "gates": {f"G{i}": {"passed": True} for i in range(11)}}


def source(tmp_path) -> Library:
    lib = Library(tmp_path / "src")
    for value, name in ((1, "kept-one"), (2, "fav-one"), (3, "new-one")):
        lib.publish(*sample(name=name, value=value))
    lib.review("kept-one@1", "keep")
    lib.review("fav-one@1", "fav")
    asset, _ = roles.publish(lib, RoleSpec.model_validate(ROLE), "Write one note.\n", Provenance(origin="user"))
    lib.review(asset.ref, "fav")
    return lib


def test_round_trip_imports_as_unreviewed_and_re_validates(tmp_path):
    lib = source(tmp_path)
    out = export_pack(lib, tmp_path / "a.editzpack")
    assert out["objects"] == 3  # favourite + kept: the effects and the role; never the unreviewed one
    names = zipfile.ZipFile(tmp_path / "a.editzpack").namelist()
    assert "pack.json" in names and not any("previews" in n or "validation.json" in n for n in names)
    seen = []
    dest = Library(tmp_path / "dst")

    def validator(m, p, w):
        seen.append(m.name)
        return ok_validator(m, p, w)
    result = import_pack(dest, tmp_path / "a.editzpack", validator=validator)
    assert sorted(r["name"] for r in result["imported"]) == ["fav-one", "kept-one"]
    assert any("roles need --allow-roles" in s for s in result["skipped"])
    assert sorted(seen) == ["fav-one", "kept-one"]
    for asset in dest.list(status="all"):
        assert asset.status == "unreviewed" and asset.manifest.provenance.origin == "imported"
        assert asset.manifest.provenance.imported_from == out["sha256"] and "imported" in asset.flags
    again = export_pack(lib, tmp_path / "b.editzpack")
    assert again["sha256"] == out["sha256"]  # same assets, same bytes


def test_roles_need_the_flag_and_are_validated_for_real(tmp_path):
    lib = source(tmp_path)
    export_pack(lib, tmp_path / "a.editzpack", kinds=["role"], with_reviews=True)
    dest = Library(tmp_path / "dst")
    result = import_pack(dest, tmp_path / "a.editzpack", validator=packs.default_validator(Config()),
                         allow_roles=True, with_reviews=True)
    [row] = result["imported"]
    assert row["kind"] == "role" and row["status"] == "unreviewed"
    assert "not applied" in result["reviews"][0]  # favourite never applies to a role
    assert roles.load(dest, row["ref"]).spec.slug == "pack-critic"


def test_with_reviews_applies_states_to_tier1(tmp_path):
    lib = source(tmp_path)
    export_pack(lib, tmp_path / "a.editzpack", kinds=["effect"], with_reviews=True)
    dest = Library(tmp_path / "dst")
    import_pack(dest, tmp_path / "a.editzpack", validator=ok_validator, with_reviews=True)
    assert {a.manifest.name: a.status for a in dest.list(status="all")} == {"fav-one": "favourite",
                                                                         "kept-one": "kept"}
    other = Library(tmp_path / "plain")
    import_pack(other, tmp_path / "a.editzpack", validator=ok_validator)  # no flag: no review states
    assert {a.status for a in other.list(status="all")} == {"unreviewed"}


def test_failed_local_validation_is_reported_and_not_published(tmp_path):
    lib = source(tmp_path)
    export_pack(lib, tmp_path / "a.editzpack", kinds=["effect"])
    dest = Library(tmp_path / "dst")
    bad = lambda m, p, w: {**ok_validator(m, p, w), "passed": False,  # noqa: E731
                           "gates": {**ok_validator(m, p, w)["gates"], "G3": {"passed": False}}}
    result = import_pack(dest, tmp_path / "a.editzpack", validator=bad)
    assert len(result["failed"]) == 2 and "G3" in result["failed"][0] and dest.list(status="all") == []


def test_dry_run_publishes_nothing(tmp_path):
    lib = source(tmp_path)
    export_pack(lib, tmp_path / "a.editzpack", kinds=["effect"])
    dest = Library(tmp_path / "dst")
    result = import_pack(dest, tmp_path / "a.editzpack", validator=ok_validator, dry_run=True)
    assert len(result["imported"]) == 2 and dest.list(status="all") == []


# ---- hostile packs -----------------------------------------------------------------------------------------------


def rebuild(src: Path, dst: Path, edit) -> Path:
    """Copy a pack, letting edit(name, data) return (name, data) or a list of extra (ZipInfo|name, data)."""
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            for name, data in edit(info.filename, zin.read(info)):
                zout.writestr(name, data)
    return dst


@pytest.fixture
def good(tmp_path) -> Path:
    export_pack(source(tmp_path), tmp_path / "good.editzpack", kinds=["effect"])
    return tmp_path / "good.editzpack"


@pytest.mark.parametrize("name", ["../evil.json", "/abs/evil.json", "objects/../../x", "objects\\effect\\x",
                                  "C:/x", "objects/effect/kept-one/1-000000000000/previews/still.png",
                                  "objects/effect/kept-one/1-000000000000/validation.json", "run.sh"])
def test_unsafe_or_unexpected_names_are_refused(tmp_path, good, name):
    bad = rebuild(good, tmp_path / "bad.editzpack",
                  lambda n, d: [(n, d)] + ([(name, b"x")] if n == "pack.json" else []))
    with pytest.raises(PackError):
        read_pack(bad)


def test_symlinks_are_refused(tmp_path, good):
    def edit(n, d):
        if n != "pack.json":
            return [(n, d)]
        link = zipfile.ZipInfo("objects/effect/kept-one/1-abcdefabcdef/payload/x")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        return [(n, d), (link, b"/etc/passwd")]
    with pytest.raises(PackError, match="symlink"):
        read_pack(rebuild(good, tmp_path / "bad.editzpack", edit))


def test_a_tampered_payload_fails_the_hash(tmp_path, good):
    bad = rebuild(good, tmp_path / "bad.editzpack",
                  lambda n, d: [(n, b'{"value": 99}' if n.endswith("graph.json") else d)])
    with pytest.raises(PackError, match="hash"):
        import_pack(Library(tmp_path / "dst"), bad, validator=ok_validator)
    assert Library(tmp_path / "dst").list(status="all") == []


def test_zip_bombs_entry_and_size_caps(tmp_path, good, monkeypatch):
    bomb = rebuild(good, tmp_path / "bomb.editzpack", lambda n, d: [
        (n, d)] + ([("objects/effect/kept-one/1-abcdefabcdef/payload/zero.bin", b"\0" * (8 * 1024 * 1024))]
                   if n == "pack.json" else []))
    with pytest.raises(PackError, match="100:1"):
        read_pack(bomb)
    monkeypatch.setattr(packs, "MAX_ENTRIES", 2)
    with pytest.raises(PackError, match="entries"):
        read_pack(good)
    monkeypatch.setattr(packs, "MAX_ENTRIES", 5000)
    monkeypatch.setattr(packs, "MAX_TOTAL", 100)
    with pytest.raises(PackError):
        read_pack(good)


def test_unlisted_objects_and_bad_manifests(tmp_path, good):
    def unlist(n, d):
        if n == "pack.json":
            meta = json.loads(d)
            meta["objects"] = meta["objects"][:1]
            d = json.dumps(meta).encode()
        return [(n, d)]
    with pytest.raises(PackError, match="not listed"):
        read_pack(rebuild(good, tmp_path / "a.editzpack", unlist))
    with pytest.raises(PackError):
        read_pack(rebuild(good, tmp_path / "b.editzpack",
                          lambda n, d: [(n, b"{}" if n.endswith("manifest.json") else d)]))
    (tmp_path / "c.editzpack").write_bytes(b"not a zip")
    with pytest.raises(PackError, match="not a zip"):
        read_pack(tmp_path / "c.editzpack")


def test_tier2_needs_its_flag(tmp_path):
    lib = Library(tmp_path / "src")
    manifest, payload, validation = sample(name="py-one")
    raw = manifest.model_dump(mode="json")
    raw.update(tier=2, engine="python")
    from editz.assetlib.canonical import content_sha256
    from editz.assetlib.models import Manifest
    m2 = Manifest.model_validate_json(json.dumps(raw))
    m2 = m2.model_copy(update={"content_sha256": content_sha256(m2, payload)})
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        base = f"objects/effect/py-one/1-{m2.content_sha256[:12]}"
        z.writestr(f"{base}/manifest.json", m2.model_dump_json())
        z.writestr(f"{base}/payload/graph.json", payload["graph.json"])
        z.writestr("pack.json", json.dumps({"editzpack": 1, "objects": [
            {"kind": "effect", "name": "py-one", "content_sha256": m2.content_sha256}]}))
    (tmp_path / "t2.editzpack").write_bytes(buf.getvalue())
    result = import_pack(lib, tmp_path / "t2.editzpack", validator=ok_validator)
    assert "--allow-tier2" in result["skipped"][0]
    result = import_pack(lib, tmp_path / "t2.editzpack", validator=ok_validator, allow_tier2=True)
    assert "unavailable" in result["skipped"][0]  # no sandbox: never imported, never run on the host
    del validation


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="real ffmpeg required")
def test_a_real_effect_is_re_rendered_on_import(tmp_path):
    from editz.fx.render import ValidationConfig
    from tests.gates.test_validation import asset

    manifest, payload = asset()
    src = Library(tmp_path / "src")
    src.publish(manifest, payload, ok_validator(manifest, payload, None))
    src.review(f"{manifest.name}@1", "keep")
    export_pack(src, tmp_path / "a.editzpack")
    tiny = ValidationConfig(width=64, height=96, fps=6, duration=1, transition_frames=6,
                            cost={"effect_ms": 1e6, "filter_ms": 1e6, "transition_ms": 1e6})
    dest = Library(tmp_path / "dst")
    result = import_pack(dest, tmp_path / "a.editzpack", validator=packs.default_validator(Config(), tiny))
    assert result["failed"] == [] and len(result["imported"]) == 1
    asset_ = dest.get(result["imported"][0]["ref"])
    assert asset_.validation["gates"]["G1"]["passed"] and asset_.validation["gates"]["G10"]["status"] == "not-run"
    assert (asset_.path / "previews" / "sheet.png").is_file()


def test_cli_export_and_import(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from editz.cli import app

    source(tmp_path)
    monkeypatch.setenv("EDITZ_LIBRARY", str(tmp_path / "src"))
    r = CliRunner().invoke(app, ["library", "export", "--kind", "role", "-o", str(tmp_path / "r.editzpack")])
    assert r.exit_code == 0 and "1 asset(s)" in r.output
    monkeypatch.setenv("EDITZ_LIBRARY", str(tmp_path / "dst"))
    r = CliRunner().invoke(app, ["library", "import", str(tmp_path / "r.editzpack")])
    assert r.exit_code == 0 and "roles need --allow-roles" in r.output
    r = CliRunner().invoke(app, ["library", "import", str(tmp_path / "r.editzpack"), "--allow-roles", "--json"])
    assert r.exit_code == 0 and json.loads(r.output)["imported"][0]["status"] == "unreviewed"
    (tmp_path / "bad.editzpack").write_bytes(b"nope")
    r = CliRunner().invoke(app, ["library", "import", str(tmp_path / "bad.editzpack")])
    assert r.exit_code != 0 and "not a zip" in r.output
