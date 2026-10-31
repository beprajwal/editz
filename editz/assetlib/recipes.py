"""Recipes and formats (spec §8.1): closed macro ops over today's plan primitives, and reel structure checks.

A recipe's `macro.json` names slots (bound to plan clips by a `RecipeUse`) and a list of ops from a closed set.
Op values are numeric expressions in the §6.1 grammar (parsed by editz.fx.expr, evaluated here, never by ffmpeg
or Python) over the recipe's params and the timing variables of its slots:

- `in`, `out`: the slot clip's authored source seconds; `dur`, `start`, `end`: its reel seconds (`start` and
  `end` are reel times of its first frame and its cut out); suffixed `in_<slot>` ... `end_<slot>` for any slot
- `beat_period`, `bpm`, `fps` (the reel's frame rate) and `reel_dur`

Expansion is a pure function of the authored plan, the pinned payloads and the timing (probe + beat grid). It
keeps every clip's frame count and therefore every cut: `set_speed` re-solves the clip's source out point so the
clip lasts as long as before, and a result that moves a cut is refused. At most one recipe sets a clip field
(speed, range, transition, effects, camera); a second one is an error, never a silent override.

A format's `format.json` is an ordered list of sections with duration shares, clip counts, required cues and
transition/recipe palettes; `check_format` reports every violation, one line per section problem.
"""
from collections.abc import Mapping
from dataclasses import dataclass, field
import math
from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from editz.assetlib.models import AssetName, ParamName, ShortText, Tag, parse_ref
from editz.assetlib.plan import AssetUse, SectionName, SlotName
from editz.fx.expr import BEAT_VARS, Node, parse_expr

STRICT = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
ALIASED = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False, populate_by_name=True)
MAX_OPS = 24
CLIP_VARS = ("in", "out", "dur", "start", "end")
GLOBAL_VARS = ("beat_period", "bpm", "fps", "reel_dur")
FIELDS = ("speed", "range", "transition", "effects", "camera")

Expr = Union[Annotated[str, StringConstraints(min_length=1, max_length=400)], int, float]


class ExpansionError(ValueError):
    """Every problem found, one line each (check_plan lists them separately)."""

    def __init__(self, problems: list[str]):
        self.problems = list(problems)
        super().__init__("; ".join(self.problems))


# ---- expressions -----------------------------------------------------------------------------------------


def _round(x):
    return math.floor(x + 0.5)


_FUNCTIONS = {
    "abs": abs, "ceil": math.ceil, "floor": math.floor, "round": _round, "trunc": math.trunc,
    "sqrt": math.sqrt, "exp": math.exp, "log": math.log, "sin": math.sin, "cos": math.cos, "tan": math.tan,
    "asin": math.asin, "acos": math.acos, "atan": math.atan, "atan2": math.atan2, "sinh": math.sinh,
    "cosh": math.cosh, "tanh": math.tanh, "hypot": math.hypot, "pow": math.pow, "mod": math.fmod,
    "sgn": lambda x: (x > 0) - (x < 0), "min": min, "max": max, "not": lambda x: float(x == 0),
    "eq": lambda a, b: float(a == b), "gt": lambda a, b: float(a > b), "gte": lambda a, b: float(a >= b),
    "lt": lambda a, b: float(a < b), "lte": lambda a, b: float(a <= b),
    "between": lambda x, a, b: float(a <= x <= b), "clip": lambda x, a, b: min(max(x, a), b),
    "lerp": lambda a, b, t: a + (b - a) * t, "squish": lambda x: 1 / (1 + math.exp(4 * x)),
    "gauss": lambda x: math.exp(-x * x / 2) / math.sqrt(2 * math.pi),
}


def _names(slots) -> set[str]:
    return {*CLIP_VARS, *(f"{v}_{s}" for s in slots for v in CLIP_VARS), *GLOBAL_VARS}


def parse(expr: Expr, names: set[str]):
    """Parse an op value; numbers stay numbers. Only the closed §6.1 grammar, no state or random slots."""
    if type(expr) in (int, float):
        if not math.isfinite(expr) or abs(expr) > 1e6:
            raise ValueError("recipe numbers must be finite and within ±1000000")
        return float(expr)
    if not isinstance(expr, str):
        raise ValueError("recipe values are numbers or expressions")
    tree = parse_expr(expr, "geometry", sorted(n for n in names if n not in BEAT_VARS), kind="effect")
    for node in tree.root.walk():
        if node.op == "call" and node.value in ("st", "ld", "random"):
            raise ValueError(f"{node.value}() is not allowed in recipes")
    return tree


