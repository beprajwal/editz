"""What each subagent must return. Strict (unknown keys and "1"-for-1 are errors) and reused from Plan 2d where
the output is an edit file: the Director returns ReelPlans, the Cameraman edit.Keyframes."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from editz.aspects import Aspect
from editz.edit import ClipId, Keyframe, LookName, ReelPlan
from editz.looks import Look
from editz.stitch import ColorParams

STRICT = ConfigDict(extra="forbid", strict=True)
Tag = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,31}$")]
Reason = Annotated[str, Field(max_length=300)]
Yaw = Annotated[float, Field(ge=-180, le=180)]
Pitch = Annotated[float, Field(ge=-90, le=90)]
# Stages QA (and the user at checkpoint 2) can send work back to, in pipeline order.
RedoStage = Literal["director", "colorist-base", "cameraman", "colorist-look", "compose"]
REDO_ORDER: tuple[str, ...] = ("director", "colorist-base", "cameraman", "colorist-look", "compose")


class ScoutItem(BaseModel):
    """One candidate as Scout saw it. yaw/pitch are PROXY space: a scouting hint, never a camera angle."""

    model_config = STRICT

    candidate: Annotated[str, Field(min_length=1, max_length=200)]
    score: Annotated[float, Field(ge=0, le=10)]
    tags: Annotated[list[Tag], Field(max_length=8)]
    yaw: Yaw
    pitch: Pitch
    description: Annotated[str, Field(min_length=1, max_length=200)]


class ScoutOutput(BaseModel):
    model_config = STRICT

    items: list[ScoutItem]


class ScoutFile(BaseModel):
    """scout.json: every scored candidate, with what it was computed from."""

    model_config = STRICT

    version: Literal[1] = 1
    space: Literal["proxy"] = "proxy"
    candidates_fingerprint: str
    model: str
    items: list[ScoutItem]

    def find(self, candidate_id: str) -> ScoutItem | None:
        return next((i for i in self.items if i.candidate == candidate_id), None)


class DirectorOutput(BaseModel):
    model_config = STRICT

    plans: Annotated[list[ReelPlan], Field(min_length=1, max_length=20)]
    notes: Annotated[str, Field(max_length=2000)] = ""


class BaseGrade(BaseModel):
    model_config = STRICT

    clip: ClipId
    color: ColorParams
    reason: Reason = ""


class ColoristBaseOutput(BaseModel):
    model_config = STRICT

    clips: Annotated[list[BaseGrade], Field(min_length=1)]
    notes: Annotated[str, Field(max_length=1000)] = ""


class LookOption(BaseModel):
    """Reuse a library look by name, or propose a new one (Plan 2c's Look); not both."""

    model_config = STRICT

    library: LookName | None = None
    look: Look | None = None
    reason: Reason = ""

    @model_validator(mode="after")
    def _one(self) -> "LookOption":
        if (self.library is None) == (self.look is None):
            raise ValueError("give either library (an existing look's name) or look (a new look), not both")
        return self

    @property
    def name(self) -> str:
        return self.library or self.look.name  # type: ignore[union-attr]


class ColoristLookOutput(BaseModel):
    model_config = STRICT

    options: Annotated[list[LookOption], Field(min_length=3, max_length=3)]
    recommended: Annotated[int, Field(ge=0, le=2)]
    notes: Annotated[str, Field(max_length=1000)] = ""


class ClipCamera(BaseModel):
    """Keyframes in STITCHED space (as seen in stitched_view / the stitched track), source seconds."""

    model_config = STRICT

    clip: ClipId
    keyframes: Annotated[list[Keyframe], Field(min_length=1, max_length=64)]
    # the stitched yaw of the direction of travel in this clip (FlowState turns with the camera, so it differs per
    # clip): shot variety is judged relative to it (editz.agents.variety, issue #54)
    forward_yaw: Yaw | None = None
    # "bike": every yaw in keyframes/overrides is relative to the measured bike forward (0 = down the road) and
    # editz makes the view follow the bike's heading (issue #65); "stitched": plain stitched yaws
    yaw_ref: Literal["stitched", "bike"] = "stitched"
    smoothing_s: Annotated[float, Field(ge=0, le=5)] = 0.25
    subjects: list[int] | None = None  # track ids captions must keep clear of (default: all)
    # other keyframes for one of the reel's other output formats (Plan 5): only when the shared path can't frame it
    overrides: Annotated[dict[Aspect, Annotated[list[Keyframe], Field(min_length=1, max_length=64)]],
                         Field(max_length=6)] = {}
    reason: Reason = ""


class CameramanOutput(BaseModel):
    model_config = STRICT

    clips: Annotated[list[ClipCamera], Field(min_length=1)]
    notes: Annotated[str, Field(max_length=1000)] = ""


class QAIssue(BaseModel):
    model_config = STRICT

    stage: RedoStage
    clip: ClipId | None = None
    aspect: Aspect | None = None  # the output format the issue is in (None: every format / the reel's own)
    time_s: Annotated[float, Field(ge=0)] | None = None  # reel seconds
    issue: Annotated[str, Field(min_length=1, max_length=300)]
    severity: Literal["minor", "major"] = "major"
    # the draft misses what the user's brief asked for (or breaks the [camera] rider rule): with --auto, a major
    # one left after the send-backs stops the run before export (issue #65)
    brief: bool = False


class QAOutput(BaseModel):
    model_config = STRICT

    passed: bool
    issues: Annotated[list[QAIssue], Field(max_length=30)] = []
    notes: Annotated[str, Field(max_length=1000)] = ""

    @model_validator(mode="after")
    def _consistent(self) -> "QAOutput":
        if self.passed and any(i.severity == "major" for i in self.issues):
            raise ValueError("passed is true but there are major issues")
        if not self.passed and not self.issues:
            raise ValueError("passed is false but no issues are listed")
        return self


class LookRecord(BaseModel):
    model_config = STRICT

    name: LookName
    reused: bool
    distance: float | None = None
    reason: Reason = ""
    still: str | None = None  # project-relative path of the option rendered on a reframed still


class GradeFile(BaseModel):
    """reels/<n>/grade.json: Colorist pass 1 (MediaSDK base per clip) and pass 2 (three looks)."""

    model_config = STRICT

    version: Literal[1] = 1
    base: dict[ClipId, BaseGrade] = {}
    looks: list[LookRecord] = []
    recommended: LookName | None = None
    chosen: LookName | None = None
    forced: bool = False  # --look skipped the proposals
