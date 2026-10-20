# Asset Manifest Models and Canonical Hashing Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this bounded plan task-by-task. Steps use checkbox syntax for tracking. The parent worker owns integration, review, and commits.

**Goal:** Implement issue #70: strict asset manifests, parameter resolution, references, and deterministic content hashing.

**Architecture:** `models.py` owns strict Pydantic schemas independently of `edit.py`; `canonical.py` owns RFC 8785 serialization and byte-level payload hashing. `__init__.py` re-exports the public contract. No storage, rendering, gates, CLI, or dependency changes belong to this task.

**Tech Stack:** Python 3.12+, Pydantic 2, stdlib, pytest.

---

The approved design is `docs/superpowers/specs/2026-10-20-generative-library-design.md` §§3.1–3.4 and 6.4. RFC 8785 is the serialization authority: https://www.rfc-editor.org/rfc/rfc8785.

## Shared contracts and scope

- `parse_ref()` returns frozen `ParsedRef(name, version, hash_prefix)`.
- `resolve_params(specs, supplied)` returns defaults plus validated overrides; unknown keys fail.
- `verify_content()` returns `None` on success and raises `ValueError` on mismatch.
- Payload keys are relative to the payload directory, for example `graph.json`.
- `Constraints` has `min_frames`, `max_frames`, `same_source`, `needs_beats`, `aspect_agnostic`, `identity_at`, and `flash_window`. Flash windows use inclusive normalized progress endpoints in increasing order.
- Directions are `left`, `right`, `up`, `down`. A numeric parameter's `step` is a positive authoring increment; it does not discretize the underlying continuous domain.
- Text rejects controls, lone surrogates, and bidi control characters. Parameter text is at most 1,000 characters; provenance labels at most 200.
- Python integer values outside the IEEE 754 safe integer domain are rejected rather than silently losing precision. IEEE 754 float values use ECMAScript formatting, including the official large-number vectors.
- Limits: 256 payload files, 64 MiB per file, 256 MiB total; path components are at most 255 UTF-8 bytes, complete paths at most 4,096 bytes.

## Task 1: Write focused behavioral tests and observe red

**Files:** Create `tests/library/test_models.py`.

- [x] Write the following complete test module.

```python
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
```

- [x] Run `/Users/prajwalrajbasnet/projects/mine/editz/.venv/bin/python -m pytest tests/library/test_models.py -q` from `/tmp/editz-v07`; expect collection failure because `editz.assetlib` is absent.

## Task 2: Implement the strict models and verify their tests

**Files:** Create `editz/assetlib/models.py` and `editz/assetlib/__init__.py`.

- [x] Write `models.py` with this complete implementation.