def _eval(node: Node, env: Mapping[str, float]) -> float:
    if node.op == "number":
        return float(node.value)
    if node.op == "name":
        if node.value not in env:
            raise ValueError(f"{node.value} has no value here")
        return float(env[node.value])
    if node.op == "unary":
        return -_eval(node.args[0], env)
    if node.op == "binary":
        a, b = _eval(node.args[0], env), _eval(node.args[1], env)
        if node.value == "+":
            return a + b
        if node.value == "-":
            return a - b
        if node.value == "*":
            return a * b
        if node.value == "/":
            if b == 0:
                raise ValueError("division by zero")
            return a / b
        return math.pow(a, b)
    if node.value in ("if", "ifnot"):
        test = _eval(node.args[0], env) != 0
        if node.value == "ifnot":
            test = not test
        if test:
            return _eval(node.args[1], env)
        return _eval(node.args[2], env) if len(node.args) == 3 else 0.0
    fn = _FUNCTIONS.get(node.value)
    if fn is None:
        raise ValueError(f"{node.value}() is not allowed in recipes")
    return float(fn(*(_eval(a, env) for a in node.args)))


def evaluate(expr: Expr, env: Mapping[str, float]) -> float:
    tree = parse(expr, set(env))
    try:
        value = tree if isinstance(tree, float) else _eval(tree.root, env)
    except (ArithmeticError, ValueError) as e:
        raise ValueError(f"recipe expression {expr!r}: {e}") from e
    if not math.isfinite(value):
        raise ValueError(f"recipe expression {expr!r} is not finite")
    return value


# ---- macro.json ------------------------------------------------------------------------------------------


class MacroSegment(BaseModel):
    """Source seconds [from, to) at `speed`. The last segment's end is solved: the clip keeps its reel length."""

    model_config = ALIASED

    from_: Expr = Field(alias="from")
    to: Expr
    speed: Expr
    blend: Literal["auto", "none", "blend", "mci"] = "auto"


class SetSpeed(BaseModel):
    model_config = STRICT
    op: Literal["set_speed"]
    slot: SlotName
    segments: Annotated[list[MacroSegment], Field(min_length=1, max_length=4)]


class SetTransition(BaseModel):
    model_config = STRICT
    op: Literal["set_transition"]
    into_slot: SlotName
    use: AssetUse
    frames: Expr | None = None  # even, 2..30
    beats: Expr | None = None  # 0.125..2


class AddEffect(BaseModel):
    model_config = STRICT
    op: Literal["add_effect"]
    slot: SlotName
    use: AssetUse


class Trim(BaseModel):
    """Slip the clip in its source by beats; anything that changes its length is refused (cuts are kept)."""

    model_config = STRICT
    op: Literal["trim"]
    slot: SlotName
    in_delta_beats: Expr = 0
    out_delta_beats: Expr = 0


class AddCue(BaseModel):
    model_config = STRICT
    op: Literal["add_cue"]
    role: Literal["hook", "caption", "cta"]
    text_param: ParamName
    at: Expr
    dur: Expr
    style: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,31}$")] | None = None


class AddGraphic(BaseModel):
    model_config = STRICT
    op: Literal["add_graphic"]
    use: AssetUse
    at: Expr
    dur: Expr
    animation: Literal["none", "fade", "slide", "pop"] = "fade"


class AddSfx(BaseModel):
    model_config = STRICT
    op: Literal["add_sfx"]
    use: AssetUse
    at: Expr
    align: Literal["start", "peak", "end"] = "peak"
    gain_db: Expr = 0


class DuckOp(BaseModel):
    model_config = ALIASED
    op: Literal["duck"]
    from_: Expr = Field(alias="from")
    to: Expr
    gain_db: Expr = -12


class SetCameraHint(BaseModel):
    """Camera primitives and hints for one clip: `push_in` (0..0.3, a slow optical push), `planet` (open as a
    little planet: hold `hold_s`, unroll over `unroll_s` source seconds; ClipPlan.planet), and two hints to the
    Cameraman written into the clip's intent: `hold` (keep the view steady) and `roll` (lean the horizon by that
    many degrees, + anticlockwise, e.g. into a match cut)."""

    model_config = STRICT
    op: Literal["set_camera_hint"]
    slot: SlotName
    push_in: Expr | None = None
    hold: bool = False
    roll: Expr | None = None
    planet: bool = False
    hold_s: Expr = 0.5
    unroll_s: Expr = 1.5

    @model_validator(mode="after")
    def _one(self):
        if self.push_in is None and not self.hold and self.roll is None and not self.planet:
            raise ValueError("set_camera_hint needs push_in, hold, roll or planet")
        return self


