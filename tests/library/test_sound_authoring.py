"""Crafter sound authoring (#96): real synth renders and gates, no stubs (they take milliseconds)."""
import json

import pytest

from editz.assetlib.authoring import AuthoringSession
from editz.assetlib.store import Library, LibraryError

LEN = {"len_s": {"type": "number", "default": 0.5, "min": 0.2, "max": 1.5, "unit": "s"}}


def session(tmp_path, kinds=("sound",)):
    return AuthoringSession(tmp_path / "sessions", Library(tmp_path / "library"), scope_id="p/reel-1",
                            allowed_kinds=set(kinds), invention="normal")


def test_schema_lists_nodes_rules_and_examples(tmp_path):
    s = session(tmp_path)
    schema = s.schema("sound", "synth")
    assert set(schema["nodes"]) >= {"osc", "noise", "sweep", "env", "biquad", "pan", "reverb", "reverse"}
    assert schema["nodes"]["biquad"]["params"]["cutoff"]["control"] is True
    assert "functions" not in schema and "48 kHz" in schema["rules"]
    for example in schema["examples"]:  # every worked example drafts cleanly
        d = example["draft"]
        params = LEN if "len_s" in json.dumps(d["payload"]) else (
            {"len_beats": {"type": "number", "default": 2, "min": 1, "max": 4, "unit": "beats"}}
            if "len_beats" in json.dumps(d["payload"]) else {})
        assert s.draft(**d, params=params)["errors"] == [], d["name"]
    with pytest.raises(LibraryError):
        session(tmp_path, kinds=("effect",)).schema("sound", "synth")


def test_draft_preview_validate_save_publish(tmp_path):
    s = session(tmp_path)
    example = s.schema("sound", "synth")["examples"][0]["draft"]
    made = s.draft(**{**example, "name": "airy-whoosh"}, params=LEN, tags=["whoosh"])
    assert made["errors"] == []
    preview = s.preview(draft_id=made["draft_id"], params={"len_s": 0.8})
    assert preview.stats["samples"] == 38400 and 0.25 < preview.stats["peak_s"] < 0.55
    assert preview.waveform.read_bytes()[:4] == b"\x89PNG" and preview.audio.read_bytes()[:4] == b"RIFF"
    assert s.preview(draft_id=made["draft_id"], params={"len_s": 0.8}) == preview  # cached, not charged twice
    with pytest.raises(LibraryError, match="reel"):  # no reel media for a sound
        s.preview(draft_id=made["draft_id"], on="reel")
    report = s.validate(made["draft_id"])
    assert all(report["gates"][f"G{i}"]["passed"] for i in range(10)) and report["gates"]["G10"]["status"] == "pending"
    assert s.save(made["draft_id"])["status"] == "pending_qa"
    result = s.finalize(made["draft_id"], {"passed": True, "status": "passed", "reason": "sound: numeric gates"})
    assert result["status"] == "published" and result["ref"].startswith("airy-whoosh@1#")
    asset = s.library.get(result["ref"])
    assert asset.manifest.kind == "sound" and {p.name for p in (asset.path / "previews").iterdir()} == {
        "audio.wav", "waveform.png"}
    shown = s.show(result["ref"], with_preview=True)
    assert str(shown["sheet"]).endswith("waveform.png")


def test_static_errors_and_reserved_names(tmp_path):
    s = session(tmp_path)
    bad = s.draft(kind="sound", engine="synth", name="loud", params=LEN,
                  payload={"length": {"param": "len_s"}, "nodes": [{"id": "n", "node": "noise"},
                           {"id": "g", "node": "gain", "params": {"db": 40}, "in": ["n"]}], "out": "g"})
    assert bad["errors"] and "outside" in bad["errors"][0]
    with pytest.raises(LibraryError, match="static errors"):
        s.preview(draft_id=bad["draft_id"])
    reserved = s.draft(kind="sound", engine="synth", name="whoosh-air", params=LEN,
                       payload={"length": {"param": "len_s"}, "nodes": [{"id": "n", "node": "noise"}], "out": "n"})
    assert any("reserved" in e for e in reserved["errors"])


def test_fork_a_seeded_sound(tmp_path):
    from editz.assetlib.builtins import get_or_seed
    s = session(tmp_path)
    get_or_seed(s.library, "riser-soft@1")
    forked = s.fork("riser-soft@1", "riser-bright")
    assert forked["errors"] == []
    info = s.draft_info(forked["draft_id"])
    assert info["manifest"].provenance.parent.startswith("riser-soft@1#")
    assert json.loads(info["payload"]["patch.json"])["length_unit"] == "beats"


def test_crafter_and_director_accept_sound_requests():
    from editz.agents import crafter
    assert "sound" in crafter.KINDS
    from importlib import resources
    text = resources.files("editz").joinpath("agents/prompts/director.md").read_text()
    assert "`sound`" in text and "sfx" in text