```python
"""Strict, bounded asset manifests; independent of timeline and storage code."""
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
import math
import re
import unicodedata
from typing import Annotated, Literal

from pydantic import (
    AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field,
    StringConstraints, TypeAdapter, field_validator, model_validator,
)

STRICT = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
MAX_SAFE_INTEGER = 2**53 - 1
MAX_PARAM_TEXT = 1000


def _clean_text(value: str) -> str:
    for char in value:
        if unicodedata.category(char) in {"Cc", "Cs"}:
            raise ValueError("text contains a control character or lone surrogate")
        if char in "\u061c\u200e\u200f" or "\u202a" <= char <= "\u202e" or "\u2066" <= char <= "\u2069":
            raise ValueError("text contains a bidirectional control character")
    return value


def _number(value):
    if type(value) not in (int, float):
        raise ValueError("numeric values must be integers or floats, never bool")
    if type(value) is int:
        if abs(value) > MAX_SAFE_INTEGER:
            raise ValueError("integer exceeds the IEEE 754 safe integer range")
    elif not math.isfinite(value):
        raise ValueError("numeric values must be finite")
    return value


def _integer(value):
    if type(value) is not int:
        raise ValueError("value must be an integer")
    return value


def _param_value(value):
    if type(value) in (int, float):
        return _number(value)
    if type(value) is bool:
        return value
    if type(value) is str and len(value) <= MAX_PARAM_TEXT:
        return _clean_text(value)
    raise ValueError(f"parameter value must be a scalar; text is limited to {MAX_PARAM_TEXT} characters")


def _ref_version(value: str) -> str:
    if int(value.partition("@")[2].partition("#")[0]) < 1:
        raise ValueError("reference version must be between 1 and 9999")
    return value


AssetName = Annotated[str, StringConstraints(strict=True, pattern=r"^[a-z0-9][a-z0-9-]{0,47}$")]
Tag = Annotated[str, StringConstraints(strict=True, pattern=r"^[a-z0-9][a-z0-9-]{0,31}$")]
ParamName = Annotated[str, StringConstraints(strict=True, pattern=r"^[a-z][a-z0-9_]{0,31}$")]
AssetRef = Annotated[str, StringConstraints(
    strict=True, pattern=r"^[a-z0-9][a-z0-9-]{0,47}@[0-9]{1,4}(#[0-9a-f]{12,64})?$"),
    AfterValidator(_ref_version)]
Sha256 = Annotated[str, StringConstraints(strict=True, pattern=r"^[0-9a-f]{64}$")]
Kind = Literal["look", "transition", "effect", "filter", "graphic", "text-style", "sound", "recipe", "format", "role"]
Engine = Literal["builtin", "xfade-expr", "graph", "look", "svg", "ass", "synth", "macro", "format", "role", "python"]
Number = Annotated[int | float, BeforeValidator(_number)]
ParamValue = Annotated[int | float | bool | str, BeforeValidator(_param_value)]
ShortText = Annotated[str, Field(max_length=200), AfterValidator(_clean_text)]
Unit = Literal["", "s", "frames", "beats", "deg", "px@1080", "db", "hz", "share"]
DIRECTIONS = frozenset({"left", "right", "up", "down"})
_REF_ADAPTER = TypeAdapter(AssetRef)


@dataclass(frozen=True)
class ParsedRef:
    name: str
    version: int
    hash_prefix: str | None


def parse_ref(ref: str) -> ParsedRef:
    """Validate and split a name@version[#hash] reference."""
    value = _REF_ADAPTER.validate_python(ref)
    name, _, suffix = value.partition("@")
    version, marker, digest = suffix.partition("#")
    return ParsedRef(name, int(version), digest if marker else None)


class ParamSpec(BaseModel):
    model_config = STRICT

    type: Literal["number", "int", "bool", "enum", "colour", "text", "direction"]
    default: ParamValue
    min: Number | None = None
    max: Number | None = None
    step: Number | None = None
    choices: Annotated[list[Annotated[str, Field(min_length=1, max_length=80),
                                    AfterValidator(_clean_text)]], Field(max_length=32)] = Field(default_factory=list)
    unit: Unit = ""
    doc: ShortText = ""
    animatable: bool = False

    @model_validator(mode="after")
    def _consistent(self):
        numeric = self.type in {"number", "int"}
        if numeric:
            if self.min is None or self.max is None:
                raise ValueError("numeric params require min and max")
            if self.type == "int" and any(type(x) is not int for x in (self.min, self.max, self.step) if x is not None):
                raise ValueError("int bounds and step must be integers")
            if self.min > self.max:
                raise ValueError("min must not exceed max")
            if self.step is not None and self.step <= 0:
                raise ValueError("step must be positive")
        elif any(x is not None for x in (self.min, self.max, self.step)):
            raise ValueError("only numeric params accept bounds or step")
        if self.type == "enum":
            if not self.choices or len(set(self.choices)) != len(self.choices):
                raise ValueError("enum choices must be nonempty and unique")
        elif self.choices:
            raise ValueError("only enum params accept choices")
        self.validate_value(self.default)
        return self

    def validate_value(self, value: ParamValue) -> ParamValue:
        """Validate a default or supplied override without coercing its type."""
        value = _param_value(value)
        if self.type in {"number", "int"}:
            _number(value)
            if self.type == "int" and type(value) is not int:
                raise ValueError("int param requires an integer")
            if not self.min <= value <= self.max:
                raise ValueError("numeric param is outside its bounds")
        elif self.type == "bool":
            if type(value) is not bool:
                raise ValueError("bool param requires a boolean")
        else:
            if type(value) is not str:
                raise ValueError(f"{self.type} param requires text")
            if self.type == "enum" and value not in self.choices:
                raise ValueError("value is not an enum choice")
            if self.type == "colour" and re.fullmatch(r"#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?", value) is None:
                raise ValueError("colour must be #RRGGBB or #RRGGBBAA")
            if self.type == "direction" and value not in DIRECTIONS:
                raise ValueError("direction must be left, right, up, or down")
        return value


def resolve_params(specs: Mapping[str, ParamSpec], supplied: Mapping[str, ParamValue]) -> dict[str, ParamValue]:
    """Apply defaults, reject unknown parameters, and validate every value."""
    unknown = set(supplied) - set(specs)
    if unknown:
        raise ValueError("unknown parameters: " + ", ".join(sorted(map(str, unknown))))
    return {name: spec.validate_value(supplied.get(name, spec.default)) for name, spec in specs.items()}


class Constraints(BaseModel):
    model_config = STRICT

    min_frames: Annotated[int, Field(ge=1, le=10**9)] | None = None
    max_frames: Annotated[int, Field(ge=1, le=10**9)] | None = None
    same_source: bool = False
    needs_beats: bool = False
    aspect_agnostic: bool = True
    identity_at: Annotated[dict[ParamName, ParamValue], Field(max_length=24)] = Field(default_factory=dict)
    flash_window: tuple[Annotated[Number, Field(ge=0, le=1)], Annotated[Number, Field(ge=0, le=1)]] | None = None

    @model_validator(mode="after")
    def _ordered(self):
        if self.min_frames is not None and self.max_frames is not None and self.min_frames > self.max_frames:
            raise ValueError("min_frames must not exceed max_frames")
        if self.flash_window is not None and self.flash_window[0] >= self.flash_window[1]:
            raise ValueError("flash_window endpoints must increase")
        return self


class Provenance(BaseModel):
    model_config = STRICT

    origin: Literal["builtin", "agent", "user", "imported", "migrated"]
    agent: ShortText | None = None
    runner: ShortText | None = None
    model: ShortText | None = None
    project: ShortText | None = None
    run: ShortText | None = None
    prompt_sha256: Sha256 | None = None
    request: Annotated[str, Field(max_length=500), AfterValidator(_clean_text)] = ""
    parent: AssetRef | None = None
    imported_from: Sha256 | None = None


class CostEstimate(BaseModel):
    model_config = STRICT

    cost_class: Annotated[Literal[1, 2, 3, 4], BeforeValidator(_integer)]
    est_ms_per_frame_1080: Annotated[float, BeforeValidator(_number), Field(ge=0)]
    measured_ms_per_frame_1080: Annotated[float, BeforeValidator(_number), Field(ge=0)] | None = None
    temporal_frames: Annotated[int, Field(ge=1)] = 1


_ENGINE_KINDS = {
    "builtin": {"look", "transition", "effect", "filter", "graphic", "text-style"},
    "xfade-expr": {"transition"},
    "graph": {"transition", "effect", "filter", "look"},
    "look": {"look"}, "svg": {"graphic"}, "ass": {"text-style"},
    "synth": {"sound"}, "macro": {"recipe"}, "format": {"format"},
    "role": {"role"}, "python": {"transition", "effect", "filter"},
}


class Manifest(BaseModel):
    model_config = STRICT

    schema_version: Annotated[Literal[1], BeforeValidator(_integer)]
    kind: Kind
    name: AssetName
    version: Annotated[int, Field(ge=1, le=9999)]
    tier: Annotated[Literal[1, 2], BeforeValidator(_integer)]
    engine: Engine
    title: Annotated[str, Field(max_length=80), AfterValidator(_clean_text)]
    description: Annotated[str, Field(max_length=600), AfterValidator(_clean_text)]
    tags: Annotated[list[Tag], Field(max_length=16)] = Field(default_factory=list)
    moods: Annotated[list[Tag], Field(max_length=8)] = Field(default_factory=list)
    params: Annotated[dict[ParamName, ParamSpec], Field(max_length=24)] = Field(default_factory=dict)
    requires: Annotated[list[AssetRef], Field(max_length=32)] = Field(default_factory=list)
    constraints: Constraints = Field(default_factory=Constraints)
    cost: CostEstimate
    content_sha256: Sha256
    created: datetime
    provenance: Provenance

    @field_validator("requires")
    @classmethod
    def _unique_refs(cls, values):
        if len({parse_ref(ref) for ref in values}) != len(values):
            raise ValueError("requires must contain unique references")
        return values

    @model_validator(mode="after")
    def _compatible(self):
        if self.kind not in _ENGINE_KINDS[self.engine]:
            raise ValueError("engine is incompatible with asset kind")
        if self.tier != (2 if self.engine == "python" else 1):
            raise ValueError("python requires tier 2; every other engine requires tier 1")
        resolve_params(self.params, self.constraints.identity_at)
        return self
```