Op = Annotated[Union[SetSpeed, SetTransition, AddEffect, Trim, AddCue, AddGraphic, AddSfx, DuckOp, SetCameraHint],
               Field(discriminator="op")]
USE_KINDS = {"set_transition": "transition", "add_effect": "effect", "add_graphic": "graphic", "add_sfx": "sound"}


class Macro(BaseModel):
    model_config = STRICT

    slots: Annotated[list[SlotName], Field(min_length=1, max_length=8)]
    ops: Annotated[list[Op], Field(min_length=1, max_length=MAX_OPS)]

    @model_validator(mode="after")
    def _slots(self):
        if len(set(self.slots)) != len(self.slots):
            raise ValueError("recipe slots must be unique")
        for op in self.ops:
            for slot in (getattr(op, "slot", None), getattr(op, "into_slot", None)):
                if slot is not None and slot not in self.slots:
                    raise ValueError(f"{op.op} uses undeclared slot {slot}")
        return self


def _exprs(op) -> list[tuple[str, Expr]]:
    out = []
    for name in ("frames", "beats", "in_delta_beats", "out_delta_beats", "at", "dur", "gain_db", "from_", "to",
                 "push_in", "roll") + (("hold_s", "unroll_s") if getattr(op, "planet", False) else ()):
        value = getattr(op, name, None)
        if value is not None:
            out.append((name, value))
    for seg in getattr(op, "segments", []):
        out += [("from", seg.from_), ("to", seg.to), ("speed", seg.speed)]
    return out


def check_macro(macro: Macro, manifest) -> None:
    """G0 for recipes: every expression parses over the declared names, uses are pinned requires of the right
    kind, text params exist. Raises ValueError."""
    names = _names(macro.slots) | set(manifest.params)
    clash = set(manifest.params) & (_names(macro.slots) | BEAT_VARS)
    if clash:
        raise ValueError(f"recipe params shadow timing variables: {', '.join(sorted(clash))}")
    required = {}
    for ref in manifest.requires:
        parsed = parse_ref(ref)
        required[f"{parsed.name}@{parsed.version}"] = ref
    for i, op in enumerate(macro.ops):
        for what, expr in _exprs(op):
            try:
                parse(expr, names)
            except ValueError as e:
                raise ValueError(f"op {i} ({op.op}) {what}: {e}") from e
        use = getattr(op, "use", None)
        if use is not None:
            if use.ref.startswith("new:"):
                raise ValueError(f"op {i} ({op.op}): recipes use library assets, not placeholders")
            if use.keyframes:
                raise ValueError(f"op {i} ({op.op}): keyframes are not supported inside recipes")
            base = use.ref.partition("#")[0]
            if base not in required:
                raise ValueError(f"op {i} ({op.op}): {use.ref} must be listed in the recipe's requires")
            for key, value in use.params.items():
                if isinstance(value, str) and value.startswith("$") and value[1:] not in manifest.params:
                    raise ValueError(f"op {i} ({op.op}): {key} passes unknown recipe param {value}")
        if op.op == "add_cue":
            spec = manifest.params.get(op.text_param)
            if spec is None or spec.type != "text":
                raise ValueError(f"op {i} (add_cue): text_param {op.text_param} must be a text param")


def macro_requires(macro: Macro) -> list[tuple[str, str]]:
    """(kind, name@version) each op uses: what a draft's `requires` must pin."""
    return [(USE_KINDS[op.op], op.use.ref.partition("#")[0]) for op in macro.ops if op.op in USE_KINDS]


# ---- format.json -----------------------------------------------------------------------------------------

Requirement = Literal["cue:hook", "cue:caption", "cue:cta", "graphic", "recipe"]
TransitionName = Annotated[str, StringConstraints(strict=True, pattern=r"^[a-z0-9][a-z0-9-]{0,47}$")]


class FormatSection(BaseModel):
    model_config = STRICT

    name: SectionName
    share: Annotated[float, Field(gt=0, le=1)]  # of the reel's duration, ±0.10
    clips: tuple[Annotated[int, Field(ge=1, le=200)], Annotated[int, Field(ge=1, le=200)]]  # min, max clips
    require: Annotated[list[Requirement], Field(max_length=5)] = []
    transitions: Annotated[list[TransitionName], Field(max_length=12)] = []  # the only ones allowed (empty: any)
    transitions_any: Annotated[list[TransitionName], Field(max_length=12)] = []  # at least one of these
    recipes_any: Annotated[list[AssetName], Field(max_length=12)] = []  # at least one recipe from this list
    on_drop: bool = False  # the section holds a drop of the track (checked when the track has drops)
    music_end: Literal["phrase", "downbeat"] | None = None  # the section (reel) ends on one
    doc: ShortText = ""

    @model_validator(mode="after")
    def _counts(self):
        if self.clips[0] > self.clips[1]:
            raise ValueError("section clips must be [min, max]")
        return self


