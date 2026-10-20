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
