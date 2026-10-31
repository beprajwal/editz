"""Adding optional asset fields must not invalidate existing render identities."""
import json

from editz.compose import _sha, plan_digest
from editz.edit import ReelPlan


def test_legacy_clip_digest_keeps_pre_library_shape():
    plan = ReelPlan.model_validate_json(json.dumps({
        "version": 1, "clips": [
            {"id": "a", "source": "s", "in_s": 0., "out_s": 2., "effects": {"grain": 3}},
            {"id": "b", "source": "s", "in_s": 2., "out_s": 4., "transition": {"type": "dissolve"}}],
        "music": {"track": "t"},
    }))
    legacy = plan.model_dump(mode="json")
    for clip in legacy["clips"]:
        clip.pop("planet")  # v0.8 little-planet intro: absent keeps the identity
        if clip["effects"]:
            clip["effects"].pop("stack")
        if clip["transition"]:
            clip["transition"].pop("asset")
            clip["transition"].pop("base")
    assert plan_digest(plan) == _sha({"clips": legacy["clips"], "music": legacy["music"]})