- [x] Write `__init__.py` with the public model exports:

```python
"""Validated assets and canonical content identities for the editz library."""
from .models import (
    STRICT, AssetName, AssetRef, Constraints, CostEstimate, Kind, Manifest,
    ParamName, ParamSpec, ParamValue, ParsedRef, Provenance, parse_ref,
    resolve_params,
)

__all__ = [
    "STRICT", "AssetName", "AssetRef", "Constraints", "CostEstimate", "Kind",
    "Manifest", "ParamName", "ParamSpec", "ParamValue", "ParsedRef", "Provenance",
    "parse_ref", "resolve_params",
]
```

- [x] Run `/Users/prajwalrajbasnet/projects/mine/editz/.venv/bin/python -m pytest tests/library/test_models.py -q -k 'not jcs and not hash and not payload'`; expect all selected model tests to pass.
- [x] Run `/Users/prajwalrajbasnet/projects/mine/editz/.venv/bin/python -m pytest tests/library/test_models.py -q -k 'jcs or hash or payload'`; expect failures because `canonical.py` is absent.

## Task 3: Implement canonical JSON and payload hashing

**Files:** Create `editz/assetlib/canonical.py`.

- [x] Write the complete canonical module:

```python
"""RFC 8785 JSON and semantic asset hashes; no serializer dependency.

Float repr supplies the shortest round-tripping decimal with ties to even;
ECMAScript's decimal-point/exponent placement is applied separately. Integer
inputs must be exactly interoperable, so unsafe Python integers are rejected.
"""
from collections.abc import Mapping
import hashlib
import hmac
import json
import math
import unicodedata

from .models import MAX_SAFE_INTEGER, Manifest

MAX_PAYLOAD_FILES = 256
MAX_PAYLOAD_FILE_BYTES = 64 * 1024 * 1024
MAX_PAYLOAD_BYTES = 256 * 1024 * 1024
SEMANTIC_FIELDS = frozenset({"kind", "name", "engine", "tier", "params", "requires", "constraints"})


def _string(value: str) -> str:
    if any(0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise ValueError("JCS forbids lone surrogate code points")
    return json.dumps(value, ensure_ascii=False)


def _float(value: float) -> str:
    if not math.isfinite(value):
        raise ValueError("JCS requires finite numbers")
    if value == 0:
        return "0"
    sign = "-" if value < 0 else ""
    mantissa, marker, exponent = repr(abs(value)).partition("e")
    decimal_exponent = int(exponent) if marker else 0
    before, dot, after = mantissa.partition(".")
    digits = before + after
    point = len(before) + decimal_exponent
    leading = len(digits) - len(digits.lstrip("0"))
    digits = digits.lstrip("0").rstrip("0")
    point -= leading
    if 0 < point <= 21:
        body = digits[:point] + "." + digits[point:] if point < len(digits) else digits + "0" * (point - len(digits))
    elif -6 < point <= 0:
        body = "0." + "0" * -point + digits
    else:
        body = digits[0] + ("." + digits[1:] if len(digits) > 1 else "")
        power = point - 1
        body += "e" + ("+" if power >= 0 else "-") + str(abs(power))
    return sign + body


def canonical_json(value) -> bytes:
    """Serialize JSON values to RFC 8785 canonical UTF-8 bytes.

    This function accepts already parsed JSON, not JSON text. Object keys must
    be strings; non-JSON types, nonfinite numbers, and invalid Unicode fail.
    """
    def encode(item, depth=0):
        if depth > 64:
            raise ValueError("canonical JSON nesting exceeds 64")
        if item is None:
            return "null"
        if type(item) is bool:
            return "true" if item else "false"
        if type(item) is int:
            if abs(item) > MAX_SAFE_INTEGER:
                raise ValueError("integer exceeds the IEEE 754 safe integer range")
            return str(item)
        if type(item) is float:
            return _float(item)
        if type(item) is str:
            return _string(item)
        if type(item) in (list, tuple):
            return "[" + ",".join(encode(part, depth + 1) for part in item) + "]"
        if isinstance(item, Mapping):
            if any(type(key) is not str for key in item):
                raise ValueError("JSON object keys must be strings")
            for key in item:
                _string(key)
            keys = sorted(item, key=lambda key: key.encode("utf-16-be"))
            return "{" + ",".join(_string(key) + ":" + encode(item[key], depth + 1) for key in keys) + "}"
        raise ValueError(f"unsupported JSON value type: {type(item).__name__}")
    return encode(value).encode("utf-8")


def validate_payload_path(path: str) -> str:
    """Require an already normalized POSIX path relative to payload/."""
    if type(path) is not str or not path or path.startswith("/") or "\\" in path or ":" in path:
        raise ValueError("payload path must be a relative POSIX path")
    if any(unicodedata.category(char) in {"Cc", "Cs"} for char in path):
        raise ValueError("payload path contains a control character or surrogate")
    parts = path.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("payload path must not contain empty, dot, or traversal components")
    if len(path.encode("utf-8")) > 4096 or any(len(part.encode("utf-8")) > 255 for part in parts):
        raise ValueError("payload path is too long")
    return path


def validate_payload(payload: Mapping[str, bytes]) -> None:
    """Validate payload paths, byte contents, file conflicts, and size caps."""
    if not isinstance(payload, Mapping):
        raise ValueError("payload must map relative paths to bytes")
    if len(payload) > MAX_PAYLOAD_FILES:
        raise ValueError("payload has too many files")
    total = 0
    for path, data in payload.items():
        validate_payload_path(path)
        if type(data) is not bytes:
            raise ValueError("payload contents must be bytes")
        total += len(data)
        if len(data) > MAX_PAYLOAD_FILE_BYTES or total > MAX_PAYLOAD_BYTES:
            raise ValueError("payload exceeds its size limit")
    paths = set(payload)
    for path in paths:
        parts = path.split("/")
        if any("/".join(parts[:index]) in paths for index in range(1, len(parts))):
            raise ValueError("payload path conflicts with another payload file")


def content_sha256(manifest: Manifest, payload: Mapping[str, bytes]) -> str:
    """Hash manifest semantics, then each path + NUL + length + NUL + bytes.

    Payload paths are relative to the payload directory. Previews, validation,
    and other object files must not be included by the storage caller.
    """
    validate_payload(payload)
    semantic = manifest.model_dump(mode="json", include=SEMANTIC_FIELDS)
    digest = hashlib.sha256(canonical_json(semantic))
    for path in sorted(payload):
        data = payload[path]
        digest.update(path.encode("utf-8"))
        digest.update(b"\0")
        digest.update(str(len(data)).encode("ascii"))
        digest.update(b"\0")
        digest.update(data)
    return digest.hexdigest()


def verify_content(manifest: Manifest, payload: Mapping[str, bytes]) -> None:
    """Raise ValueError unless the declared hash matches the content."""
    if not hmac.compare_digest(manifest.content_sha256, content_sha256(manifest, payload)):
        raise ValueError("asset content hash mismatch")
```

