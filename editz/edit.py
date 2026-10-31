"""The edit, as data: plan.json (ReelPlan) and camera.json (CameraFile) for one reel.

These are the schemas Plan 3's agents emit, so they are strict and versioned:
- every model forbids unknown keys and runs in pydantic's strict mode (no "1" for 1);
- files are always parsed as JSON text (model_validate_json), so arrays become tuples where a field is a tuple;
- `version` is a literal, bumped on any breaking change; `editz schema plan|camera` prints the JSON Schema.

Output formats (Plan 5) are additive and optional, so `version` stays 1: a plan without `aspect` is 9:16 only,
exactly as before. `aspect` is the format the edit is composed for, `formats` the extra ones made from the same
edit; a camera path may give `overrides` (other keyframes) for one format, and a cue's auto placement in each
extra format is kept in `placements`. An older editz refuses these keys (extra="forbid"): never a silent misread.

Times: clip in/out, speed segments and camera keyframes are SOURCE seconds (Plan 2b's contract); text cues and
ducking are REEL seconds (0 = first frame of the reel). Camera angles must be in "stitched" space: measured on
the final stitched range (`editz track --stitched`), never on a proxy (proxy angles are scouting hints only).
"""
import json
import math
import unicodedata
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator, model_validator

from editz.aspects import DEFAULT_ASPECT, Aspect
from editz.assetlib.models import AssetRef
from editz.assetlib.plan import AssetRequest, AssetUse, Invention, RecipeUse, SectionMark, check_requests
from editz.fsutil import write_json

STRICT = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

# Caps on what an agent-written file may hold (a runaway agent must not be able to make compose crawl).
MAX_CLIPS = MAX_CUES = 200
MAX_SPEED = MAX_DUCKS = 50
MAX_KEYFRAMES = 100_000
MAX_STYLES = 20
MAX_PLATFORMS = 8
MAX_SUBJECTS = 50
MAX_STAB_KEYS = 16
MAX_STAB_TEXT = 64
MAX_SECONDS = 86_400.0  # a day
MAX_FRAME = 10**9
MAX_FORMATS = 5  # extra output formats per plan
MAX_GRAPHICS = 20
MAX_GRAPHIC_PARAMS = 20
MAX_GRAPHIC_KEYFRAMES = 20
# Text length caps per role (characters); constants so a project can change them in one place.
TEXT_LIMITS: dict[str, int] = {"hook": 120, "caption": 240, "cta": 80}

ClipId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,31}$")]
SourceId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")]
StitchKey = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{16}$")]
StyleName = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,31}$")]
PlatformName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,31}$")]
LookName = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")]
Seconds = Annotated[float, Field(ge=0, le=MAX_SECONDS)]
FrameNo = Annotated[int, Field(ge=0, le=MAX_FRAME)]
Unit = Annotated[float, Field(ge=0, le=1)]
Role = Literal["hook", "caption", "cta"]
Align = Literal["left", "center", "right"]
Mode = Literal["auto", "top", "middle", "bottom"]
Ease = Literal["smooth", "ease", "linear", "hold"]
Blend = Literal["auto", "none", "blend", "mci"]


class EditError(Exception):
    pass


# ---- camera.json ------------------------------------------------------------------------------------------


class Keyframe(BaseModel):
    """Where the virtual camera looks at source time t. `ease` shapes the move from here to the next keyframe."""

    model_config = STRICT

    t: Seconds
    yaw: Annotated[float, Field(ge=-180, le=180)]  # degrees, +right (ffmpeg v360 / editz.views)
    pitch: Annotated[float, Field(ge=-90, le=90)]  # degrees, +up
    # HORIZONTAL field of view of a 9:16 frame, degrees, in every format: other formats keep that frame's vertical
    # field of view (editz.camera.lens), so a subject is the same height in the frame whatever the format
    fov: Annotated[float, Field(ge=20, le=120)] = 62.0  # 9:16 default: narrow enough not to look fisheye (#54)
    roll: Annotated[float, Field(ge=-45, le=45)] = 0.0  # degrees, v360's sign: + turns the picture anticlockwise
    ease: Ease = "smooth"
    # v0.8 (#89): "planet" shows a little planet (stereographic, looking straight down) here; between a planet
    # and a flat keyframe the view unrolls smoothly from one to the other (editz.camera.planet_pose)
    projection: Literal["flat", "planet"] = "flat"


