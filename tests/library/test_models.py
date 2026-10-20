"""Manifest contracts and RFC 8785 vectors for the asset library."""
import hashlib
import json
import struct
from datetime import datetime, timezone

import pytest
from pydantic import TypeAdapter, ValidationError

from editz.assetlib.models import (
    AssetName, AssetRef, Constraints, CostEstimate, Manifest, ParamName,
    ParamSpec, Provenance, parse_ref, resolve_params,
)


def manifest(**updates):
    data = dict(
        schema_version=1, kind="effect", name="soft-glow", version=1, tier=1,
        engine="graph", title="Soft glow", description="Gentle light.",
        params={"strength": ParamSpec(type="number", default=0.5, min=0, max=1)},
        cost=CostEstimate(cost_class=1, est_ms_per_frame_1080=1.0),
        content_sha256="0" * 64, created=datetime(2026, 10, 20, tzinfo=timezone.utc),
        provenance=Provenance(origin="user"),
    )
    data.update(updates)
    return Manifest(**data)


def test_manifest_roundtrip_and_independent_defaults():
    item = manifest()
    assert Manifest.model_validate_json(item.model_dump_json()) == item
    other = manifest()
    item.tags.append("warm")
    assert other.tags == []
    assert item.constraints.aspect_agnostic is True


@pytest.mark.parametrize("updates", [
    {"unknown": 1}, {"version": "1"}, {"version": True}, {"version": 0},
    {"version": 10000}, {"schema_version": True}, {"tier": True},
    {"content_sha256": "A" * 64}, {"title": "x" * 81},
    {"description": "x" * 601}, {"tags": ["x"] * 17},
    {"moods": ["x"] * 9}, {"tags": ["Bad"]}, {"title": "bad\u202e"},
    {"description": "bad\x00"}, {"title": "\ud800"},
    {"requires": ["other@1"] * 2}, {"requires": ["other@0"]},
    {"params": {"../bad": {"type": "bool", "default": True}}},
])
def test_manifest_rejects_invalid_input(updates):
    with pytest.raises(ValidationError):
        manifest(**updates)


@pytest.mark.parametrize("kind,engine,tier", [
    ("transition", "xfade-expr", 1), ("effect", "graph", 1),
    ("filter", "graph", 1), ("look", "graph", 1), ("look", "look", 1),
    ("graphic", "svg", 1), ("text-style", "ass", 1), ("sound", "synth", 1),
    ("recipe", "macro", 1), ("format", "format", 1), ("role", "role", 1),
    ("transition", "python", 2), ("effect", "python", 2), ("filter", "python", 2),
    ("transition", "builtin", 1), ("effect", "builtin", 1),
    ("filter", "builtin", 1), ("look", "builtin", 1),
    ("graphic", "builtin", 1), ("text-style", "builtin", 1),
])
def test_engine_kind_tier_matrix_accepts(kind, engine, tier):
    assert manifest(kind=kind, engine=engine, tier=tier).engine == engine


@pytest.mark.parametrize("kind,engine,tier", [
    ("sound", "builtin", 1), ("role", "builtin", 1),
    ("effect", "xfade-expr", 1), ("look", "python", 2),
    ("effect", "python", 1), ("effect", "graph", 2),
    ("graphic", "graph", 1), ("sound", "graph", 1),
    ("recipe", "role", 1), ("transition", "look", 1),
])
def test_engine_kind_tier_matrix_rejects(kind, engine, tier):
    with pytest.raises(ValidationError):
        manifest(kind=kind, engine=engine, tier=tier)


@pytest.mark.parametrize("alias,value", [
    (AssetName, "../escape"), (AssetName, "x" * 49), (AssetName, "name\n"),
    (AssetName, "Ａ"), (ParamName, "a-b"), (ParamName, "_hidden"),
    (ParamName, "p" * 33), (AssetRef, "a@0"), (AssetRef, "a@10000"),
    (AssetRef, "a@1#" + "a" * 11), (AssetRef, "a@1#" + "a" * 65),
    (AssetRef, "a@1#" + "A" * 12), (AssetRef, "a@1\n"),
])
def test_hostile_identifiers(alias, value):
    with pytest.raises(ValidationError):
        TypeAdapter(alias).validate_python(value)


def test_reference_parsing_and_bounds():
    assert parse_ref("glow@9999").version == 9999
    ref = parse_ref("glow@1#" + "a" * 12)
    assert (ref.name, ref.version, ref.hash_prefix) == ("glow", 1, "a" * 12)
    assert parse_ref("glow@1").hash_prefix is None
    with pytest.raises(ValueError):
        parse_ref("glow@0")


