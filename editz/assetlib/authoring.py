"""Persisted, pathless authoring; only the controller can supply a visual QA verdict.

An MCP process can draft, render, and queue G0–G9. It cannot mark G10 passed or
claim exhausted budget. Publication and version allocation stay in Library.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import tempfile
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints, field_validator, model_validator

from editz.assetlib.canonical import canonical_json, content_sha256, verify_content
from editz.graphics import GraphicsError
from editz.assetlib.models import (AssetName, AssetRef, Constraints, CostEstimate, Kind, Manifest, ParamName,
                                   ParamSpec, ParamValue, Provenance, Tag, resolve_params)
from editz.assetlib.store import (LibraryError, _directory, _json, _mkdir, _payload, _read,
                                 _regular, _rename, _root, _walk, _write, _write_json)

STRICT = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
AuthorKind = Literal["transition", "effect", "filter", "look", "graphic", "sound", "recipe", "format"]
AuthorEngine = Literal["graph", "xfade-expr", "look", "svg", "python", "synth", "macro", "format"]
DraftId = Annotated[str, StringConstraints(pattern=r"^d-[0-9a-f]{32}$", strict=True)]
RequestId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,23}$", strict=True)]
LEVELS = ("off", "low", "normal", "bold")
ENGINES = {"transition": {"graph", "xfade-expr", "python"}, "effect": {"graph", "python"},
           "filter": {"graph", "python"}, "look": {"graph", "look"}, "graphic": {"svg"}, "sound": {"synth"},
           "recipe": {"macro"}, "format": {"format"}}
TIER2_REASON_MAX = 300
# a sound's preview is its audio and a waveform picture (editz.fx.sound); the visual kinds' is a clip, still, sheet
PREVIEW_FILES = {"sound": (("audio", "audio.wav"), ("waveform", "waveform.png")),
                 "visual": (("video", "clip.mp4"), ("still", "still.png"), ("sheet", "sheet.png"))}
# Kinds that only make plan primitives: validated by expansion against the reference reel (G0/G8), never
# rendered or sent to visual QA, so a passing draft publishes at save.
TIMELINE_KINDS = frozenset({"recipe", "format"})
PAYLOAD_FILES = {"graph": "graph.json", "xfade-expr": "expr.json", "look": "look.json", "synth": "patch.json",
                 "macro": "macro.json", "format": "format.json"}
MAX_INPUT = 2 * 1024 * 1024
MAX_AUDIT = 16 * 1024 * 1024


class SchemaArgs(BaseModel):
    model_config = STRICT
    kind: AuthorKind
    engine: AuthorEngine


class DraftArgs(SchemaArgs):
    name: AssetName
    payload: dict[str, JsonValue]
    params: dict[ParamName, ParamSpec] = Field(default_factory=dict, max_length=24)
    tags: list[Tag] = Field(default_factory=list, max_length=16)
    moods: list[Tag] = Field(default_factory=list, max_length=8)
    description: str = Field(default="", max_length=600)
    title: str = Field(default="", max_length=80)
    requires: list[AssetRef] = Field(default_factory=list, max_length=32)
    constraints: Constraints = Field(default_factory=Constraints)
    tier2_reason: str | None = Field(default=None, max_length=TIER2_REASON_MAX)

    @field_validator("payload")
    @classmethod
    def bounded_payload(cls, value):
        if len(canonical_json(value)) > MAX_INPUT:
            raise ValueError("authoring payload size cap exceeded")
        return value

    @model_validator(mode="after")
    def _tier2_reason(self):
        if (self.engine == "python") != bool(self.tier2_reason and self.tier2_reason.strip()):
            raise ValueError("engine python requires tier2_reason (why Tier 1 cannot express this); "
                             "other engines must not set it")
        return self


class PreviewArgs(BaseModel):
    model_config = STRICT
    draft_id: DraftId | None = None
    ref: AssetRef | None = None
    params: dict[ParamName, ParamValue] = Field(default_factory=dict, max_length=24)
    on: Literal["reference", "reel"] = "reference"
    what: Literal["still", "clip", "sheet", "audio"] = "sheet"  # a sound always previews as audio + waveform

    @model_validator(mode="after")
    def exactly_one(self):
        if (self.draft_id is None) == (self.ref is None):
            raise ValueError("provide exactly one draft_id or ref")
        return self


class ValidateArgs(BaseModel):
    model_config = STRICT
    draft_id: DraftId


class SaveArgs(ValidateArgs):
    request_id: RequestId | None = None


class ForkArgs(BaseModel):
    model_config = STRICT
    ref: AssetRef
    name: AssetName | None = None


class ShowArgs(BaseModel):
    model_config = STRICT
    ref: AssetRef
    with_preview: bool = False


class SearchArgs(BaseModel):
    model_config = STRICT
    kind: Kind | None = None
    tags: list[Tag] = Field(default_factory=list, max_length=16)
    moods: list[Tag] = Field(default_factory=list, max_length=8)
    text: str | None = Field(default=None, max_length=600)
    favourites_only: bool = False
    tier: Literal[1, 2] | None = None
    limit: int = Field(default=30, ge=1, le=30)


class _QAResult(BaseModel):
    model_config = STRICT
    passed: bool
    reason: str = Field(default="", max_length=2000)
    status: Literal["passed", "failed", "rejected", "skipped"] | None = None
    skipped: Literal["budget"] | None = None

    @model_validator(mode="after")
    def consistent(self):
        if self.skipped and not self.passed:
            raise ValueError("budget skip requires a successful conditional verdict")
        if self.status == "passed" and not self.passed or self.status in {"failed", "rejected"} and self.passed:
            raise ValueError("QA status contradicts passed")
        if self.status == "skipped" and self.skipped != "budget":
            raise ValueError("skipped QA must specify budget")
        return self


class _Xfade(BaseModel):
    model_config = STRICT
    expr: str = Field(min_length=1, max_length=2000)
    engine: Literal["xfade-expr"] = "xfade-expr"


class _SVG(BaseModel):
    model_config = STRICT
    template: dict[str, JsonValue]
    svg: str = Field(min_length=1, max_length=1024 * 1024)


class _Python(BaseModel):
    """A Tier 2 processor: Python source run only in the editz-fx sandbox (spec §11)."""
    model_config = STRICT
    code: str = Field(min_length=1, max_length=32 * 1024,
                      description="processor.py: `API = 1` and process(frames, ctx) for effects/filters or "
                                  "transition(a, b, ctx) for transitions")


TIER2_GUIDE = {
    "api": "processor.py sets API = 1 and defines process(frames, ctx) -> frames (effect/filter) or "
           "transition(a, b, ctx) -> frames (transition). Frames are uint8 [N<=48, H, W, 3] RGB chunks, in order; "
           "return the same shape (uint8, or finite floats that are rounded and clipped to 0..255).",
    "ctx": {"params": "the validated params", "rng": "numpy Generator seeded per chunk: the only randomness",
            "fps": "float", "t": "seconds per frame (array)", "progress": "0..1 over the whole clip (array)",
            "beat_phase": "0..1 since the last beat (array)", "size": "(width, height)",
            "state": "dict carried between chunks, <= 64 MB of numpy arrays and scalars",
            "frame_index": "absolute frame numbers (array)", "frames": "total frames", "chunk": "chunk number"},
    "imports": ["numpy", "cv2", "math", "functools", "itertools"],
    "denied": "files, network, processes, introspection, dunders, eval/exec/open/getattr, np.load/save, "
              "cv2.imread/imwrite/VideoCapture/dnn; at most 400 lines and 32 KB",
    "determinism": "every preview runs twice in fresh sandboxes and must match bit for bit; filters must not "
                   "depend on time or state",
    "cost": "the measured per-frame time is scaled to 1080x1920 and held to the same caps as Tier 1; "
            "vectorise with numpy/cv2 instead of per-pixel Python loops",
}


def _source(engine, source, tier2_reason=None):
    """Only runtime-selected filenames are possible, including invalid G0 drafts."""
    if engine == "svg":
        value = _SVG.model_validate(source)
        return {"template.json": canonical_json(value.template), "template.svg": value.svg.encode()}
    if engine == "python":
        value = _Python.model_validate(source)
        return {"processor.py": value.code.encode(),
                "tier2.json": canonical_json({"api": 1, "reason": tier2_reason or ""})}
    return {PAYLOAD_FILES[engine]: canonical_json(source)}


def _successful_numeric(report, digest):
    if not isinstance(report, dict) or report.get("content_sha256") != digest:
        raise LibraryError("validation content hash does not identify this draft")
    gates = report.get("gates")
    return isinstance(gates, dict) and all(isinstance(gates.get(f"G{i}"), dict) and
                                         gates[f"G{i}"].get("passed") is True for i in range(10))


def _worked_examples(kind, engine):
    """Copyable static-valid starting points; no example claims measured gate approval."""
    def graph(filter_name, options, transition=False):
        return {"engine": "graph", "inputs": 2 if transition else 1, "frames": "same",
                "nodes": [{"id": "tone", "filter": filter_name, "params": options,
                           "in": ["in0", "in1"] if transition else ["in0"]}], "out": "tone"}

    def example(name, description, payload):
        return {"description": description, "draft": {
            "kind": kind, "engine": engine, "name": name, "description": description,
            "payload": payload}}

    if kind == "transition" and engine in {"graph", "xfade-expr"}:
        rows = [
            ("linear-dissolve", "Blend outgoing A at p=0 into incoming B at p=1.", "A*(1-p)+B*p"),
            ("eased-dissolve", "Smoothstep progress softens the start and end of a dissolve.",
             "lerp(A,B,p*p*(3-2*p))"),
            ("soft-wipe", "A soft left-to-right wipe in resolution-independent X/W coordinates.",
             "lerp(A,B,clip((p*1.1-X/W)/0.1,0,1))"),
        ]
        return [example(name, description, {"engine": engine, "expr": expr} if engine == "xfade-expr" else
                        graph("xfade", {"transition": "custom", "expr": {"expr": expr}}, True))
                for name, description, expr in rows]
    if engine == "graph":
        rows = {
            "effect": [
                ("brightness-envelope", "A gentle brightness lift that rises and falls across the clip.",
                 "eq", {"brightness": {"expr": "0.03*sin(3.141592653589793*clip_p)"}}),
                ("saturation-envelope", "A modest saturation swell over normalized clip progress.",
                 "eq", {"saturation": {"expr": "1+0.08*sin(3.141592653589793*clip_p)"}}),
                ("vignette-envelope", "A subtle vignette envelope driven by clip progress.",
                 "vignette", {"angle": {"expr": "0.3*sin(3.141592653589793*clip_p)"}}),
            ],
            "filter": [
                ("gentle-contrast", "A stateless per-frame contrast lift.", "eq", {"contrast": 1.05}),
                ("gentle-saturation", "A modest stateless saturation boost.", "eq", {"saturation": 1.08}),
                ("soft-detail", "A small per-frame blur; inspect edge detail before use.", "gblur", {"sigma": 1.}),
            ],
            "look": [
                ("clean-contrast", "A static contrast adjustment baked into a 33-cubed LUT.", "eq", {"contrast": 1.05}),
                ("warm-shadows", "A small static red lift in shadows.", "colorbalance", {"rs": .03}),
                ("soft-red-curve", "A mild static red-channel midtone lift.", "curves",
                 {"r": [[0, 0], [.5, .52], [1, 1]]}),
            ],
        }.get(kind, [])
        return [example(name, description, graph(filter_name, options))
                for name, description, filter_name, options in rows]
    if engine == "python":
        body = {"transition": "    p = ctx.progress[:, None, None, None]\n    return a * (1 - p) + b * p\n",
                "effect": "    out = frames.astype(np.float32)\n    gain = 1 + 0.1 * np.sin(np.pi * ctx.progress)\n"
                          "    return out * gain[:, None, None, None]\n",
                "filter": "    gray = np.stack([cv2.cvtColor(f, cv2.COLOR_RGB2GRAY) for f in frames])\n"
                          "    edges = np.stack([cv2.Canny(g, 60, 140) for g in gray])\n"
                          "    return np.maximum(frames, edges[..., None])\n"}[kind]
        signature = "transition(a, b, ctx)" if kind == "transition" else "process(frames, ctx)"
        code = f"import numpy as np\nimport cv2\n\nAPI = 1\n\n\ndef {signature}:\n{body}"
        return [{"description": "A minimal processor to copy (still needs a tier2_reason).",
                 "draft": {"kind": kind, "engine": "python", "name": f"tier2-{kind}-example",
                           "payload": {"code": code}, "tier2_reason": "example only"}}]
    if kind == "sound":
        return [example(name, description, patch) for name, description, patch in _sound_examples()]
    if kind == "recipe" and engine == "macro":
        share = {"type": "number", "default": .4, "min": .2, "max": .6, "unit": "share",
                 "doc": "share of the clip played slowly"}
        rows = [
            ("ramp-push", "Slow the first part of a clip, then rush to the cut, with a slow optical push.",
             {"slots": ["a"], "ops": [
                 {"op": "set_speed", "slot": "a", "segments": [
                     {"from": "in", "to": "in + share*dur*0.5", "speed": 0.5},
                     {"from": "in + share*dur*0.5", "to": "out", "speed": 1.5}]},
                 {"op": "set_camera_hint", "slot": "a", "push_in": 0.08}]}, {"share": share}),
            ("whip-pair", "Whip from one view to the next of the same ride, ducking the music under it.",
             {"slots": ["a", "b"], "ops": [
                 {"op": "set_transition", "into_slot": "b", "use": {"ref": "whip@1", "params": {"direction": "$dir"}},
                  "beats": 0.25},
                 {"op": "duck", "from": "start_b - beat_period/2", "to": "start_b + beat_period/2", "gain_db": -4}]},
             {"dir": {"type": "enum", "default": "right", "choices": ["left", "right"]}}),
            ("drop-flash", "Land a clip on the drop with a brief flash and a quarter-beat zoom into it.",
             {"slots": ["a", "b"], "ops": [
                 {"op": "add_effect", "slot": "b", "use": {"ref": "flash@1"}},
                 {"op": "set_transition", "into_slot": "b", "use": {"ref": "zoom@1"}, "beats": 0.25}]}, {}),
        ]
        return [{"description": d, "draft": {"kind": kind, "engine": engine, "name": n, "description": d,
                                             "payload": m, "params": prm}} for n, d, m, prm in rows]
    if kind == "format" and engine == "format":
        return [example("three-act", "Setup, turn, payoff: the turn is one clip entered by a strong transition.",
                        {"sections": [
                            {"name": "setup", "share": 0.4, "clips": [1, 4], "transitions": ["cut", "dissolve"]},
                            {"name": "turn", "share": 0.2, "clips": [1, 2], "transitions_any": ["whip", "zoom", "asset"]},
                            {"name": "payoff", "share": 0.4, "clips": [1, 4], "music_end": "phrase"}],
                         "fits": {"min_s": 10, "max_s": 45, "moods": ["cinematic"]}})]
    if kind == "look" and engine == "look":
        return [example(name, description, {"name": name, "colour": colour}) for name, description, colour in [
            ("clean-look", "A restrained contrast lift baked into a static LUT.", {"eq": {"contrast": 1.05}}),
            ("warm-look", "A gentle warm shadow balance.", {"colorbalance": {"shadows": {"r": .03}}}),
            ("vivid-look", "A modest colour saturation lift.", {"eq": {"saturation": 1.08}}),
        ]]
    return []


def _sound_examples():
    noise = {"id": "n", "node": "noise", "params": {"color": "pink"}}
    return [
        ("soft-whoosh", "Band-passed pink noise swelling to its middle and away: peak it on a cut (len_s param).",
         {"length": {"param": "len_s"}, "nodes": [
             noise, {"id": "fc", "node": "sweep", "params": {"from": 400, "to": 4000, "shape": "exp", "end": 0.5}},
             {"id": "bp", "node": "biquad", "params": {"type": "bp", "cutoff": {"node": "fc"}, "q": 0.9}, "in": ["n"]},
             {"id": "e", "node": "env", "params": {"times": "share", "attack": 0.5, "release": 0.5, "curve": 3},
              "in": ["bp"]}], "out": "e"}),
        ("deep-thump", "A falling sine with an exponential decay: starts on its first sample (align start).",
         {"length": 0.8, "nodes": [
             {"id": "f", "node": "sweep", "params": {"from": 110, "to": 40, "shape": "exp", "end": 0.3}},
             {"id": "o", "node": "osc", "params": {"wave": "sine", "freq": {"node": "f"}}},
             {"id": "e", "node": "env", "params": {"mode": "exp", "attack": 0.002, "tau": 0.25}, "in": ["o"]}],
          "out": "e"}),
        ("beat-riser", "Noise opening up over a beat-length (len_beats param) and ending on its last sample.",
         {"length": {"param": "len_beats"}, "length_unit": "beats", "nodes": [
             noise, {"id": "fc", "node": "sweep", "params": {"from": 300, "to": 6000, "shape": "exp"}},
             {"id": "bp", "node": "biquad", "params": {"type": "bp", "cutoff": {"node": "fc"}, "q": 1.4}, "in": ["n"]},
             {"id": "e", "node": "env", "params": {"times": "share", "attack": 0.96, "release": 0.04, "curve": 4},
              "in": ["bp"]}], "out": "e"}),
    ]


class AuthoringSession:
    def __init__(self, root, library, config=None, *, scope_id, allowed_kinds, call_id="default",
                 invention=None, provenance=None, previewer=None, validator=None, reel_previewer=None,
                 budget_authorizer=None):
        from editz.config import LibraryConfig
        if not isinstance(scope_id, str) or not 1 <= len(scope_id) <= 500 or not isinstance(call_id, str) or not 1 <= len(call_id) <= 500:
            raise LibraryError("stable scope_id and call_id must be bounded nonempty strings")
        self.allowed_kinds = frozenset(allowed_kinds)
        if not self.allowed_kinds or self.allowed_kinds - ENGINES.keys():
            raise LibraryError("only v0.7 authoring kinds are allowed")
        self.library, self.config = library, config
        self.library_config = getattr(config, "library", None) or (config if isinstance(config, LibraryConfig) else LibraryConfig())
        level = invention if invention is not None else self.library_config.invent
        if level not in LEVELS:
            raise LibraryError("invalid invention level")
        self.invention = LEVELS[min(LEVELS.index(level), LEVELS.index(self.library_config.invent_max))]
        count, per_kind = {"off": (0, 0), "low": (1, 1), "normal":
                           (self.library_config.budget.max_new_assets, self.library_config.budget.max_new_per_kind),
                           "bold": (6, 3)}[self.invention]
        self.limits = {"invention": self.invention, "assets": count, "per_kind": per_kind,
                       "drafts": min(6, self.library_config.authoring.max_drafts_per_asset),
                       "previews": min(12, self.library_config.authoring.max_previews_per_call)}
        fx = getattr(config, "fx", None)
        self.tier2 = bool(fx is not None and fx.enabled)
        if self.tier2:  # only Tier 2 scopes carry the key, so sessions saved before v0.10 resume unchanged
            self.limits["tier2"] = True
        self.provenance = provenance if isinstance(provenance, Provenance) else Provenance.model_validate(provenance or {"origin": "agent"})
        if self.provenance.origin == "builtin":
            raise LibraryError("authoring cannot claim builtin provenance")
        self.previewer, self.validator = previewer, validator
        self.reel_previewer, self.budget_authorizer = reel_previewer, budget_authorizer
        self.scope_id, self.call_id = scope_id, call_id
        self.root = _root(Path(root))
        _mkdir(self.root)
        self.session_dir = self.root / hashlib.sha256(scope_id.encode()).hexdigest()[:32]
        _mkdir(self.session_dir)
        with self._locked():
            pass

    @contextmanager
    def _locked(self):
        parent = _directory(self.session_dir)
        try:
            try:
                fd = os.open(".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=parent)
            except OSError as exc:
                raise LibraryError("unsafe authoring lock") from exc
            try:
                _regular(os.fstat(fd), ".lock")
                fcntl.flock(fd, fcntl.LOCK_EX)
                files = list(_walk(self.session_dir))
                if len(files) > 10000 or sum(p.stat().st_size for p in files) > self.library_config.max_bytes:
                    raise LibraryError("authoring session storage cap exceeded")
                state_file = self.session_dir / "state.json"
                if state_file.exists():
                    state = _json(state_file)
                    if not isinstance(state, dict) or set(state) != {"version", "scope", "limits", "drafts", "previews", "digests"} or state["version"] != 1:
                        raise LibraryError("corrupt authoring state")
                    if state["scope"] != self.scope_id or state["limits"] != self.limits:
                        raise LibraryError("authoring scope limits changed; resume the original scope configuration")
                    if not all(isinstance(state[k], dict) for k in ("drafts", "previews", "digests")):
                        raise LibraryError("corrupt authoring counters")
                    audit = _read(self.session_dir / "attempts.jsonl", MAX_AUDIT)
                    try:
                        if audit and not audit.endswith(b"\n"):
                            raise ValueError("truncated record")
                        for line in audit.splitlines():
                            if not isinstance(json.loads(line), dict):
                                raise ValueError("non-object record")
                    except ValueError as exc:
                        raise LibraryError("corrupt authoring audit") from exc
                else:
                    if any(p.name not in {".lock", ".tmp-"} for p in files):
                        raise LibraryError("authoring state is missing from an existing session")
                    state = {"version": 1, "scope": self.scope_id, "limits": self.limits,
                             "drafts": {}, "previews": {}, "digests": {}}
                    _write(self.session_dir / "attempts.jsonl", b"")
                    _write_json(state_file, state)
                _mkdir(self.session_dir / "drafts")
                # A crash after directory rename but before state write must not lose the draft charge.
                for folder in sorted((self.session_dir / "drafts").iterdir()):
                    if not re.fullmatch(r"d-[0-9a-f]{32}", folder.name):
                        raise LibraryError("unrecognized draft directory")
                    if folder.name not in state["drafts"]:
                        state["drafts"][folder.name] = _json(folder / "record.json")
                _write_json(state_file, state)
                yield state
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)
        finally:
            os.close(parent)

    def _persist(self, state, action, draft_id=None, **fields):
        _write_json(self.session_dir / "state.json", state)
        entry = {"at": datetime.now(UTC).isoformat(), "action": action, "call_id": self.call_id,
                 "draft_id": draft_id, **fields}
        raw = canonical_json(entry) + b"\n"
        path = self.session_dir / "attempts.jsonl"
        if len(_read(path, MAX_AUDIT)) + len(raw) > MAX_AUDIT:
            raise LibraryError("authoring audit cap exceeded")
        parent = _directory(self.session_dir)
        try:
            fd = os.open(path.name, os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            try:
                _regular(os.fstat(fd), path.name)
                with os.fdopen(fd, "ab", closefd=False) as stream:
                    stream.write(raw)
                    stream.flush()
                    os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            os.close(parent)

    def _permit(self, kind, engine=None):
        if kind not in self.allowed_kinds:
            raise LibraryError(f"authoring kind {kind} is not allowed for this role")
        if engine is not None and engine not in ENGINES[kind]:
            raise LibraryError(f"unsupported {kind}/{engine} authoring engine")
        if engine == "python" and not self.tier2:
            raise LibraryError("Tier 2 (engine python) is off for this run; use a Tier 1 engine")

    def _charge(self, records):
        """Assets counted against the invention budget; a Tier 2 asset counts double (spec §11.1)."""
        return sum(2 if r.get("tier") == 2 else 1 for r in records)

    def _cfg(self):
        from editz.fx.render import settings
        from editz.fx.cost import coefficients_for
        # LibraryConfig alone supplies quota settings; full Config also supplies rendering/fonts.
        base = self.config if hasattr(self.config, "library") else None
        return settings(base).model_copy(update={"dependency_resolver": self.library.get,
                                                 "coefficients": coefficients_for(self.library.root, self.library.overlay)})

    def schema(self, kind, engine):
        args = SchemaArgs(kind=kind, engine=engine)
        self._permit(args.kind, args.engine)
        from editz.fx.expr import ARITIES, VARIABLES, MAX_LENGTH, MAX_NODES, MAX_DEPTH
        from editz.fx.graph import Graph
        from editz.fx.whitelist import WHITELIST
        from editz.graphics import TemplateSpec
        from editz.looks import Look
        from editz.sfx import NODES, Patch
        from editz.assetlib.recipes import FormatSpec, Macro
        model = {"graph": Graph, "xfade-expr": _Xfade, "look": Look, "svg": _SVG, "python": _Python,
                 "synth": Patch, "macro": Macro, "format": FormatSpec}[engine]
        result = {"kind": kind, "engine": engine, "schema": model.model_json_schema(),
                  "functions": {k: list(v) for k, v in ARITIES.items()},
                  "variables": {k: sorted(v) for k, v in VARIABLES.items()},
                  "expression_limits": {"length": MAX_LENGTH, "nodes": MAX_NODES, "depth": MAX_DEPTH}}
        if engine == "macro":
            from editz.assetlib.recipes import CLIP_VARS, GLOBAL_VARS
            result["timing_variables"] = {"per_slot": list(CLIP_VARS), "suffixed": "in_<slot>, ..., end_<slot>",
                                          "global": list(GLOBAL_VARS)}
            result["rules"] = ("Ops change only today's primitives. Expansion keeps every cut: set_speed re-solves "
                               "the clip's out point; a trim must keep the clip's length. Every op `use` must be "
                               "listed in requires (left empty, editz pins them for you). A param value \"$name\" "
                               "passes the recipe's param `name` to a use.")
        if engine == "graph":
            result["filters"] = {name: asdict(rule) for name, rule in WHITELIST.items()}
        if engine == "svg":
            result["template_schema"] = TemplateSpec.model_json_schema()
        if engine == "python":
            result = {"kind": kind, "engine": engine, "schema": model.model_json_schema(), "tier2": TIER2_GUIDE,
                      "rule": "Use Tier 2 only when no Tier 1 graph or expression can express the idea; state why "
                              "in tier2_reason (at most 300 characters). It counts double against the budget."}
        if engine == "synth":
            from editz.sfx import MAX_NODES, MAX_S, MIN_S, SR, TRUE_PEAK_DB
            for key in ("functions", "variables", "expression_limits"):
                result.pop(key)
            result["nodes"] = {name: {"inputs": list(spec["in"]), "params": {
                p: {"type": kind, "bounds": list(bounds), "default": default, "control": control}
                for p, (kind, bounds, default, control) in spec["params"].items()}} for name, spec in NODES.items()}
            result["rules"] = (f"48 kHz, {MIN_S:g}..{MAX_S:g} s, at most {MAX_NODES} nodes listed inputs-first; a value "
                               "is a literal, {\"param\": name, \"mul\", \"add\"} or, for a control param, "
                               "{\"node\": <earlier sweep id>}; noise is seeded by editz; the output is normalised "
                               f"to level_db and kept under {TRUE_PEAK_DB:g} dBTP; declare len_s (unit s) or "
                               "len_beats (unit beats, with length_unit beats) as a number param.")
        examples = _worked_examples(kind, engine)
        if examples:
            result["examples"] = examples
            result["example_note"] = ("Copy a draft as a starting point, prefer reuse or fork, then run preview, "
                                      "validation and controller visual QA; examples do not imply gate approval.")
        return result

    def draft(self, **kwargs):
        return self._draft(DraftArgs(**kwargs))

    def _draft(self, args, parent=None):
        self._permit(args.kind, args.engine)
        identity = hashlib.sha256(canonical_json({"args": args.model_dump(mode="json"), "parent": parent})).hexdigest()
        draft_id = "d-" + identity[:32]
        with self._locked() as state:
            if draft_id in state["drafts"]:
                self._info(state, draft_id)
                return state["drafts"][draft_id]["draft_result"]
            count = sum(record["name"] == args.name for record in state["drafts"].values())
            if count >= self.limits["drafts"]:
                raise LibraryError("per-asset draft budget exhausted")
            if self.invention == "off":
                raise LibraryError("invention is off; reuse library assets")
            payload = _source(args.engine, args.payload, args.tier2_reason)
            provenance = self.provenance.model_copy(update={"parent": parent}) if parent else self.provenance
            if not provenance.request:
                provenance = provenance.model_copy(update={"request": (args.description or args.title or args.name)[:500]})
            tier = 2 if args.engine == "python" else 1
            manifest = Manifest(schema_version=1, kind=args.kind, name=args.name, version=1, tier=tier,
                                engine=args.engine, title=args.title or args.name, description=args.description,
                                params=args.params, tags=args.tags, moods=args.moods, requires=args.requires,
                                constraints=args.constraints, provenance=provenance, created=datetime.now(UTC),
                                content_sha256="0" * 64, cost=CostEstimate(cost_class=1, est_ms_per_frame_1080=1.0))
            errors = []
            if args.kind == "look" and args.params:
                errors.append("look tunables require a later runtime LUT adapter")
            if args.kind == "recipe" and not args.requires:
                try:  # pin the assets the ops use; the agent never has to spell hashes
                    from editz.assetlib.recipes import Macro, macro_requires
                    used = macro_requires(Macro.model_validate_json(payload["macro.json"]))
                    manifest = manifest.model_copy(update={"requires": sorted({ref for _, ref in used})})
                except ValueError as exc:
                    errors.append(str(exc)[:2000])
            if args.kind in TIMELINE_KINDS:  # packaged built-ins a recipe uses are seeded on first use
                from editz.assetlib.builtins import get_or_seed, shared
                for ref in manifest.requires:
                    try:
                        get_or_seed(shared(self.library), ref)
                    except (ValueError, OSError):
                        pass  # pin_dependencies reports it
            try:
                manifest = self.library.pin_dependencies(manifest)
            except (ValueError, OSError) as exc:
                errors.append(str(exc)[:2000])
            manifest = manifest.model_copy(update={"content_sha256": content_sha256(manifest, payload)})
            if not errors and args.kind in TIMELINE_KINDS:
                from editz.assetlib.macro_validation import validate_macro_asset
                report = validate_macro_asset(manifest, payload)
                for gate in ("G0", "G8"):
                    if not report["gates"][gate]["passed"]:
                        errors.append(f"{gate}: " + str(report["gates"][gate].get("reason") or
                                                         report["gates"][gate].get("samples"))[:2000])
            elif not errors:
                try:
                    if args.kind == "sound":
                        from editz.fx.sound import REFERENCE_BPM, prepare_sound
                        from editz.sfx import check_patch
                        _, patch, _ = prepare_sound(manifest, payload)
                        check_patch(patch, resolve_params(manifest.params, {}), REFERENCE_BPM)
                    else:
                        from editz.fx.render import prepare_asset
                        result = prepare_asset(manifest, payload, self._cfg())
                        manifest = manifest.model_copy(update={"cost": result[4]})
                except (ValueError, OSError, KeyError, TypeError, RuntimeError, GraphicsError) as exc:
                    errors.append(str(exc)[:2000])
            result = {"draft_id": draft_id, "content_sha256": manifest.content_sha256, "errors": errors}
            record = {"kind": args.kind, "name": args.name, "status": "draft", "draft_result": result,
                      "request_id": None, "qa": None, "result": None}
            if tier == 2:
                record["tier"] = 2
            staging = Path(tempfile.mkdtemp(prefix=".draft-", dir=self.session_dir))
            for name, raw in payload.items():
                _write(staging / "payload" / name, raw)
            _write_json(staging / "record.json", record)
            _write_json(staging / "manifest.json", manifest.model_dump(mode="json"))
            _rename(staging, self.session_dir / "drafts" / draft_id)
            state["drafts"][draft_id] = record
            self._persist(state, "draft", draft_id, content_sha256=manifest.content_sha256, errors=errors)
            return result

    def _info(self, state, draft_id):
        ValidateArgs(draft_id=draft_id)
        if draft_id not in state["drafts"]:
            raise LibraryError("unknown draft_id in this authoring scope")
        record = state["drafts"][draft_id]
        self._permit(record["kind"])
        folder = self.session_dir / "drafts" / draft_id
        data = folder / "prepared" if (folder / "prepared").exists() else folder
        manifest = Manifest.model_validate_json(_read(data / "manifest.json"))
        payload = _payload(data / "payload")
        try:
            verify_content(manifest, payload)
        except ValueError as exc:
            raise LibraryError(f"draft content hash mismatch: {exc}") from exc
        report = _json(folder / "validation.json") if (folder / "validation.json").exists() else None
        if report is not None:
            _successful_numeric(report, manifest.content_sha256)
        preview = self._load_preview(folder / "reference-preview", manifest.kind)
        keys = [k for k, _ in PREVIEW_FILES["sound" if manifest.kind == "sound" else "visual"]]
        return {"draft_id": draft_id, "manifest": manifest, "payload": payload, "validation": report,
                "report": report, "preview": preview,
                "previews": {k: getattr(preview, k) for k in keys} if preview else {},
                "status": record["status"], "errors": record["draft_result"]["errors"]}

    def draft_info(self, draft_id):
        with self._locked() as state:
            return self._info(state, draft_id)

    def _load_preview(self, folder, kind=None):
        from editz.fx.render import Preview
        from editz.fx.sound import SoundPreview
        if not (folder / "preview.json").exists():
            return None
        record = _json(folder / "preview.json")
        sound = kind == "sound"
        paths = {key: folder / name for key, name in PREVIEW_FILES["sound" if sound else "visual"]}
        for key, path in paths.items():
            if hashlib.sha256(_read(path, 64 * 1024 * 1024)).hexdigest() != record["hashes"][key]:
                raise LibraryError("preview integrity mismatch")
        if sound:
            return SoundPreview(paths["audio"], paths["waveform"], record["stats"])
        return Preview(**paths, stats=record["stats"])

    def _capture_preview(self, preview, workdir, folder, kind=None):
        raw = {}
        from editz.fx.sound import SoundPreview
        if isinstance(preview, SoundPreview):
            kind = "sound"
        for key, name in PREVIEW_FILES["sound" if kind == "sound" else "visual"]:
            path = Path(getattr(preview, key)).absolute()
            if not path.is_relative_to(workdir.absolute()) or ".." in path.parts:
                raise LibraryError("renderer preview escaped its private work directory")
            raw[key] = _read(path, 64 * 1024 * 1024)
            _write(folder / name, raw[key])
        _write_json(folder / "preview.json", {"hashes": {k: hashlib.sha256(v).hexdigest() for k, v in raw.items()},
                                               "stats": preview.stats})
        return self._load_preview(folder, kind)

    def preview(self, **kwargs):
        args = PreviewArgs(**kwargs)
        if args.on == "reel" and self.reel_previewer is None:
            raise LibraryError("on=reel requires the controller's reel preview callback")
        with self._locked() as state:
            if args.draft_id:
                info = self._info(state, args.draft_id)
                if info["errors"]:
                    raise LibraryError("draft has static errors")
                manifest, payload = info["manifest"], info["payload"]
            else:
                asset = self.library.get(args.ref)
                manifest, payload = asset.manifest, asset.payload()
            if manifest.kind in TIMELINE_KINDS:
                raise LibraryError(f"a {manifest.kind} has no picture; use recipe_expand_preview or check_plan")
            values = resolve_params(manifest.params, args.params)
            key = hashlib.sha256(canonical_json({"hash": manifest.content_sha256, "params": values,
                                                "on": args.on, "call": self.call_id})).hexdigest()
            folder = self.session_dir / "previews" / key
            if key in state["previews"]:
                cached = self._load_preview(folder, manifest.kind)
                if cached is not None:
                    return cached
                raise LibraryError("previous preview was interrupted or failed; charge remains consumed")
            used = sum(x["call_id"] == self.call_id for x in state["previews"].values())
            if used >= self.limits["previews"]:
                raise LibraryError("per-call preview budget exhausted")
            state["previews"][key] = {"call_id": self.call_id, "status": "running"}
            self._persist(state, "preview-start", args.draft_id, preview_key=key)
            from editz.fx.render import preview_asset
            if manifest.kind == "sound":
                if args.on == "reel":
                    raise LibraryError("a sound previews on its own (on=reference)")
                from editz.fx.sound import preview_sound

                def renderer(manifest, payload, workdir, config=None, params=None):
                    return preview_sound(manifest, payload, workdir, params=params)
            else:
                renderer = self.reel_previewer if args.on == "reel" else self.previewer or preview_asset
            with tempfile.TemporaryDirectory(prefix=".preview-", dir=self.session_dir) as temp:
                workdir = Path(temp)
                result = renderer(manifest, payload, workdir, config=self._cfg(), params=values)
                cached = self._capture_preview(result, workdir, folder)
            state["previews"][key]["status"] = "complete"
            self._persist(state, "preview-finish", args.draft_id, preview_key=key)
            return cached

    def _prepare_look(self, state, draft_id, info):
        """Freeze the derived cube before any measured gates; draft creation stays static."""
        if info["manifest"].kind != "look" or "look.cube" in info["payload"]:
            return info
        cfg = self._cfg()
        if info["manifest"].engine == "graph":
            from editz.fx.render import bake_graph_look
            cube = bake_graph_look(info["manifest"], info["payload"], config=cfg)
        else:
            from editz.looks import Look, colour_filter
            from editz.lut import bake_table, cube_text
            from editz.raster import run_bytes
            look = Look.model_validate_json(info["payload"]["look.json"])
            table = bake_table(colour_filter(look.colour), run=lambda cmd, timeout, stdin:
                               run_bytes(cmd, min(timeout, cfg.timeout_s), stdin))
            cube = cube_text(table, "editz-generated").encode()
        payload = info["payload"] | {"look.cube": cube}
        manifest = info["manifest"].model_copy(update={"content_sha256": content_sha256(info["manifest"], payload)})
        folder = self.session_dir / "drafts" / draft_id
        staging = Path(tempfile.mkdtemp(prefix=".look-", dir=self.session_dir))
        for name, raw in payload.items():
            _write(staging / "payload" / name, raw)
        _write_json(staging / "manifest.json", manifest.model_dump(mode="json"))
        _rename(staging, folder / "prepared")
        self._persist(state, "look-materialized", draft_id, content_sha256=manifest.content_sha256)
        return self._info(state, draft_id)

    def _validate(self, state, draft_id):
        info = self._info(state, draft_id)
        if info["validation"] is not None:
            return info["validation"]
        if info["errors"]:
            return {"content_sha256": info["manifest"].content_sha256, "passed": False, "flags": [],
                    "gates": {"G0": {"passed": False, "errors": info["errors"]}}}
        info = self._prepare_look(state, draft_id, info)
        from editz.fx.render import Preview
        from editz.fx.validation import validate_asset
        folder = self.session_dir / "drafts" / draft_id
        self._persist(state, "validate-start", draft_id)
        if info["manifest"].kind in TIMELINE_KINDS:
            from editz.assetlib.macro_validation import validate_macro_asset
            report = json.loads(canonical_json(validate_macro_asset(info["manifest"], info["payload"])))
            _write_json(folder / "validation.json", report)
            self._persist(state, "validate-finish", draft_id, numeric_passed=report["passed"])
            return report
        with tempfile.TemporaryDirectory(prefix=".validate-", dir=self.session_dir) as temp:
            workdir = Path(temp)
            report = (self.validator or validate_asset)(info["manifest"], info["payload"], workdir,
                                                       config=self._cfg(), qa=None)
            _successful_numeric(report, info["manifest"].content_sha256)
            # Even a privileged renderer callback cannot shortcut controller G10 here.
            report = json.loads(canonical_json(report))
            report["passed"] = False
            report.setdefault("gates", {})["G10"] = {"passed": False, "status": "pending", "reason": "controller visual QA required"}
            report["flags"] = [x for x in report.get("flags", []) if x != "qa-skipped"]
            if report.get("preview") and info["manifest"].kind == "sound":
                from editz.fx.sound import SoundPreview
                supplied = report["preview"]
                captured = self._capture_preview(SoundPreview(Path(supplied["audio"]), Path(supplied["waveform"]),
                                                              supplied.get("stats", {})), workdir,
                                                 folder / "reference-preview")
                report["preview"] = {"audio": str(captured.wav), "waveform": str(captured.waveform),
                                     "stats": captured.stats}
            elif report.get("preview"):
                supplied = report["preview"]
                preview = Preview(*(Path(supplied[k]) for k in ("video", "still", "sheet")), stats={})
                captured = self._capture_preview(preview, workdir, folder / "reference-preview")
                report["preview"] = {k: str(getattr(captured, k)) for k in ("video", "still", "sheet")}
            if info["manifest"].kind == "look" and "look.cube" in info["payload"]:
                from editz.assetlib.migrate import find_duplicate_look
                from editz.looks import Look
                from editz.lut import parse_cube
                look = (Look.model_validate_json(info["payload"]["look.json"]) if "look.json" in info["payload"]
                        else Look(name=info["manifest"].name))
                threshold = getattr(getattr(self.config, "looks", None), "dedupe_threshold", 1.0)
                duplicate = find_duplicate_look(self.library, parse_cube(info["payload"]["look.cube"].decode()),
                                                look.finish, threshold)
                if duplicate:
                    report["reuse_hint"] = {"ref": duplicate[0].ref, "distance": duplicate[1]}
            _write_json(folder / "validation.json", report)
        self._persist(state, "validate-finish", draft_id, numeric_passed=_successful_numeric(report, info["manifest"].content_sha256))
        return report

    def validate(self, draft_id):
        with self._locked() as state:
            return self._validate(state, draft_id)

    def _existing(self, manifest):
        for asset in self.library.list(kind=manifest.kind, include_unavailable=True):
            if asset.manifest.content_sha256 == manifest.content_sha256:
                return self.library.get(asset.ref)  # refuses rejected, deleted and transitively blocked copies
        return None

    def save(self, draft_id, request_id=None):
        args = SaveArgs(draft_id=draft_id, request_id=request_id)
        with self._locked() as state:
            info = self._info(state, args.draft_id)
            record = state["drafts"][draft_id]
            if record["request_id"] is not None and args.request_id != record["request_id"]:
                raise LibraryError("draft save request_id changed on replay")
            if record["result"] is not None:
                if record["result"].get("ref"):
                    self.library.get(record["result"]["ref"])
                return record["result"]
            existing = self._existing(info["manifest"])
            if existing:
                result = {"draft_id": draft_id, "status": "reused", "ref": existing.ref}
                record.update(status="reused", result=result, request_id=request_id)
                self._persist(state, "reuse", draft_id, ref=existing.ref)
                return result
            if not info["errors"]:
                # Derived look bytes can reveal exact reuse; never render measured gates when slots are spent.
                info = self._prepare_look(state, draft_id, info)
                existing = self._existing(info["manifest"])
                if existing:
                    result = {"draft_id": draft_id, "status": "reused", "ref": existing.ref}
                    record.update(status="reused", result=result, request_id=request_id)
                    self._persist(state, "reuse", draft_id, ref=existing.ref)
                    return result
                used = [r for r in state["drafts"].values() if r["status"] in {"pending_qa", "publishing", "published", "rejected"}]
                if (self._charge(used) + self._charge([record]) > self.limits["assets"]
                        or sum(r["kind"] == record["kind"] for r in used) >= self.limits["per_kind"]):
                    raise LibraryError("new-asset invention budget exhausted" +
                                       (" (a Tier 2 asset counts double)" if record.get("tier") == 2 else ""))
            report = self._validate(state, draft_id)
            info = self._info(state, draft_id)
            if not _successful_numeric(report, info["manifest"].content_sha256):
                return {"draft_id": draft_id, "status": "invalid", "ref": None, "validation": report}
            existing = self._existing(info["manifest"])
            if existing:
                result = {"draft_id": draft_id, "status": "reused", "ref": existing.ref}
                record.update(status="reused", result=result, request_id=request_id)
                self._persist(state, "reuse", draft_id, ref=existing.ref)
                return result
            used = [r for r in state["drafts"].values() if r["status"] in {"pending_qa", "publishing", "published", "rejected"}]
            if (self._charge(used) + self._charge([record]) > self.limits["assets"]
                    or sum(r["kind"] == record["kind"] for r in used) >= self.limits["per_kind"]):
                raise LibraryError("new-asset invention budget exhausted" +
                                   (" (a Tier 2 asset counts double)" if record.get("tier") == 2 else ""))
            if record["kind"] in TIMELINE_KINDS:  # no picture, no visual QA: G0/G8 passed, publish now
                if report.get("passed") is not True:
                    return {"draft_id": draft_id, "status": "invalid", "ref": None, "validation": report}
                asset = self.library.publish_global(info["manifest"], info["payload"], report)
                self.library.get(asset.ref)
                result = {"draft_id": draft_id, "status": "published", "ref": asset.ref}
                record.update(status="published", result=result, request_id=request_id)
                self._persist(state, "published", draft_id, ref=asset.ref)
                return result
            result = {"draft_id": draft_id, "status": "pending_qa", "ref": None}
            record.update(status="pending_qa", result=result, request_id=request_id)
            self._persist(state, "save-queued", draft_id, request_id=request_id, content_sha256=info["manifest"].content_sha256)
            return result

    def finalize(self, draft_id, qa_result, *, budget_token=None):
        """Controller-only method. Never bind this method or its token to an agent tool."""
        verdict = _QAResult.model_validate(qa_result).model_dump(mode="json", exclude_none=True)
        if verdict.get("skipped") and (self.budget_authorizer is None or self.budget_authorizer(budget_token) is not True):
            raise LibraryError("budget skip requires controller-verified exhausted-ledger authorization")
        with self._locked() as state:
            info = self._info(state, draft_id)
            record = state["drafts"][draft_id]
            if record["qa"] is not None and record["qa"] != verdict:
                raise LibraryError("final QA result cannot be rewritten")
            if record["status"] in {"published", "rejected", "reused"}:
                if record["result"].get("ref"):
                    self.library.get(record["result"]["ref"])
                return record["result"]
            if record["status"] not in {"pending_qa", "publishing"}:
                raise LibraryError("save must reserve this draft before final QA")
            if not _successful_numeric(info["validation"], info["manifest"].content_sha256):
                raise LibraryError("numeric validation gates must pass before final QA")
            if verdict["passed"]:
                self._existing(info["manifest"])  # owner review may have changed after the queued save
            record["qa"] = verdict
            report = info["validation"]
            report["gates"]["G10"] = verdict
            report["passed"] = verdict["passed"]
            if verdict.get("skipped"):
                report["flags"] = sorted(set(report.get("flags", [])) | {"qa-skipped"})
            _write_json(self.session_dir / "drafts" / draft_id / "validation.json", report)
            if not verdict["passed"]:
                result = {"draft_id": draft_id, "status": "rejected", "ref": None}
                record.update(status="rejected", result=result)
                self._persist(state, "qa-rejected", draft_id)
                return result
            record["status"] = "publishing"
            self._persist(state, "qa-passed", draft_id)
            names = PREVIEW_FILES["sound" if info["manifest"].kind == "sound" else "visual"]
            previews = {name: _read(info["previews"][key], 64 * 1024 * 1024) for key, name in names
                        if info["previews"].get(key) is not None}
            asset = self.library.publish_global(info["manifest"], info["payload"], report, previews=previews)
            self.library.get(asset.ref)  # publication must never advertise an unavailable object
            result = {"draft_id": draft_id, "status": "published", "ref": asset.ref}
            record.update(status="published", result=result)
            self._persist(state, "published", draft_id, ref=asset.ref)
            return result

    def fork(self, ref, name=None):
        args = ForkArgs(ref=ref, name=name)
        asset = self.library.get(args.ref)
        manifest, payload = asset.manifest, asset.payload()
        self._permit(manifest.kind, manifest.engine)
        reason = None
        if manifest.engine == "svg":
            source = {"template": json.loads(payload["template.json"]), "svg": payload["template.svg"].decode()}
        elif manifest.engine == "python":
            source = {"code": payload["processor.py"].decode()}
            reason = json.loads(payload["tier2.json"])["reason"]
        else:
            source = json.loads(payload[PAYLOAD_FILES[manifest.engine]])
        new_name = args.name or (manifest.name[:43].rstrip("-") + "-fork")
        if manifest.engine == "look":
            source["name"] = new_name
        elif manifest.engine == "svg":
            source["template"]["name"] = new_name
        return self._draft(DraftArgs(kind=manifest.kind, engine=manifest.engine, name=new_name, payload=source,
                                    params=manifest.params, tags=manifest.tags, moods=manifest.moods,
                                    description=manifest.description, title=manifest.title,
                                    requires=manifest.requires, constraints=manifest.constraints,
                                    tier2_reason=reason), parent=asset.ref)

    def show(self, ref, with_preview=False):
        args = ShowArgs(ref=ref, with_preview=with_preview)
        asset = self.library.get(args.ref)
        result = {"ref": asset.ref, "manifest": asset.manifest.model_dump(mode="json"), "validation": asset.validation,
                  "status": asset.status, "params": {k: v.model_dump(mode="json") for k, v in asset.manifest.params.items()}}
        if args.with_preview:
            path = asset.path / "previews" / ("waveform.png" if asset.manifest.kind == "sound" else "sheet.png")
            if path.exists():
                _read(path, 64 * 1024 * 1024)
                result["sheet"] = path
        return result

    def search(self, **kwargs):
        return self.library.search(**SearchArgs(**kwargs).model_dump())

    def snapshot_digest(self, key, *, kinds=None, tags=(), moods=(), text=None):
        if not isinstance(key, str) or not 1 <= len(key) <= 200:
            raise LibraryError("digest key must be bounded text")
        kinds = sorted(set(kinds if kinds is not None else self.allowed_kinds))
        query = {"kinds": kinds, "tags": list(tags), "moods": list(moods), "text": text}
        with self._locked() as state:
            old = state["digests"].get(key)
            if old:
                if old["query"] != query:
                    raise LibraryError("frozen digest query changed on resume")
                return old["rows"]
            rows = []
            for kind in kinds:
                limit = self.library_config.digest_limit
                ranked = self.search(kind=kind, tags=list(tags), moods=list(moods), text=text, limit=limit)
                seen = {row["ref"] for row in ranked}
                if len(ranked) < limit:
                    ranked.extend(row for row in self.search(kind=kind, limit=limit) if row["ref"] not in seen)
                rows.extend(ranked[:limit])
            # The very first prompt must have exactly the same numeric JSON spelling as a resumed one.
            rows = json.loads(canonical_json(rows))
            state["digests"][key] = {"query": query, "rows": rows}
            self._persist(state, "digest-frozen", key=key)
            return rows