class CameraPath(BaseModel):
    model_config = STRICT

    space: Literal["stitched"]
    source: SourceId
    measured_on: StitchKey | None = None  # the stitched entry the angles were measured on (e.g. a low-res preview)
    stabilization: dict[str, str | bool | int | float | None] | None = None  # from `editz track --stitched`
    keyframes: Annotated[list[Keyframe], Field(min_length=1, max_length=MAX_KEYFRAMES)]
    smoothing_s: Annotated[float, Field(ge=0, le=5)] = 0.25  # zero-phase smoothing time constant (0 = off)
    track: str | None = None  # tracks/<source>/stitched-....json: subjects caption placement keeps clear of
    subjects: Annotated[list[Annotated[int, Field(ge=0, le=MAX_FRAME)]], Field(max_length=MAX_SUBJECTS)] | None = None  # track ids to keep clear of (default: every track in the file)
    # keyframes for one output format instead of `keyframes` (e.g. a 16:9 shot holding two riders); same rules
    overrides: Annotated[dict[Aspect, Annotated[list[Keyframe], Field(min_length=1, max_length=MAX_KEYFRAMES)]],
                         Field(max_length=MAX_FORMATS + 1)] = {}

    @field_validator("space", mode="before")
    @classmethod
    def _stitched_only(cls, value):
        if value == "proxy":
            raise ValueError("camera paths must be measured on stitched frames: proxy-space angles are scouting "
                             "hints only (track the stitched range with `editz track --stitched <key>`)")
        return value

    @field_validator("stabilization")
    @classmethod
    def _small_stabilization(cls, value):
        if value is None:
            return value
        if len(value) > MAX_STAB_KEYS:
            raise ValueError(f"stabilization has more than {MAX_STAB_KEYS} keys")
        for k, v in value.items():
            if len(k) > MAX_STAB_TEXT or (isinstance(v, str) and len(v) > MAX_STAB_TEXT):
                raise ValueError(f"stabilization keys and text values are at most {MAX_STAB_TEXT} characters")
        return value

    @field_validator("track")
    @classmethod
    def _track_path(cls, value: str | None) -> str | None:
        if value is None:
            return value
        parts = Path(value).parts
        if len(parts) != 3 or parts[0] != "tracks" or ".." in parts or not value.endswith(".json"):
            raise ValueError("track must be a project-relative tracks/<source>/<file>.json path")
        return value

    @model_validator(mode="after")
    def _ascending(self) -> "CameraPath":
        for name, kfs in [("keyframes", self.keyframes)] + [(f"overrides {a}", k) for a, k in self.overrides.items()]:
            times = [k.t for k in kfs]
            if any(b <= a for a, b in zip(times, times[1:])):
                raise ValueError(f"{name}: keyframe times must be strictly increasing")
        if self.track is not None and Path(self.track).parts[1] != self.source:
            raise ValueError(f"track must be under tracks/{self.source}/ (the clip's source)")
        return self


class CameraFile(BaseModel):
    model_config = STRICT

    version: Literal[1]  # required: files without one are refused with a hint (none exist in the wild)
    reel: Annotated[int, Field(ge=1, le=100000)] = 1
    clips: Annotated[dict[ClipId, CameraPath], Field(max_length=MAX_CLIPS)]


# ---- plan.json --------------------------------------------------------------------------------------------


class SpeedSegment(BaseModel):
    """Play source seconds [from_s, to_s) at `speed` (0.5 = half speed). Outside segments the clip plays at 1x."""

    model_config = STRICT

    from_s: Seconds
    to_s: Seconds
    speed: Annotated[float, Field(ge=0.1, le=4.0)]
    blend: Blend = "auto"  # frame-rate change: auto = [compose] slow_blend below 1x, base_blend otherwise

    @model_validator(mode="after")
    def _order(self) -> "SpeedSegment":
        if self.to_s <= self.from_s:
            raise ValueError("speed segment to_s must be greater than from_s")
        return self