class Fits(BaseModel):
    model_config = STRICT

    min_s: Annotated[float, Field(ge=1, le=600)] = 5.0
    max_s: Annotated[float, Field(ge=1, le=600)] = 90.0
    moods: Annotated[list[Tag], Field(max_length=8)] = []

    @model_validator(mode="after")
    def _order(self):
        if self.min_s > self.max_s:
            raise ValueError("fits.min_s must not exceed fits.max_s")
        return self


class FormatSpec(BaseModel):
    model_config = STRICT

    sections: Annotated[list[FormatSection], Field(min_length=1, max_length=8)]
    fits: Fits = Fits()

    @model_validator(mode="after")
    def _sections(self):
        names = [s.name for s in self.sections]
        if len(set(names)) != len(names):
            raise ValueError("section names must be unique")
        if abs(sum(s.share for s in self.sections) - 1) > 0.02:
            raise ValueError("section shares must add up to 1")
        return self


# ---- timing ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class TimingEnv:
    """What expansion may read besides the plan: probe (per source fps, frame count) and the track's beat grid."""

    sources: Mapping[str, object]  # source id -> editz.agents.cuts.SourceInfo
    bpm: float | None = None
    beats: tuple[float, ...] = ()
    downbeats: tuple[float, ...] = ()
    phrases: tuple[float, ...] = ()
    drops: tuple[float, ...] = ()
    base_blend: str = "none"
    slow_blend: str = "blend"

    @classmethod
    def from_beats(cls, info, sources, compose_cfg=None) -> "TimingEnv":
        extra = {"base_blend": compose_cfg.base_blend, "slow_blend": compose_cfg.slow_blend} if compose_cfg else {}
        if info is None:
            return cls(sources, **extra)
        return cls(sources, info.bpm, tuple(info.beats), tuple(info.downbeats), tuple(info.phrases),
                   tuple(info.drops), **extra)

    @property
    def beat_period(self) -> float:
        return 60.0 / self.bpm if self.bpm else 0.5

    def timings(self, plan):
        from editz.agents.cuts import reel_rate
        from editz.timeline import clip_frames, reel_timeline

        items = []
        for c in plan.clips:
            s = self.sources.get(c.source)
            if s is None:
                raise ValueError(f"clip {c.id}: source {c.source} has no probe data")
            f0, f1 = clip_frames(c, s.fps, s.frame_count)
            items.append((c, s.fps, f0, f1))
        return reel_timeline(items, reel_rate(plan, self.sources), self.base_blend, self.slow_blend)


def _variables(plan, slots: Mapping[str, str], params: Mapping[str, object], env: TimingEnv | None) -> dict:
    values = {name: float(v) for name, v in params.items() if type(v) in (int, float)}
    values["beat_period"] = env.beat_period if env else 0.5
    if env and env.bpm:
        values["bpm"] = env.bpm
    by_id = {c.id: c for c in plan.clips}
    spans = {}
    if env is not None:
        timings = env.timings(plan)
        spans = {t.clip_id: t for t in timings}
        values["fps"] = float(timings[0].out_fps)
        values["reel_dur"] = sum(t.duration_s for t in timings)
    for slot, cid in slots.items():
        clip = by_id[cid]
        if clip.in_s is not None:
            values[f"in_{slot}"], values[f"out_{slot}"] = clip.in_s, clip.out_s
        if cid in spans:
            t = spans[cid]
            values[f"start_{slot}"], values[f"end_{slot}"], values[f"dur_{slot}"] = t.start_s, t.end_s, t.duration_s
    return values


def _scoped(values: dict, slot: str | None) -> dict:
    if slot is None:
        return values
    return {**values, **{v: values[f"{v}_{slot}"] for v in CLIP_VARS if f"{v}_{slot}" in values}}


# ---- ops -------------------------------------------------------------------------------------------------