@pytest.mark.parametrize("data", [
    {"type": "number", "default": 0.5, "min": 0, "max": 1, "step": 0.1},
    {"type": "int", "default": 2, "min": 0, "max": 4, "step": 1},
    {"type": "bool", "default": False},
    {"type": "enum", "default": "a", "choices": ["a", "b"]},
    {"type": "colour", "default": "#aABB09"},
    {"type": "colour", "default": "#aABB09FF"},
    {"type": "text", "default": "Hello 👋"},
    {"type": "direction", "default": "left"},
])
def test_valid_parameter_types(data):
    assert ParamSpec(**data).default == data["default"]


@pytest.mark.parametrize("data", [
    {"type": "number", "default": 1},
    {"type": "number", "default": True, "min": 0, "max": 1},
    {"type": "number", "default": "1", "min": 0, "max": 1},
    {"type": "number", "default": 2, "min": 0, "max": 1},
    {"type": "number", "default": 0, "min": 1, "max": 0},
    {"type": "number", "default": 0, "min": True, "max": 1},
    {"type": "number", "default": 0, "min": 0, "max": 1, "step": 0},
    {"type": "number", "default": 0, "min": 0, "max": 1, "step": -1},
    {"type": "number", "default": float("nan"), "min": 0, "max": 1},
    {"type": "number", "default": 0, "min": 0, "max": float("inf")},
    {"type": "int", "default": 1.0, "min": 0, "max": 2},
    {"type": "int", "default": 1, "min": 0.0, "max": 2},
    {"type": "int", "default": 1, "min": 0, "max": 2, "step": 0.5},
    {"type": "int", "default": 2**54, "min": 0, "max": 2**55},
    {"type": "bool", "default": 1},
    {"type": "bool", "default": True, "min": 0},
    {"type": "enum", "default": "a", "choices": []},
    {"type": "enum", "default": "c", "choices": ["a", "b"]},
    {"type": "enum", "default": "a", "choices": ["a", "a"]},
    {"type": "colour", "default": "red"},
    {"type": "colour", "default": "#12345g"},
    {"type": "direction", "default": "diagonal"},
    {"type": "text", "default": "x" * 1001},
    {"type": "text", "default": "bad\n"},
    {"type": "text", "default": "bad\u2066"},
    {"type": "text", "default": "ok", "choices": ["ok"]},
    {"type": "text", "default": "ok", "doc": "x" * 201},
    {"type": "text", "default": "ok", "surprise": 1},
])
def test_invalid_parameter_specs(data):
    with pytest.raises(ValidationError):
        ParamSpec(**data)


def test_parameter_resolution_validates_defaults_and_overrides():
    params = manifest().params | {"enabled": ParamSpec(type="bool", default=True)}
    assert resolve_params(params, {}) == {"strength": 0.5, "enabled": True}
    assert resolve_params(params, {"strength": 1}) == {"strength": 1, "enabled": True}
    for supplied in ({"unknown": 1}, {"strength": True}, {"strength": "0.2"},
                     {"strength": float("inf")}, {"strength": 2}, {"enabled": 1}):
        with pytest.raises(ValueError):
            resolve_params(params, supplied)


def test_constraints_and_identity_parameters():
    assert manifest(constraints=Constraints(identity_at={"strength": 0})).constraints.identity_at == {"strength": 0}
    for constraints in ({"min_frames": 2, "max_frames": 1}, {"min_frames": 0},
                        {"same_source": 1}, {"flash_window": (0.6, 0.2)},
                        {"flash_window": (-0.1, 1.0)}, {"extra": True}):
        with pytest.raises(ValidationError):
            Constraints(**constraints)
    for identity in ({"unknown": 0}, {"strength": 2}, {"strength": False}):
        with pytest.raises(ValidationError):
            manifest(constraints=Constraints(identity_at=identity))
    value = Constraints.model_validate_json('{"flash_window":[0.1,0.2]}')
    assert value.flash_window == (0.1, 0.2)


@pytest.mark.parametrize("data", [
    {"cost_class": True, "est_ms_per_frame_1080": 1},
    {"cost_class": 1, "est_ms_per_frame_1080": -1},
    {"cost_class": 1, "est_ms_per_frame_1080": True},
    {"cost_class": 1, "est_ms_per_frame_1080": float("nan")},
    {"cost_class": 1, "est_ms_per_frame_1080": 1, "temporal_frames": 0},
])
def test_cost_validation(data):
    with pytest.raises(ValidationError):
        CostEstimate(**data)


def test_provenance_bounds():
    for data in ({"origin": "unknown"}, {"origin": "agent", "agent": "x" * 201},
                 {"origin": "agent", "request": "x" * 501},
                 {"origin": "user", "prompt_sha256": "bad"},
                 {"origin": "imported", "imported_from": "bad"}):
        with pytest.raises(ValidationError):
            Provenance(**data)