class Transition(BaseModel):
    """How the cut INTO a clip is made (#37). `cut` is the default. Others are centred on the cut, so cut times,
    the reel's length and A/V sync don't change: `dissolve`, `slide` (smooth push, `direction`), `zoom` and
    `blur` cross the two clips with ffmpeg xfade; `whip` (clips from the same source) sweeps the 360 view fast
    from one clip's direction to the next with motion blur. Length: `frames` (even), else `beats` of the track's
    beat period (default half a beat; a quarter for whip)."""

    model_config = STRICT

    type: Literal["cut", "dissolve", "slide", "zoom", "blur", "whip", "asset"] = "cut"
    asset: AssetUse | None = None
    base: Literal["whip"] | None = None  # verified from graph payload during expansion
    frames: Annotated[int, Field(ge=2, le=30)] | None = None
    beats: Annotated[float, Field(ge=0.125, le=2.0)] | None = None
    direction: Literal["left", "right", "up", "down"] = "left"

    @model_validator(mode="after")
    def _one_length(self) -> "Transition":
        if (self.type == "asset") != (self.asset is not None):
            raise ValueError("asset is required exactly when transition.type is asset")
        if self.base is not None and self.type != "asset":
            raise ValueError("a transition base requires an asset transition")
        if self.frames is not None and self.beats is not None:
            raise ValueError("give a transition's frames or beats, not both")
        if (self.type == "whip" or self.base == "whip") and self.direction in ("up", "down"):
            raise ValueError("a whip pans left or right")
        return self


class Effects(BaseModel):
    """Light effects on one clip (#38), all off by default, deterministic (grain is seeded) and cheap:
    `push_in` narrows the field of view by that share over the clip (a slow push-in), `vignette_pulse` breathes a
    vignette on each beat, `flash` brightens the clip's first frames briefly (a drop), `glow` blends a soft
    blurred copy over the picture (strength), `grain` adds film grain (ffmpeg noise strength)."""

    model_config = STRICT

    push_in: Annotated[float, Field(ge=0, le=0.3)] = 0.0
    vignette_pulse: bool = False
    flash: bool = False
    glow: Annotated[float, Field(ge=0, le=0.6)] = 0.0
    grain: Annotated[int, Field(ge=0, le=30)] = 0
    stack: Annotated[list[AssetUse], Field(max_length=4)] = []

    def any(self) -> bool:
        return bool(self.push_in or self.vignette_pulse or self.flash or self.glow or self.grain or self.stack)


class PlanetIntro(BaseModel):
    """Open the clip as a little planet (#89): hold it `hold_s` source seconds, then unroll to the clip's own
    flat view over `unroll_s`. A plan primitive (the tiny-planet recipe sets it); reframe renders it."""

    model_config = STRICT

    hold_s: Annotated[float, Field(ge=0, le=10)] = 0.5
    unroll_s: Annotated[float, Field(ge=0.2, le=10)] = 1.5


class ClipPlan(BaseModel):
    model_config = STRICT

    id: ClipId
    source: SourceId
    stitched: StitchKey | None = None  # stitched/<key>/ holding the frames (default: the one entry covering them)
    in_s: Seconds | None = None
    out_s: Seconds | None = None
    frames: tuple[FrameNo, FrameNo] | None = None  # or [start, end) frames
    speed: Annotated[list[SpeedSegment], Field(max_length=MAX_SPEED)] = []
    intent: Annotated[str, Field(max_length=300)] = ""
    transition: Transition | None = None  # into this clip, from the one before (None: a cut)
    effects: Effects | None = None  # light effects on this clip (#38)
    planet: PlanetIntro | None = None  # open as a little planet, then unroll to the camera path (#89)

    @model_validator(mode="after")
    def _range(self) -> "ClipPlan":
        if self.frames is not None:
            if self.in_s is not None or self.out_s is not None:
                raise ValueError("give in_s/out_s or frames, not both")
            f0, f1 = self.frames
            if f1 <= f0:
                raise ValueError("frames must be a non-empty [start, end) range")
            for seg in self.speed:  # the frame rate isn't known here: some rate in 1..240 fps must fit the segment
                lo = max(1.0, f0 / seg.from_s) if seg.from_s > 0 else (1.0 if f0 == 0 else math.inf)
                if lo > min(240.0, f1 / seg.to_s) + 1e-9:
                    raise ValueError(f"speed segment {seg.from_s:g}-{seg.to_s:g}s is not inside the clip's "
                                     f"frames {f0}-{f1} at any frame rate")
        else:
            if self.in_s is None or self.out_s is None:
                raise ValueError("give in_s and out_s, or frames")
            if self.out_s <= self.in_s:
                raise ValueError("out_s must be greater than in_s")
            for seg in self.speed:
                if seg.from_s < self.in_s - 1e-9 or seg.to_s > self.out_s + 1e-9:
                    raise ValueError(f"speed segment {seg.from_s:g}-{seg.to_s:g}s is not inside the clip "
                                     f"({self.in_s:g}-{self.out_s:g}s)")
        for a, b in zip(self.speed, self.speed[1:]):
            if b.from_s < a.to_s:
                raise ValueError("speed segments must be in order and must not overlap")
        return self


