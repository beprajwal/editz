import pytest

from editz.assetlib.builtins import SOUNDS, builtin_asset, get_or_seed
from editz.assetlib.canonical import canonical_json, content_sha256
from editz.assetlib.models import Provenance
from editz.assetlib.store import Library, LibraryError
from editz.fx.sound import preview_sound, validate_sound
from editz.fx.validation import validate_asset

SPEC = {"length": {"param": "len_s"}, "nodes": [{"id": "n", "node": "noise"},
        {"id": "e", "node": "env", "params": {"mode": "exp", "tau": 0.1}, "in": ["n"]}], "out": "e"}


def agent_sound(patch=SPEC, name="tiny-hit"):
    manifest, _ = builtin_asset("hit-snap")
    payload = {"patch.json": canonical_json(patch)}
    manifest = manifest.model_copy(update={"name": name, "provenance": Provenance(origin="agent", agent="crafter")})
    return manifest.model_copy(update={"content_sha256": content_sha256(manifest, payload)}), payload


def test_seeded_sounds_seed_validate_and_preview(tmp_path):
    lib = Library(tmp_path / "lib")
    for name in SOUNDS:
        asset = get_or_seed(lib, f"{name}@1")
        assert asset.manifest.kind == "sound" and asset.manifest.engine == "synth"
        assert asset.status == "unreviewed" and asset.validation["passed"]
        gates = asset.validation["gates"]
        assert gates["G8"]["passed"] and all(s["checks"]["true_peak"] for s in gates["G8"]["samples"])
        assert gates["G7"]["passed"] and gates["G10"]["status"] == "package-baseline"
        assert {p.name for p in (asset.path / "previews").iterdir()} == {"audio.wav", "waveform.png"}
        assert set(asset.payload()) == {"patch.json"}
    assert lib.seed_builtin("whoosh-air").ref == get_or_seed(lib, "whoosh-air@1").ref
    assert [r["ref"].split("#")[0] for r in lib.search(kind="sound", text="riser")][:2] in (
        ["riser-soft@1", "riser-tension@1"], ["riser-tension@1", "riser-soft@1"])


def test_sound_names_are_reserved(tmp_path):
    manifest, payload = agent_sound(name="whoosh-air")
    report = validate_sound(manifest, payload, tmp_path)
    assert not report["passed"] and "reserved" in report["gates"]["G0"]["reason"]


def test_agent_sound_gates(tmp_path):
    manifest, payload = agent_sound()
    report = validate_asset(manifest, payload, tmp_path / "v")
    assert report["passed"], report
    assert report["gates"]["G10"]["status"] == "not-applicable" and "skipped" not in report["gates"]["G10"]
    assert len(report["gates"]["G8"]["samples"]) == 3  # min, default and max length
    assert report["preview"]["stats"]["samples"] == round(0.4 * 48000)
    lib = Library(tmp_path / "lib")
    asset = lib.publish(manifest, payload, report, {"audio.wav": (tmp_path / "v/preview/audio.wav").read_bytes()})
    assert asset.ref.startswith("tiny-hit@1#")


@pytest.mark.parametrize("patch,gate", [
    ({**SPEC, "nodes": [{"id": "n", "node": "noise"}, {"id": "e", "node": "gain", "params": {"db": 99}, "in": ["n"]}]}, "G0"),
    ({**SPEC, "length": {"param": "len_s", "mul": 40}}, "G0"),  # 16-40 s at the corners: over 8 s
    ({**SPEC, "nodes": [{"id": "n", "node": "noise"}, {"id": "a", "node": "gain", "params": {"db": -60}, "in": ["n"]},
                        {"id": "b", "node": "gain", "params": {"db": -60}, "in": ["a"]},
                        {"id": "e", "node": "gain", "params": {"db": -60}, "in": ["b"]}]}, "G1"),  # silent
])
def test_broken_sounds_trip_their_gate(tmp_path, patch, gate):
    manifest, payload = agent_sound(patch)
    report = validate_sound(manifest, payload, tmp_path)
    assert not report["passed"] and not report["gates"][gate]["passed"]
    with pytest.raises(LibraryError):
        Library(tmp_path / "lib").publish(manifest, payload, report)


def test_preview_files(tmp_path):
    manifest, payload = builtin_asset("riser-soft")
    p = preview_sound(manifest, payload, tmp_path, params={"len_beats": 1.0}, bpm=60)
    assert p.stats["samples"] == 48000 and p.stats["peak_s"] > 0.8 and len(p.stats["envelope_db_per_tenth"]) == 10
    assert p.wav.read_bytes()[:4] == b"RIFF" and p.waveform.read_bytes()[:4] == b"\x89PNG"


def test_library_preview_cli_renders_a_sound(tmp_path, monkeypatch):
    import json as js

    from typer.testing import CliRunner

    from editz.cli import app
    from editz.config import Config, PathsConfig
    cfg = Config(paths=PathsConfig(library_dir=tmp_path / "library", projects_dir=tmp_path / "projects"))
    monkeypatch.setattr("editz.cli_library._load_config", lambda: (cfg, None))
    runner = CliRunner()
    r = runner.invoke(app, ["library", "preview", "riser-soft@1", "--param", "len_beats=4", "--bpm", "96",
                            "-o", str(tmp_path / "r.wav")])
    assert r.exit_code == 0, r.output
    assert js.loads(r.output.splitlines()[-1])["samples"] == 4 * 30000  # 4 beats at 96 BPM
    r = runner.invoke(app, ["library", "preview", "swell@1", "-o", str(tmp_path / "s.png")])
    assert r.exit_code == 0 and (tmp_path / "s.png").read_bytes()[:4] == b"\x89PNG"
    assert runner.invoke(app, ["library", "preview", "swell@1", "-o", str(tmp_path / "s.mp4")]).exit_code != 0


def test_review_page_plays_sound_previews(tmp_path):
    from editz.assetlib.review_page import write_review
    lib = Library(tmp_path / "lib")
    get_or_seed(lib, "impact-sub@1")
    page = write_review(lib, []).read_text()
    assert '<audio controls preload="none" src="media/' in page and 'alt="Asset preview"' in page
