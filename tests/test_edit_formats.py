"""Plan 5's additions to plan.json / camera.json: optional, so every existing v1 file keeps its meaning."""
import json
from pathlib import Path

import pytest
from test_edit import camera_json, plan_json

from editz.edit import CameraFile, EditError, ReelPlan, load_camera, load_plan, save_model, schema

PLACED = {"x": 0.5, "y": 0.8, "align": "center", "cost": 0.1, "basis": "0" * 16}


def test_a_v1_plan_without_formats_is_9x16_only(tmp_path: Path):
    """The back-compat contract: a plan written before Plan 5 loads, means 9:16 only, and saves unchanged."""
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan_json()))
    plan = load_plan(path)
    assert (plan.version, plan.aspect, plan.formats, plan.outputs()) == (1, "9:16", [], ["9:16"])
    assert plan.cues[0].placements == {} and plan.placed_in(plan.cues[0], "9:16") is None
    camera = CameraFile.model_validate_json(json.dumps(camera_json()))
    assert camera.clips["c1"].overrides == {}


def test_formats_and_placements_roundtrip(tmp_path: Path):
    cues = plan_json()["cues"]
    cues[0] = {**cues[0], "placed": PLACED, "placements": {"16:9": {**PLACED, "y": 0.7}}}
    plan = ReelPlan.model_validate_json(json.dumps(plan_json(aspect="9:16", formats=["16:9", "32:40"], cues=cues)))
    assert plan.outputs() == ["9:16", "16:9", "4:5"]  # stored in lowest terms
    assert plan.placed_in(plan.cues[0], "9:16").y == 0.8 and plan.placed_in(plan.cues[0], "16:9").y == 0.7
    assert plan.placed_in(plan.cues[0], "4:5") is None
    save_model(tmp_path / "p.json", plan)
    assert load_plan(tmp_path / "p.json") == plan
    landscape = ReelPlan.model_validate_json(json.dumps(plan_json(aspect="16:9")))
    assert landscape.outputs() == ["16:9"]


@pytest.mark.parametrize("over", [{"formats": ["16:9", "16:9"]}, {"formats": ["9:16"]}, {"aspect": "16x9"},
                                  {"aspect": "5:1"}, {"formats": ["1:1", "4:5", "4:3", "16:9", "2:3", "3:2"]}])
def test_bad_formats_are_rejected(tmp_path: Path, over):
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan_json(**over)))
    with pytest.raises(EditError):
        load_plan(path)


def test_camera_overrides_per_format(tmp_path: Path):
    kfs = [{"t": 1.0, "yaw": -10.0, "pitch": 0.0}, {"t": 3.0, "yaw": 10.0, "pitch": 0.0}]
    camera = CameraFile.model_validate_json(json.dumps(camera_json(overrides={"16:9": kfs})))
    assert [k.yaw for k in camera.clips["c1"].overrides["16:9"]] == [-10.0, 10.0]
    path = tmp_path / "camera.json"
    path.write_text(json.dumps(camera_json(overrides={"16:9": kfs[::-1]})))
    with pytest.raises(EditError, match="overrides 16:9: keyframe times must be strictly increasing"):
        load_camera(path)


def test_schema_shows_the_new_fields():
    plan = schema("plan")
    assert plan["properties"]["aspect"]["default"] == "9:16" and plan["properties"]["version"]["const"] == 1
    assert "overrides" in schema("camera")["$defs"]["CameraPath"]["properties"]