class Point(BaseModel):
    """A position as fractions of the frame (0,0 top left): the centre of the text block."""

    model_config = STRICT

    x: Unit
    y: Unit


class CueStyle(BaseModel):
    model_config = STRICT

    font: Literal["display", "body"]  # which font of the reel's pair
    preset: Literal["auto", "outline", "shadow", "box"] = "auto"  # auto: outline, or a box when contrast is low
    # px at a 1080 short side (the 1080x1920 frame); each format scales it with its own short side (Plan 5)
    size: Annotated[int, Field(ge=8, le=400)] | None = None  # default: Plan 2c's per role
    weight: Annotated[int, Field(ge=100, le=900)] | None = None
    # entry animation; kinetic presets (#38): words (each word on its own beat), bounce (scale bounce), mask (a
    # masked slide-up reveal)
    # or a text-style asset (v0.8, #88): "text-pop@1" (a built-in) or an authored "name@version" program
    animation: Literal["none", "pop", "slide", "fade", "typewriter", "words", "bounce", "mask"] | AssetRef = "none"


DEFAULT_STYLES: dict[str, CueStyle] = {
    "hook": CueStyle(font="display", animation="pop"),
    "caption": CueStyle(font="body", animation="fade"),
    "cta": CueStyle(font="display", animation="slide"),
}


class Placed(BaseModel):
    """Where `auto` placement put a cue, written back into plan.json so a re-run is repeatable."""

    model_config = STRICT

    x: Unit
    y: Unit
    align: Align
    cost: Annotated[float, Field(ge=-1e6, le=1e6)]
    basis: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{16}$")]  # fingerprint of what the choice saw


class TextCue(BaseModel):
    model_config = STRICT

    role: Role
    text: Annotated[str, Field(min_length=1, max_length=1000)]
    start_s: Seconds  # reel seconds
    end_s: Seconds
    style: StyleName | None = None  # a key of ReelPlan.styles or a default style (hook, caption, cta)
    position: Mode | Point | None = None  # None: the reel's placement, else [placement] mode
    align: Align | None = None
    max_width: Annotated[float, Field(ge=0.3, le=1.0)] | None = None
    placed: Placed | None = None  # in the plan's `aspect`
    placements: Annotated[dict[Aspect, Placed], Field(max_length=MAX_FORMATS)] = {}  # in its extra `formats`

    @model_validator(mode="after")
    def _check(self) -> "TextCue":
        if not self.text.strip():
            raise ValueError("cue text is empty")
        for ch in self.text:
            cat = unicodedata.category(ch)
            if cat == "Cc":
                raise ValueError(f"cue text has a control character (U+{ord(ch):04X})")
            if "\u202a" <= ch <= "\u202e" or "\u2066" <= ch <= "\u2069":
                raise ValueError(f"cue text has a bidirectional override (U+{ord(ch):04X})")
        if not any(unicodedata.category(ch) not in ("Cf", "Zs", "Zl", "Zp") for ch in self.text):
            raise ValueError("cue text is empty (only spaces or zero-width characters)")
        if len(self.text) > TEXT_LIMITS[self.role]:
            raise ValueError(f"a {self.role} cue is at most {TEXT_LIMITS[self.role]} characters "
                             f"(got {len(self.text)})")
        if self.end_s <= self.start_s:
            raise ValueError("cue end_s must be greater than start_s")
        return self