# RFC 8785 Appendix B: byte-exact IEEE 754 serialization cases.
VECTORS = [
    ("0000000000000000", "0"), ("8000000000000000", "0"),
    ("0000000000000001", "5e-324"), ("8000000000000001", "-5e-324"),
    ("7fefffffffffffff", "1.7976931348623157e+308"),
    ("ffefffffffffffff", "-1.7976931348623157e+308"),
    ("4340000000000000", "9007199254740992"),
    ("c340000000000000", "-9007199254740992"),
    ("4430000000000000", "295147905179352830000"),
    ("44b52d02c7e14af5", "9.999999999999997e+22"),
    ("44b52d02c7e14af6", "1e+23"), ("44b52d02c7e14af7", "1.0000000000000001e+23"),
    ("444b1ae4d6e2ef4e", "999999999999999700000"),
    ("444b1ae4d6e2ef4f", "999999999999999900000"),
    ("444b1ae4d6e2ef50", "1e+21"),
    ("3eb0c6f7a0b5ed8c", "9.999999999999997e-7"),
    ("3eb0c6f7a0b5ed8d", "0.000001"),
    ("41b3de4355555553", "333333333.3333332"),
    ("41b3de4355555554", "333333333.33333325"),
    ("41b3de4355555555", "333333333.3333333"),
    ("41b3de4355555556", "333333333.3333334"),
    ("41b3de4355555557", "333333333.33333343"),
    ("becbf647612f3696", "-0.0000033333333333333333"),
    ("43143ff3c1cb0959", "1424953923781206.2"),
]


@pytest.mark.parametrize("bits,expected", VECTORS)
def test_jcs_official_number_vectors(bits, expected):
    from editz.assetlib.canonical import canonical_json
    number = struct.unpack(">d", bytes.fromhex(bits))[0]
    assert canonical_json(number) == expected.encode()


def test_jcs_unicode_sorting_escaping_and_nested_arrays():
    from editz.assetlib.canonical import canonical_json
    value = {"€": 1, "\r": 2, "\ufb33": 3, "1": 4, "😀": 5, "\u0080": 6, "ö": 7}
    expected = '{"\\r":2,"1":4,"\u0080":6,"ö":7,"€":1,"😀":5,"\ufb33":3}'
    assert canonical_json(value) == expected.encode()
    assert canonical_json({"z": [{"b": -0.0, "a": "\n\b\t\f\r\"\\/"}], "a": True}) == (
        b'{"a":true,"z":[{"a":"\\n\\b\\t\\f\\r\\"\\\\/","b":0}]}')
    assert canonical_json({"x": [None, False, 1.0, 1e-6, 1e20]}) == (
        b'{"x":[null,false,1,0.000001,100000000000000000000]}')


@pytest.mark.parametrize("value", [
    float("nan"), float("inf"), float("-inf"), "\ud800", {"\udfff": 1},
    {1: "bad"}, {"bad": b"bytes"}, 2**53 + 1,
])
def test_jcs_rejects_non_json_or_non_interoperable_values(value):
    from editz.assetlib.canonical import canonical_json
    with pytest.raises(ValueError):
        canonical_json(value)


def test_hash_wire_format_and_payload_order():
    from editz.assetlib.canonical import canonical_json, content_sha256
    item = manifest()
    semantic = item.model_dump(mode="json", include={
        "kind", "name", "engine", "tier", "params", "requires", "constraints"})
    expected = hashlib.sha256(canonical_json(semantic) + b"a.json\x001\x00a" + b"z.json\x002\x00zz").hexdigest()
    assert content_sha256(item, {"z.json": b"zz", "a.json": b"a"}) == expected
    assert content_sha256(item, {"a.json": b"a", "z.json": b"zz"}) == expected


def test_hash_excludes_display_and_provenance():
    from editz.assetlib.canonical import content_sha256
    original = manifest()
    updated = manifest(title="Another", description="Different", version=2, tags=["warm"],
                       moods=["calm"], provenance=Provenance(origin="agent"),
                       created=datetime(2025, 1, 1, tzinfo=timezone.utc),
                       content_sha256="1" * 64,
                       cost=CostEstimate(cost_class=2, est_ms_per_frame_1080=5.0))
    assert content_sha256(original, {"graph.json": b"{}"}) == content_sha256(updated, {"graph.json": b"{}"})


@pytest.mark.parametrize("updates", [
    {"name": "other"}, {"kind": "filter"}, {"engine": "builtin"},
    {"engine": "python", "tier": 2},
    {"params": {"strength": ParamSpec(type="number", default=0.2, min=0, max=1)}},
    {"requires": ["filter@1#" + "a" * 12]},
    {"constraints": Constraints(needs_beats=True)},
])
def test_semantic_changes_change_hash(updates):
    from editz.assetlib.canonical import content_sha256
    assert content_sha256(manifest(), {}) != content_sha256(manifest(**updates), {})