- [x] Run `/Users/prajwalrajbasnet/projects/mine/editz/.venv/bin/python -m pytest tests/library/test_models.py -q`; expect all tests to pass.
- [x] Self-review strictness, schema defaults, cross-module contracts, every semantic hash field, payload path framing, and RFC number vectors. Add a failing regression before correcting discovered implementation defects.
- [x] Run `git diff --check` and the complete focused test command once more. Report exact test totals and remaining limitations to the parent worker. Do not commit.

## Plan self-review

The three tasks cover all ten kinds, engine/tier compatibility, strict unknown-key/type rejection, bounded parameter/provenance text, identifiers and references, cost estimates, constraints, default resolution, canonical Unicode/number handling, semantic hash inclusion/exclusion, and safe bounded payloads. Storage pinning and dependency resolution remain owned by later issues. No approval or new design checkpoint is needed because the owner already approved this design and asked to continue implementation.


## Execution and verification record

- Initial red: the model test module failed collection because `editz.assetlib` did not exist.
- Model green: 108 selected model tests passed.
- Canonical red: all 57 selected serialization/hash tests failed because `canonical.py` did not exist.
- Initial complete green: 165 tests passed.
- Storage contract refinement: added `validate_payload_path()` and `validate_payload()` public helpers. A new test failed before `validate_payload()` existed; extraction and file/directory collision checks made it pass.
- Final focused suite: 169 tests passed. Extra adversarial checks cover Decimal/bool coercion, collection caps, nested unknown fields, and cyclic/deep JSON.
- Independent serializer check: 100,000 finite IEEE 754 values generated with seed 70 matched Node/V8 `JSON.stringify` byte-for-byte. Node is only a development oracle; the implementation has no new dependency.
- `git diff --check` passed. Integration and commits remain with the parent worker.