GraphicName = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,31}$")]
ParamName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,31}$")]
ParamValue = Annotated[str, Field(max_length=200)] | Annotated[float, Field(ge=-1e6, le=1e6)] | int
Anchor = Literal["top-left", "top", "top-right", "left", "center", "right", "bottom-left", "bottom", "bottom-right"]


class GraphicKeyframe(BaseModel):
    """Parameter values at `t` seconds after the graphic starts: numbers are interpolated between keyframes,
    text holds until the next one (e.g. a speed that counts up)."""

    model_config = STRICT

    t: Annotated[float, Field(ge=0, le=60)]
    params: Annotated[dict[ParamName, ParamValue], Field(max_length=MAX_GRAPHIC_PARAMS)]


class Graphic(BaseModel):
    """A graphic overlay (editz.graphics): a template from the graphics library, filled with `params`, shown
    between two reel times. `placement`: an anchor inside the safe zone, a point, `auto` (the least busy anchor
    clear of subjects and text), or None for the template's own anchor."""

    model_config = STRICT

    template: GraphicName | AssetRef
    params: Annotated[dict[ParamName, ParamValue], Field(max_length=MAX_GRAPHIC_PARAMS)] = {}
    start_s: Seconds  # reel seconds
    end_s: Seconds
    placement: Anchor | Literal["auto"] | Point | None = None
    animation: Literal["none", "fade", "slide", "pop"] = "fade"
    scale: Annotated[float, Field(ge=0.25, le=2.0)] = 1.0
    keyframes: Annotated[list[GraphicKeyframe], Field(max_length=MAX_GRAPHIC_KEYFRAMES)] = []

    @model_validator(mode="after")
    def _check(self) -> "Graphic":
        if self.end_s <= self.start_s:
            raise ValueError("graphic end_s must be greater than start_s")
        times = [k.t for k in self.keyframes]
        if any(b <= a for a, b in zip(times, times[1:])):
            raise ValueError("graphic keyframe times must be strictly increasing")
        for value in [*self.params.values(), *(v for k in self.keyframes for v in k.params.values())]:
            if isinstance(value, str) and any(unicodedata.category(ch) == "Cc" or "\u202a" <= ch <= "\u202e"
                                              or "\u2066" <= ch <= "\u2069" for ch in value):
                raise ValueError("graphic params must not hold control or bidirectional-override characters")
        return self


class Duck(BaseModel):
    """Lower the music between two reel times (0.2 s ramps)."""

    model_config = STRICT

    start_s: Seconds
    end_s: Seconds
    gain_db: Annotated[float, Field(ge=-40, le=0)] = -12.0

    @model_validator(mode="after")
    def _order(self) -> "Duck":
        if self.end_s <= self.start_s:
            raise ValueError("duck end_s must be greater than start_s")
        return self


class MusicCue(BaseModel):
    model_config = STRICT

    track: Annotated[str, Field(min_length=1, max_length=500)]  # music.json id, or a path relative to music/

    @field_validator("track")
    @classmethod
    def _contained(cls, value: str) -> str:
        p = Path(value)
        if p.is_absolute() or value.startswith("~") or ".." in p.parts or "\\" in value:
            raise ValueError("music track must be a catalogue id or a path inside the music folder "
                             "(no absolute, ~ or .. paths)")
        return value
    start_s: Seconds = 0.0  # offset into the track that plays at reel time 0
    fade_in_s: Annotated[float, Field(ge=0, le=10)] = 0.0
    fade_out_s: Annotated[float, Field(ge=0, le=10)] = 1.0
    duck: Annotated[list[Duck], Field(max_length=MAX_DUCKS)] = []
    reason: Annotated[str, Field(max_length=300)] = ""


MAX_SFX = 60
SfxAnchor = Annotated[str, StringConstraints(pattern=(
    r"^(cut:[a-z0-9][a-z0-9_-]{0,31}|ramp:[a-z0-9][a-z0-9_-]{0,31}(:[1-9][0-9]{0,2})?"
    r"|(beat|downbeat|drop):[1-9][0-9]{0,4}|cue:(hook|caption|cta)(:[1-9][0-9]{0,2})?)$"))]


