import json

import pytest
from pydantic import ValidationError

from editz.agents.runner import tool_schema
from editz.agents.schemas import (
    CameramanOutput, ColoristBaseOutput, ColoristLookOutput, DirectorOutput, GradeFile, LookOption, QAOutput,
    ScoutFile, ScoutOutput,
)

PLAN = {"version": 1, "clips": [{"id": "a", "source": "S1", "in_s": 1.0, "out_s": 3.0, "intent": "rider"}],
        "cues": [{"role": "hook", "text": "GO", "start_s": 0.0, "end_s": 1.5}],
        "music": {"track": "t1", "start_s": 0.5}, "fonts": {"display": "Anton", "body": "Inter"}}
LOOK = {"name": "warm-film", "tags": ["warm"], "colour": {"eq": {"saturation": 1.1}}, "finish": {"grain": 6}}
EXAMPLES = {
    ScoutOutput: {"items": [{"candidate": "c1", "score": 7, "tags": ["reveal"], "yaw": 10, "pitch": -5,
                             "description": "a ridge reveal"}]},
    ScoutFile: {"candidates_fingerprint": "abc", "model": "m", "items": []},
    DirectorOutput: {"plans": [PLAN], "notes": "one reel"},
    ColoristBaseOutput: {"clips": [{"clip": "a", "color": {"exposure": 10, "warmth": -5}, "reason": "lift"}]},
    ColoristLookOutput: {"options": [{"library": "teal"}, {"look": LOOK}, {"look": {**LOOK, "name": "b"}}],
                         "recommended": 1},
    CameramanOutput: {"clips": [{"clip": "a", "keyframes": [{"t": 1.0, "yaw": 20, "pitch": 0, "fov": 70}]}]},
    QAOutput: {"passed": False, "issues": [{"stage": "cameraman", "clip": "a", "time_s": 1.2, "issue": "cut off"}]},
    GradeFile: {"base": {"a": {"clip": "a", "color": {"exposure": 3}}}, "looks": [{"name": "teal", "reused": True}]},
}


@pytest.mark.parametrize("model", list(EXAMPLES), ids=lambda m: m.__name__)
def test_round_trip(model):
    value = model.model_validate_json(json.dumps(EXAMPLES[model]))
    assert model.model_validate_json(value.model_dump_json()) == value


@pytest.mark.parametrize("model", list(EXAMPLES), ids=lambda m: m.__name__)
def test_tool_schemas_are_plain(model):
    text = json.dumps(tool_schema(model))
    assert "$ref" not in text and "$defs" not in text and "prefixItems" not in text


def test_strict_and_closed():
    bad = {"items": [{"candidate": "c1", "score": "7", "tags": [], "yaw": 0, "pitch": 0, "description": "x"}]}
    with pytest.raises(ValidationError, match="Input should be a valid number"):
        ScoutOutput.model_validate_json(json.dumps(bad))
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        QAOutput.model_validate_json(json.dumps({"passed": True, "verdict": "ok"}))
    bad_plan = {**PLAN, "clips": [{**PLAN["clips"][0], "in_s": "1"}]}
    with pytest.raises(ValidationError, match="Input should be a valid number"):
        DirectorOutput.model_validate_json(json.dumps({"plans": [bad_plan]}))


def test_one_of_and_consistency():
    with pytest.raises(ValidationError, match="not both"):
        LookOption.model_validate_json(json.dumps({"library": "teal", "look": LOOK}))
    with pytest.raises(ValidationError, match="major issues"):
        QAOutput.model_validate_json(json.dumps({"passed": True, "issues": [
            {"stage": "compose", "issue": "text covers the face"}]}))
    with pytest.raises(ValidationError, match="no issues"):
        QAOutput.model_validate_json(json.dumps({"passed": False}))
    with pytest.raises(ValidationError):
        ColoristLookOutput.model_validate_json(json.dumps({"options": [{"library": "a"}], "recommended": 0}))