## Task 4: Reject portable filesystem aliases (review follow-up)

**Files:** `tests/library/test_models.py`, `editz/assetlib/canonical.py`.

The existing collision check uses exact spellings. macOS filesystems can alias case or canonically equivalent Unicode, so a manifest can hash two distinct keys that storage cannot preserve. Directory aliases also change the names returned by a subsequent tree walk. Validate all common path components with canonical Unicode caseless matching, while preserving the original strings for storage and hashing.

- [x] Add these regression tests:

```python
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
```

- [x] Run `.venv/bin/python -m pytest tests/library/test_models.py -q -k 'portable_'`; expect 14 failures and the preservation case passing.
- [x] Replace the exact-spelling `paths = set(payload)` loop in `validate_payload` with:

```python
    # Adjacent paths in component order share every possible colliding prefix.
    # NFD(casefold(NFD(text))) implements canonical caseless matching. These
    # keys are used only to detect aliases, never for storage or hash input.
    paths = []
    for path in payload:
        parts = tuple(path.split("/"))
        keys = tuple(unicodedata.normalize("NFD", unicodedata.normalize("NFD", part).casefold())
                     for part in parts)
        paths.append((keys, parts))
    paths.sort()
    for (left_keys, left_parts), (right_keys, right_parts) in zip(paths, paths[1:]):
        for left_key, right_key, left, right in zip(left_keys, right_keys, left_parts, right_parts):
            if left_key != right_key:
                break
            if left != right:
                raise ValueError("payload paths conflict on a case-insensitive or Unicode-normalizing filesystem")
        else:
            raise ValueError("payload path conflicts with another payload file")
```

- [x] Run `.venv/bin/python -m pytest tests/library/test_models.py -q` and `git diff --check`; report results without committing.


Task 4 verification: all 14 alias regressions failed before the validator change. The final focused suite passed all 184 tests with the worktree `.venv/bin/python`; `git diff --check` passed. Original path spellings and hash inputs remain byte-for-byte unchanged. No commit was made.