class SfxCue(BaseModel):
    """One sound effect on the reel's sfx bus (v0.9, issue #92). `at` is reel seconds or an anchor that editz
    resolves on the composed timeline: `cut:<clip>` (the cut into that clip; the first clip's is 0), `beat:<n>`,
    `downbeat:<n>`, `drop:<n>` (1-based, counting from reel time 0 on the music's grid), `cue:<role>[:<n>]` (the
    n-th text cue of that role starts) and `ramp:<clip>[:<n>]` (the n-th speed change inside that clip). `align`
    says which point of the sound lands on `at`: its first sample, its loudest peak, or its last sample. `auto`
    marks the cues the auto-sfx pass writes into plan.expanded.json; authored cues leave it false, and an
    authored cue on the same anchor replaces the automatic one."""

    model_config = STRICT

    sound: AssetUse  # a `sound` asset: "whoosh-air@1", or "new:<request>" for the Crafter
    at: Seconds | SfxAnchor
    align: Literal["start", "peak", "end"] = "peak"
    gain_db: Annotated[float, Field(ge=-30, le=6)] = 0.0
    pan: Annotated[float, Field(ge=-1, le=1)] = 0.0  # -1 left .. +1 right
    auto: bool = False


class FontPair(BaseModel):
    model_config = STRICT

    display: Annotated[str, Field(min_length=1, max_length=100)]  # hook / CTA family (fonts.json family or id)
    body: Annotated[str, Field(min_length=1, max_length=100)]  # caption family
    reason: Annotated[str, Field(max_length=300)] = ""


class ReelPlan(BaseModel):
    model_config = STRICT

    version: Literal[1]  # required (see CameraFile)
    reel: Annotated[int, Field(ge=1, le=100000)] = 1
    fps: Literal["source", 24, 25, 30, 50, 60] = "source"  # draft frame rate: "source" keeps the footage rate (25 for X5)
    clips: Annotated[list[ClipPlan], Field(min_length=1, max_length=MAX_CLIPS)]
    cues: Annotated[list[TextCue], Field(max_length=MAX_CUES)] = []
    graphics: Annotated[list[Graphic], Field(max_length=MAX_GRAPHICS)] = []  # overlays (editz.graphics)
    music: MusicCue
    look: LookName | AssetRef | None = None  # legacy name or immutable asset reference; None = ungraded
    fonts: FontPair | None = None
    styles: Annotated[dict[StyleName, CueStyle], Field(max_length=MAX_STYLES)] = {}
    placement: Mode | None = None  # reel default for cues without a position
    platforms: Annotated[list[PlatformName], Field(max_length=MAX_PLATFORMS)] = []  # export targets (empty: [platforms] defaults)
    platform: PlatformName | None = None  # optimise for one platform (its safe zone and cap)
    aspect: Aspect = DEFAULT_ASPECT  # the output format the edit is composed for (Plan 5)
    formats: Annotated[list[Aspect], Field(max_length=MAX_FORMATS)] = []  # more formats from the same edit
    notes: Annotated[str, Field(max_length=2000)] = ""
    filters: Annotated[list[AssetUse], Field(max_length=3)] = []
    asset_requests: Annotated[list[AssetRequest], Field(max_length=8)] = []
    invention: Invention | None = None
    sfx: Annotated[list[SfxCue], Field(max_length=MAX_SFX)] = []  # sound effects (v0.9; editz.sfxcue)
    # v0.8 (spec §8): the reel structure the Director followed, its clip ranges per section, and edit recipes.
    # editz expand turns recipes into the primitives above (plan.expanded.json); the format is checked there.
    format: AssetUse | None = None
    sections: Annotated[list[SectionMark], Field(max_length=12)] = []
    recipes: Annotated[list[RecipeUse], Field(max_length=12)] = []
    roles: Annotated[list[AssetRef], Field(max_length=3)] = []  # dynamic roles (agents x-<slug>) run on this reel

    @model_validator(mode="after")
    def _check(self) -> "ReelPlan":
        check_requests(self)
        role_names = [r.partition("@")[0] for r in self.roles]
        if len(set(role_names)) != len(role_names):
            raise ValueError("roles must not repeat a role")
        ids = [c.id for c in self.clips]
        by_id = {c.id: c for c in self.clips}
        for cue in self.sfx:
            if isinstance(cue.at, str) and cue.at.split(":")[0] in ("cut", "ramp"):
                clip = by_id.get(cue.at.split(":")[1])
                if clip is None:
                    raise ValueError(f"sfx at {cue.at!r}: no clip with that id")
                if cue.at.startswith("ramp:") and not clip.speed:
                    raise ValueError(f"sfx at {cue.at!r}: clip {clip.id} has no speed segments")
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        if dupes:
            raise ValueError(f"duplicate clip id(s): {', '.join(dupes)}")
        for cue in self.cues:
            name = cue.style or cue.role
            if name not in self.styles and name not in DEFAULT_STYLES:
                raise ValueError(f"cue {cue.text!r} uses unknown style {name!r}")
        if self.cues and self.fonts is None:
            raise ValueError("the plan has text cues but no fonts (set fonts.display and fonts.body)")
        first = self.clips[0].transition
        if first is not None and first.type != "cut":
            raise ValueError("the first clip has no clip before it: its transition must be a cut")
        for a, b in zip(self.clips, self.clips[1:]):
            if (b.transition is not None and (b.transition.type == "whip" or b.transition.base == "whip")
                    and a.source != b.source):
                raise ValueError(f"clip {b.id}: a whip transition joins clips of the same source "
                                 f"({a.source} -> {b.source})")
        if len(set(self.platforms)) != len(self.platforms):
            raise ValueError("platforms must not repeat")
        if self.platforms and self.platform:
            raise ValueError("give platforms or platform, not both")
        if len(set(self.formats)) != len(self.formats) or self.aspect in self.formats:
            raise ValueError("formats must not repeat (and must not repeat aspect)")
        return self

    def outputs(self) -> list[str]:
        """Every format this plan is made in: aspect first."""
        return [self.aspect, *self.formats]

    def placed_in(self, cue: TextCue, aspect: str) -> Placed | None:
        return cue.placed if aspect == self.aspect else cue.placements.get(aspect)

    def style_for(self, cue: TextCue) -> CueStyle:
        name = cue.style or cue.role
        return self.styles.get(name) or DEFAULT_STYLES[name]


