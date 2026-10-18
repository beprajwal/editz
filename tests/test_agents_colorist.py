import json
from pathlib import Path

import pytest
from agentfix import colorist_script, context, copy_template, director_plan, template
from media import needs_ffmpeg

from editz.agents import colorist
from editz.agents.runner import FakeRunner
from editz.agents.schemas import GradeFile
from editz.edit import ReelPlan

pytestmark = needs_ffmpeg


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Path:
    return template(tmp_path_factory.mktemp("template"))


def test_base_pass_writes_grade_json(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    plan = ReelPlan.model_validate_json(json.dumps(director_plan(project, cfg)))
    runner = FakeRunner({"colorist": [colorist_script()]})
    grades = colorist.run_base(context(project, cfg, runner), 1, plan, [])
    assert set(grades) == {"a", "b", "c"} and grades["a"].color.exposure == 5
    call = runner.calls[0]
    assert call.images == 9 and [b.label for b in call.content if hasattr(b, "label")][:3] == ["a-0", "a-1", "a-2"]
    assert not runner.results[0][0].is_error  # grade_preview rendered
    saved = GradeFile.model_validate_json((project.root / "reels/1/grade.json").read_bytes())
    assert set(saved.base) == {"a", "b", "c"} and saved.looks == []


def test_unique_look_names():
    assert colorist.unique_name({"a", "a-2"}, "a") == "a-3"
    assert colorist.unique_name(set(), "warm") == "warm"