@dataclass
class Applied:
    """Provenance of expansion (expansion.json `ops`): which op of which recipe changed what."""

    claims: dict[tuple[str, str], str] = field(default_factory=dict)  # (clip id, field) -> owner
    ops: list[dict] = field(default_factory=list)
    deferred: list[dict] = field(default_factory=list)

    def claim(self, clip: str, name: str, owner: str) -> None:
        held = self.claims.get((clip, name))
        if held is not None and held != owner:
            raise ValueError(f"clip {clip} {name} is set by {held} and by {owner}; at most one recipe may set a "
                             "clip field")
        self.claims[(clip, name)] = owner


def _resolve_use(use: AssetUse, pinned: Mapping[str, str], params: Mapping[str, object]) -> AssetUse:
    """Pin the ref through the recipe's requires; a param value "$name" passes the recipe's param `name`."""
    ref = pinned.get(use.ref.partition("#")[0], use.ref)
    values = {k: (params[v[1:]] if isinstance(v, str) and v.startswith("$") and v[1:] in params else v)
              for k, v in use.params.items()}
    return AssetUse(ref=ref, params=values)


def _clip(plan, cid: str):
    return next(c for c in plan.clips if c.id == cid)


def _snap(t: float, fps: float) -> float:
    return math.floor(t * fps + 0.5) / fps


def _set_speed(plan, op: SetSpeed, cid: str, values: dict, env: TimingEnv | None):
    from editz.edit import SpeedSegment
    from editz.timeline import clip_frames, reel_timeline

    clip = _clip(plan, cid)
    if clip.in_s is None:
        raise ValueError(f"clip {cid}: recipes need in_s/out_s")
    if env is None:
        raise ValueError("set_speed needs the probe and beat grid (TimingEnv)")
    src = env.sources[clip.source]
    fps = float(src.fps)
    before = {t.clip_id: t for t in env.timings(plan)}[cid]
    segs = []
    for seg in op.segments:
        a, b = _snap(evaluate(seg.from_, values), fps), _snap(evaluate(seg.to, values), fps)
        # a boundary within a frame of the clip's in point is the in point (an off-grid in_s snaps below it)
        a, b = (clip.in_s if abs(x - clip.in_s) < 1 / fps else x for x in (a, b))
        speed = evaluate(seg.speed, values)
        if not 0.1 <= speed <= 4.0:
            raise ValueError(f"clip {cid}: speed {speed:g} is outside 0.1..4")
        segs.append([a, b, speed, seg.blend])
    if segs[0][0] < clip.in_s - 1e-9:
        raise ValueError(f"clip {cid}: a speed segment starts before the clip")
    for x, y in zip(segs, segs[1:]):
        if y[0] < x[1] - 1e-9:
            raise ValueError(f"clip {cid}: speed segments must be in order and not overlap")
    for a, b, _, _ in segs[:-1]:
        if b <= a:
            raise ValueError(f"clip {cid}: an empty speed segment")
    # Solve the last segment's end (the new out point) so the clip keeps its output frame count exactly.
    f_in = clip_frames(clip, fps, src.frame_count)[0]
    last_from = segs[-1][0]
    used = 0.0
    at = clip.in_s
    for a, b, speed, _ in segs[:-1]:
        used += (a - at) + (b - a) / speed
        at = b
    used += last_from - at
    guess = last_from + max(0.0, before.duration_s - used) * segs[-1][2]
    target = before.out_frames
    best = None
    for k in range(-6, 7):
        f1 = math.floor(guess * fps + 0.5) + k
        if f1 <= math.floor(last_from * fps + 0.5) or f1 > src.frame_count:
            continue
        out_s = f1 / fps
        trial_segs = [SpeedSegment(from_s=a, to_s=b, speed=s, blend=bl) for a, b, s, bl in segs[:-1]]
        trial_segs.append(SpeedSegment(from_s=last_from, to_s=out_s, speed=segs[-1][2], blend=segs[-1][3]))
        trial = clip.model_copy(update={"out_s": out_s, "speed": trial_segs})
        t = reel_timeline([(trial, src.fps, f_in, f1)], before.out_fps, env.base_blend, env.slow_blend)[0]
        if t.out_frames == target and (best is None or abs(f1 / fps - guess) < abs(best.out_s - guess)):
            best = trial
    if best is None:
        raise ValueError(f"clip {cid}: no source out point keeps the clip's {target} frames at these speeds "
                         f"(or the source ends at {src.frame_count / fps:.2f}s)")
    return best