# ---- files and schemas ------------------------------------------------------------------------------------

SCHEMAS: dict[str, type[BaseModel]] = {"plan": ReelPlan, "camera": CameraFile}


def schema(name: str) -> dict:
    """The JSON Schema (draft 2020-12) of `plan` or `camera`."""
    model = SCHEMAS.get(name)
    if model is None:
        raise EditError(f"unknown schema {name!r}; choose from {', '.join(sorted(SCHEMAS))}")
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", **model.model_json_schema()}


def _no_duplicates(pairs: list[tuple[str, object]]) -> dict:
    seen: set[str] = set()
    for key, _ in pairs:
        if key in seen:
            raise ValueError(f"duplicate key {key!r}")
        seen.add(key)
    return dict(pairs)


def load_model(path: Path, model: type[BaseModel], what: str):
    try:
        data = path.read_bytes()
    except OSError as e:
        raise EditError(f"cannot read {what} {path}: {e.strerror or e}") from e
    try:  # a repeated key silently keeps the last value in json.loads; an agent's typo must not do that
        json.loads(data, object_pairs_hook=_no_duplicates)
    except ValueError as e:
        raise EditError(f"invalid {what} {path}: {e}") from e
    try:
        return model.model_validate_json(data)
    except ValidationError as e:
        err = e.errors()[0]
        loc = ".".join(str(x) for x in err["loc"]) or "(file)"
        hint = ' (add "version": 1)' if err["type"] == "missing" and err["loc"] == ("version",) else ""
        raise EditError(f"invalid {what} {path}: {loc}: {err['msg']}{hint}") from e


def load_plan(path: Path) -> ReelPlan:
    return load_model(path, ReelPlan, "plan")


def load_camera(path: Path) -> CameraFile:
    return load_model(path, CameraFile, "camera file")


def save_model(path: Path, model: BaseModel) -> None:
    """Atomic write (temp file + rename, Plan 2a's write_json)."""
    write_json(path, model.model_dump(mode="json"))
