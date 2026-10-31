"""Library references in authored plans. Resolution belongs to expansion, not parsing."""
from collections.abc import Iterator
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field, StringConstraints, model_validator

from editz.assetlib.models import AssetRef, Constraints, Kind, ParamName, ParamValue, STRICT, _clean_text

RequestId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,23}$")]
NewRef = Annotated[str, StringConstraints(pattern=r"^new:[a-z0-9][a-z0-9-]{0,23}$")]
Intent = Annotated[str, Field(min_length=1, max_length=500), AfterValidator(_clean_text)]


class ParamKeyframe(BaseModel):
    model_config = STRICT

    p: Annotated[float, Field(ge=0, le=1)]
    params: Annotated[dict[ParamName, ParamValue], Field(min_length=1, max_length=24)]


class AssetUse(BaseModel):
    model_config = STRICT

    ref: AssetRef | NewRef
    params: Annotated[dict[ParamName, ParamValue], Field(max_length=24)] = {}
    keyframes: Annotated[list[ParamKeyframe], Field(max_length=20)] = []

    @model_validator(mode="after")
    def _ordered(self):
        if any(a.p >= b.p for a, b in zip(self.keyframes, self.keyframes[1:])):
            raise ValueError("asset keyframes must have strictly increasing progress")
        return self


class AssetRequest(BaseModel):
    model_config = STRICT

    id: RequestId
    kind: Kind
    intent: Intent
    where: Annotated[str, Field(max_length=200), AfterValidator(_clean_text)] = ""
    constraints: Constraints = Constraints()
    fallback_ref: AssetRef
    justification: Intent


class Invention(BaseModel):
    model_config = STRICT

    level: Literal["off", "low", "normal", "bold"]
    why: Intent


def asset_uses(plan) -> Iterator[tuple[str, AssetUse, str]]:
    """(kind, use, location), preserving render order. Avoids a circular edit import."""
    for clip in plan.clips:
        tr = clip.transition
        if tr is not None and tr.asset is not None:
            yield "transition", tr.asset, f"clip:{clip.id}:transition"
        if clip.effects is not None:
            for i, use in enumerate(clip.effects.stack):
                yield "effect", use, f"clip:{clip.id}:effect:{i}"
    for i, use in enumerate(plan.filters):
        yield "filter", use, f"reel:filter:{i}"
    for i, cue in enumerate(getattr(plan, "sfx", ())):
        yield "sound", cue.sound, f"sfx:{i}"


def check_requests(plan) -> None:
    requests = {r.id: r for r in plan.asset_requests}
    if len(requests) != len(plan.asset_requests):
        raise ValueError("duplicate asset request id")
    for kind, use, where in asset_uses(plan):
        if not use.ref.startswith("new:"):
            continue
        request = requests.get(use.ref[4:])
        if request is None:
            raise ValueError(f"{where}: placeholder {use.ref} has no asset request")
        if request.kind != kind:
            raise ValueError(f"{where}: request {request.id} must have kind {kind}")


def render_plan_data(plan) -> dict:
    """Keep pre-library cache identities when the new optional fields are unused."""
    data = plan.model_dump(mode="json")
    data.pop("roles", None)  # who worked on the plan is not a render input; their changes are
    for key in ("filters", "asset_requests", "invention", "sfx"):
        if not data.get(key):
            data.pop(key, None)
    for clip in data["clips"]:
        if clip.get("effects") is not None and not clip["effects"].get("stack"):
            clip["effects"].pop("stack", None)
        if clip.get("transition") is not None and clip["transition"].get("asset") is None:
            clip["transition"].pop("asset", None)
        if clip.get("transition") is not None and clip["transition"].get("base") is None:
            clip["transition"].pop("base", None)
    return data