def apply_op(plan, op, bind: Mapping[str, str], values: dict, env: TimingEnv | None, applied: Applied,
             owner: str, pinned: Mapping[str, str], params: Mapping[str, object], index: int):
    """Apply one evaluated op to `plan` (a ReelPlan, edited in place where possible); returns the plan.

    Shared with dynamic-role plan patches (spec §9.1), which bind each slot to its own clip id."""
    from editz.edit import Duck, Effects, Graphic, ReelPlan, TextCue, Transition

    slot = getattr(op, "slot", None) or getattr(op, "into_slot", None)
    cid = bind[slot] if slot is not None else None
    scoped = _scoped(values, slot)
    record = {"source": owner, "index": index, "op": op.op, "targets": []}

    def claim(name):
        applied.claim(cid, name, owner)
        record["targets"].append(f"clip:{cid}:{name}")

    if op.op == "set_speed":
        claim("speed")
        claim("range")
        new = _set_speed(plan, op, cid, scoped, env)
        plan.clips[[c.id for c in plan.clips].index(cid)] = new
        record["values"] = {"out_s": new.out_s, "speed": [s.model_dump(mode="json") for s in new.speed]}
    elif op.op == "trim":
        claim("range")
        clip = _clip(plan, cid)
        if clip.in_s is None:
            raise ValueError(f"clip {cid}: recipes need in_s/out_s")
        bp = values["beat_period"]
        fps = float(env.sources[clip.source].fps) if env else 1000.0
        d_in = _snap(evaluate(op.in_delta_beats, scoped) * bp, fps)
        d_out = _snap(evaluate(op.out_delta_beats, scoped) * bp, fps)
        if clip.speed and abs(d_in - d_out) > 1e-9:
            raise ValueError(f"clip {cid}: a sped clip can only be slipped (equal in and out deltas)")
        speed = [s.model_copy(update={"from_s": s.from_s + d_in, "to_s": s.to_s + d_in}) for s in clip.speed]
        new = clip.model_copy(update={"in_s": clip.in_s + d_in, "out_s": clip.out_s + d_out, "speed": speed})
        if new.in_s < 0:
            raise ValueError(f"clip {cid}: trim moves the clip before its source starts")
        plan.clips[[c.id for c in plan.clips].index(cid)] = new
        record["values"] = {"in_s": new.in_s, "out_s": new.out_s}
    elif op.op == "set_transition":
        claim("transition")
        use = _resolve_use(op.use, pinned, params)
        length = {}
        if op.frames is not None:
            length["frames"] = int(round(evaluate(op.frames, scoped) / 2) * 2)
        if op.beats is not None:
            length["beats"] = evaluate(op.beats, scoped)
        _clip(plan, cid).transition = Transition(type="asset", asset=use, **length)
        record["values"] = {"ref": use.ref, **length}
    elif op.op == "add_effect":
        claim("effects")
        clip = _clip(plan, cid)
        use = _resolve_use(op.use, pinned, params)
        fx = clip.effects or Effects()
        clip.effects = fx.model_copy(update={"stack": [*fx.stack, use]})
        record["values"] = {"ref": use.ref}
    elif op.op == "set_camera_hint":
        claim("camera")
        clip = _clip(plan, cid)
        if op.push_in is not None:
            amount = evaluate(op.push_in, scoped)
            fx = clip.effects or Effects()
            clip.effects = fx.model_copy(update={"push_in": amount})
            record["values"] = {"push_in": amount}
        notes = []
        if op.hold:
            notes.append("Hold the view steady.")
            record.setdefault("values", {})["hold"] = True
        if op.roll is not None:
            roll = evaluate(op.roll, scoped)
            if not -45 <= roll <= 45:
                raise ValueError(f"clip {cid}: roll {roll:g} is outside -45..45 degrees")
            notes.append(f"Lean the horizon {roll:+.0f} deg (roll).")
            record.setdefault("values", {})["roll"] = roll
        for note in notes:
            if note not in clip.intent:
                clip.intent = (clip.intent + " " + note).strip()[:300]
        if op.planet:
            from editz.edit import PlanetIntro
            intro = PlanetIntro(hold_s=evaluate(op.hold_s, scoped), unroll_s=evaluate(op.unroll_s, scoped))
            clip.planet = intro
            record.setdefault("values", {})["planet"] = intro.model_dump(mode="json")
    elif op.op == "add_cue":
        at, dur = evaluate(op.at, scoped), evaluate(op.dur, scoped)
        text = params[op.text_param]
        if not isinstance(text, str) or not text.strip():
            record["skipped"] = "empty text param"
        else:
            plan.cues.append(TextCue(role=op.role, text=text, start_s=at, end_s=at + dur, style=op.style))
            record["values"] = {"start_s": at, "end_s": at + dur}
    elif op.op == "add_graphic":
        at, dur = evaluate(op.at, scoped), evaluate(op.dur, scoped)
        use = _resolve_use(op.use, pinned, params)
        gparams = {k: v for k, v in use.params.items() if not isinstance(v, bool)}
        plan.graphics.append(Graphic(template=use.ref, params=gparams, start_s=at, end_s=at + dur,
                                     animation=op.animation))
        record["values"] = {"ref": use.ref, "start_s": at, "end_s": at + dur}
    elif op.op == "duck":
        a, b, gain = evaluate(op.from_, scoped), evaluate(op.to, scoped), evaluate(op.gain_db, scoped)
        plan.music.duck.append(Duck(start_s=a, end_s=b, gain_db=gain))
        record["values"] = {"start_s": a, "end_s": b, "gain_db": gain}
    elif op.op == "add_sfx":
        at, gain = evaluate(op.at, scoped), evaluate(op.gain_db, scoped)
        use = _resolve_use(op.use, pinned, params)
        cue = {"sound": use.model_dump(mode="json"), "at": at, "align": op.align, "gain_db": gain}
        if "sfx" in ReelPlan.model_fields:  # the sound bus (v0.9); until then the cue is recorded, not placed
            data = plan.model_dump(mode="json")
            data["sfx"] = [*data.get("sfx", []), cue]
            plan = ReelPlan.model_validate(data)
            record["values"] = cue
        else:
            record["deferred"] = "no sound bus in this editz"
            applied.deferred.append({"source": owner, "index": index, "cue": cue})
    applied.ops.append(record)
    return plan