def test_payload_changes_and_verification():
    from editz.assetlib.canonical import content_sha256, verify_content
    item = manifest()
    payload = {"graph.json": b"{}"}
    digest = content_sha256(item, payload)
    assert digest != content_sha256(item, {"other.json": b"{}"})
    assert digest != content_sha256(item, {"graph.json": b"[]"})
    item = item.model_copy(update={"content_sha256": digest})
    assert verify_content(item, payload) is None
    with pytest.raises(ValueError, match="hash"):
        verify_content(item, {"graph.json": b"[]"})


@pytest.mark.parametrize("path", [
    "../escape", "/absolute", "a/../b", "./a", "a//b", "a/", "", "a\\b",
    "a\x00b", "a\nb", "C:/file", "a/\ud800", "x" * 256,
])
def test_unsafe_payload_paths(path):
    from editz.assetlib.canonical import content_sha256
    with pytest.raises(ValueError):
        content_sha256(manifest(), {path: b"x"})


def test_payload_caps_and_byte_contract(monkeypatch):
    from editz.assetlib import canonical
    monkeypatch.setattr(canonical, "MAX_PAYLOAD_FILES", 2)
    monkeypatch.setattr(canonical, "MAX_PAYLOAD_FILE_BYTES", 4)
    monkeypatch.setattr(canonical, "MAX_PAYLOAD_BYTES", 6)
    for payload in ({"a": b"", "b": b"", "c": b""}, {"a": b"12345"},
                    {"a": b"1234", "b": b"123"}, {"a": "text"}):
        with pytest.raises(ValueError):
            canonical.content_sha256(manifest(), payload)
    assert canonical.content_sha256(manifest(), {"nested/a": b"123", "b": b"123"})


def test_reusable_payload_validation():
    from editz.assetlib.canonical import validate_payload, validate_payload_path
    assert validate_payload_path("nested/graph.json") == "nested/graph.json"
    assert validate_payload({"nested/graph.json": b"{}"}) is None
    for payload in ({"a": b"", "a/b": b""}, {"a/b": b"", "a": b""},
                    {"../escape": b""}, {"a": "not bytes"}, []):
        with pytest.raises(ValueError):
            validate_payload(payload)


def test_numeric_decimal_and_boolean_coercion_are_rejected():
    from decimal import Decimal
    from editz.assetlib.models import ParamValue
    for value in (Decimal("0.5"), "0.5", True):
        with pytest.raises(ValidationError):
            ParamSpec(type="number", default=value, min=0, max=1)
    with pytest.raises(ValidationError):
        TypeAdapter(ParamValue).validate_python(Decimal("0.5"))


def test_collection_caps_and_nested_unknown_fields():
    for updates in (
        {"params": {f"p{i}": ParamSpec(type="bool", default=False) for i in range(25)}},
        {"requires": [f"asset{i}@1" for i in range(33)]},
        {"provenance": {"origin": "user", "extra": "bad"}},
        {"constraints": {"extra": False}},
        {"cost": {"cost_class": 1, "est_ms_per_frame_1080": 1, "extra": 0}},
    ):
        with pytest.raises(ValidationError):
            manifest(**updates)


def test_canonical_json_rejects_excessive_depth_and_cycles():
    from editz.assetlib.canonical import canonical_json
    cycle = []
    cycle.append(cycle)
    with pytest.raises(ValueError, match="nesting"):
        canonical_json(cycle)


@pytest.mark.parametrize("paths", [
    ("A.json", "a.json"),
    ("é.json", "e\u0301.json"),
    ("É.json", "e\u0301.JSON"),
    ("a", "A/file"),
    ("é", "e\u0301/file"),
    ("a/one", "A/two"),
    ("é/one", "e\u0301/two"),
])
@pytest.mark.parametrize("reverse", [False, True])
def test_payload_rejects_portable_filesystem_aliases(paths, reverse):
    from editz.assetlib.canonical import validate_payload
    ordered = paths[::-1] if reverse else paths
    with pytest.raises(ValueError, match="conflict"):
        validate_payload({path: b"data" for path in ordered})


def test_portable_path_check_preserves_original_names_and_hashes():
    from editz.assetlib.canonical import content_sha256, validate_payload
    payload = {"É/nested.json": b"data", "É/other.json": b"other"}
    original = payload.copy()
    assert validate_payload(payload) is None
    assert payload == original
    assert content_sha256(manifest(), {"É.json": b"data"}) != content_sha256(
        manifest(), {"E\u0301.json": b"data"})
    assert content_sha256(manifest(), {"A.json": b"data"}) != content_sha256(
        manifest(), {"a.json": b"data"})
