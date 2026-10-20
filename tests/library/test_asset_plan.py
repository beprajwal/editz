import json

import pytest
from pydantic import ValidationError

from editz.assetlib.plan import AssetUse
from editz.edit import Effects, ReelPlan, Transition


def plan_data(**over):
    return {
        "version": 1,
        "clips": [{"id": "c1", "source": "s1", "in_s": 0., "out_s": 3.},
                  {"id": "c2", "source": "s1", "in_s": 3., "out_s": 6.}],
        "music": {"track": "track"},
        **over,
    }


def test_asset_use_and_plan_roundtrip():
    data = plan_data(filters=[{"ref": "warm@1#" + "a" * 64}])
    data["clips"][1]["transition"] = {"type": "asset", "asset": {"ref": "wipe@1"}, "frames": 8}
    data["clips"][0]["effects"] = {"stack": [{"ref": "glow@1", "params": {"strength": .2}}]}
    plan = ReelPlan.model_validate_json(json.dumps(data))
    assert plan.version == 1
    assert plan.clips[0].effects.any()
    assert ReelPlan.model_validate_json(plan.model_dump_json()) == plan


@pytest.mark.parametrize("data", [
    {"ref": "../x@1"}, {"ref": "new:../bad"},
    {"ref": "warm@1", "keyframes": [{"p": .8, "params": {"x": 1.}},
                                    {"p": .2, "params": {"x": 2.}}]},
    {"ref": "warm@1", "keyframes": [{"p": .2, "params": {"x": 1.}},
                                    {"p": .2, "params": {"x": 2.}}]},
    {"ref": "warm@1", "params": {"x": float("nan")}},
    {"ref": "warm@1", "params": {"x": []}},
])
def test_bad_uses(data):
    with pytest.raises(ValidationError):
        AssetUse.model_validate_json(json.dumps(data))


@pytest.mark.parametrize("data", [
    {"type": "asset"},
    {"type": "dissolve", "asset": {"ref": "wipe@1"}},
    {"type": "cut", "asset": {"ref": "wipe@1"}},
])
def test_transition_requires_asset_exactly_for_asset_type(data):
    with pytest.raises(ValidationError):
        Transition.model_validate_json(json.dumps(data))


def test_bounded_stacks():
    with pytest.raises(ValidationError):
        Effects.model_validate_json(json.dumps({"stack": [{"ref": "glow@1"}] * 5}))
    with pytest.raises(ValidationError):
        ReelPlan.model_validate_json(json.dumps(plan_data(filters=[{"ref": "warm@1"}] * 4)))


def request(**over):
    return {"id": "r1", "kind": "filter", "intent": "Warm colours", "fallback_ref": "warm@1",
            "justification": "The existing warm filter is too strong for this footage.", **over}


def test_requests_match_placeholder_kinds():
    good = plan_data(filters=[{"ref": "new:r1"}], asset_requests=[request()])
    assert ReelPlan.model_validate_json(json.dumps(good)).filters[0].ref == "new:r1"
    for bad in [
        plan_data(filters=[{"ref": "new:absent"}]),
        plan_data(filters=[{"ref": "new:r1"}], asset_requests=[request(kind="transition")]),
        plan_data(asset_requests=[request(), request()]),
        plan_data(asset_requests=[{k: v for k, v in request().items() if k != "fallback_ref"}]),
        plan_data(asset_requests=[request(justification="")]),
    ]:
        with pytest.raises(ValidationError):
            ReelPlan.model_validate_json(json.dumps(bad))


def test_legacy_schema_defaults_remain_empty():
    plan = ReelPlan.model_validate_json(json.dumps(plan_data()))
    assert plan.filters == [] and plan.asset_requests == [] and plan.invention is None
    assert not Effects().any()