def expand_recipe(plan, macro: Macro, bind: Mapping[str, str], params: Mapping[str, object],
                  pinned: Mapping[str, str], env: TimingEnv | None, applied: Applied, owner: str):
    missing = set(macro.slots) - set(bind)
    extra = set(bind) - set(macro.slots)
    if missing or extra:
        raise ValueError(f"{owner}: bind exactly the slots {', '.join(macro.slots)}")
    if len(set(bind.values())) != len(bind):
        raise ValueError(f"{owner}: bind each slot to a different clip")
    ids = [c.id for c in plan.clips]
    for op in macro.ops:
        if op.op == "set_transition" and ids.index(bind[op.into_slot]) == 0:
            raise ValueError(f"{owner}: slot {op.into_slot} is the first clip; nothing to transition from")
    # every op reads the timing of the plan as it was before this recipe (deterministic, order-independent)
    values = _variables(plan, bind, params, env)
    for i, op in enumerate(macro.ops):
        try:
            plan = apply_op(plan, op, bind, values, env, applied, owner, pinned, params, i)
        except ValueError as e:
            msg = str(e)
            raise ValueError(msg if msg.startswith(owner) or "at most one recipe" in msg
                             else f"{owner} op {i} ({op.op}): {msg}") from e
    return plan


def check_timing(before, after, env: TimingEnv) -> list[str]:
    """Recipes never move a cut or change the reel's frame count."""
    a, b = env.timings(before), env.timings(after)
    problems = []
    for x, y in zip(a, b):
        if x.out_frames != y.out_frames:
            problems.append(f"clip {x.clip_id}: expansion changed its length ({x.out_frames} -> {y.out_frames} "
                            "frames); recipes must keep every cut")
    return problems


# ---- format checks ---------------------------------------------------------------------------------------


def _transition_name(tr) -> str:
    if tr is None:
        return "cut"
    if tr.type == "asset" and tr.asset is not None:
        return parse_ref(tr.asset.ref).name
    return tr.type


def check_format(plan, spec: FormatSpec, env: TimingEnv | None, recipes: Mapping[str, str] | None = None,
                 sections=None) -> tuple[list[str], list[dict]]:
    """(problems, per-section report). `plan` is the expanded plan; `recipes` maps recipe use id -> name;
    `sections` are the authored SectionMarks (the expanded plan drops them)."""
    sections = list(sections if sections is not None else plan.sections)
    recipes = recipes or {}
    problems: list[str] = []
    report: list[dict] = []
    ids = [c.id for c in plan.clips]
    names = [s.name for s in spec.sections]
    if [m.name for m in sections] != names:
        return [f"format: sections must be {', '.join(names)} in this order (got "
                f"{', '.join(m.name for m in sections) or 'none'})"], report
    expected = 0
    for mark in sections:
        if ids.index(mark.first) != expected:
            problems.append(f"section {mark.name}: must start at clip {ids[expected] if expected < len(ids) else '?'}"
                            " (sections cover every clip, in order, without gaps)")
        expected = ids.index(mark.last) + 1
    if expected != len(ids):
        problems.append("format: the last section must end at the last clip")
    if problems:
        return problems, report
    timings = env.timings(plan) if env is not None else None
    total = sum(t.duration_s for t in timings) if timings else None
    has_text = bool(plan.cues)
    used = {}  # clip id -> recipe names binding it
    for rid, (name, clips) in recipes.items():
        for cid in clips:
            used.setdefault(cid, set()).add(name)
    for i, (mark, sec) in enumerate(zip(sections, spec.sections)):
        a, b = ids.index(mark.first), ids.index(mark.last)
        clips = plan.clips[a:b + 1]
        row = {"name": sec.name, "clips": [c.id for c in clips]}
        where = f"section {sec.name}"
        if not sec.clips[0] <= len(clips) <= sec.clips[1]:
            problems.append(f"{where}: {len(clips)} clips; the format wants {sec.clips[0]}-{sec.clips[1]}")
        start = end = None
        if timings:
            start, end = timings[a].start_s, timings[b].end_s
            share = (end - start) / total
            row.update(start_s=round(start, 4), end_s=round(end, 4), share=round(share, 4))
            if abs(share - sec.share) > 0.10 + 1e-9:
                problems.append(f"{where}: {share:.0%} of the reel; the format wants {sec.share:.0%} ±10%")
        trs = [_transition_name(c.transition) for c in clips[(1 if a == 0 else 0):]]
        if sec.transitions:
            bad = sorted({t for t in trs if t not in sec.transitions and not (t != "cut" and "asset" in
                          sec.transitions and t not in ("dissolve", "slide", "zoom", "blur", "whip"))})
            if bad:
                problems.append(f"{where}: transitions {', '.join(bad)} are not in its palette "
                                f"({', '.join(sec.transitions)})")
        if sec.transitions_any and not any(t in sec.transitions_any or (t not in ("cut", "dissolve", "slide",
                                           "zoom", "blur", "whip") and "asset" in sec.transitions_any)
                                           for t in trs):
            problems.append(f"{where}: needs one of the transitions {', '.join(sec.transitions_any)}")
        names_here = set().union(*(used.get(c.id, set()) for c in clips))
        if sec.recipes_any and not names_here & set(sec.recipes_any):
            problems.append(f"{where}: needs one of the recipes {', '.join(sec.recipes_any)}")
        for need in sec.require:
            if need.startswith("cue:"):
                role = need[4:]
                if not has_text:
                    continue  # a text-free reel (the brief's choice) waives cue requirements
                if timings and not any(c.role == role and start - 1e-6 <= c.start_s < end for c in plan.cues):
                    problems.append(f"{where}: needs a {role} cue")
            elif need == "graphic":
                if timings and not any(start - 1e-6 <= g.start_s < end for g in plan.graphics):
                    problems.append(f"{where}: needs a graphic")
            elif need == "recipe" and not names_here:
                problems.append(f"{where}: needs a recipe")
        if sec.on_drop and timings and env.drops:
            offset = plan.music.start_s
            if not any(start - 1e-6 <= d - offset < end for d in env.drops):
                problems.append(f"{where}: should hold the track's drop (move music.start_s or the section)")
        if sec.music_end and timings and i == len(spec.sections) - 1:
            grid = env.phrases if sec.music_end == "phrase" else env.downbeats
            if grid:
                t = end + plan.music.start_s
                near = min(abs(g - t) for g in grid)
                row["music_end_offset_s"] = round(near, 4)
                if near > env.beat_period / 2 + 1e-6:
                    problems.append(f"{where}: should end on a {sec.music_end} of the track ({near:.2f}s off)")
        report.append(row)
    if total is not None and not spec.fits.min_s - 1e-6 <= total <= spec.fits.max_s + 1e-6:
        problems.append(f"format: fits {spec.fits.min_s:g}-{spec.fits.max_s:g}s reels; this one is {total:.2f}s")
    return problems, report


def load_macro(payload: Mapping[str, bytes]) -> Macro:
    return Macro.model_validate_json(payload["macro.json"])


def load_format(payload: Mapping[str, bytes]) -> FormatSpec:
    return FormatSpec.model_validate_json(payload["format.json"])


def recipe_bindings(plan) -> dict[str, tuple[str, list[str]]]:
    return {u.id: (parse_ref(u.recipe.ref).name if not u.recipe.ref.startswith("new:") else u.recipe.ref,
                   list(u.bind.values())) for u in plan.recipes}
