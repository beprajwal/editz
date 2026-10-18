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


def test_many_clips_lower_the_stills_per_clip(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    ctx = context(project, cfg, FakeRunner({}))
    assert ctx.cfg.agents.colorist.max_images == 40 and colorist.stills_per_clip(ctx, 3) == 3
    n = colorist.stills_per_clip(ctx, 20)  # 20 x 3 = 60 would not fit 40 images with room for previews
    assert n == 1 and 20 * n + colorist.PREVIEW_RESERVE <= 40
    assert colorist.stills_per_clip(ctx, 8) == 3 and colorist.stills_per_clip(ctx, 100) == 1
    plan = ReelPlan.model_validate_json(json.dumps(director_plan(project, cfg)))
    twenty = plan.model_copy(update={"clips": [plan.clips[0].model_copy(update={"id": f"k{i}"}) for i in range(20)]})
    stills = colorist.base_stills(ctx, 1, twenty, [])
    assert len(stills) == 20 and len(stills) + colorist.PREVIEW_RESERVE <= 40


def test_too_many_clips_show_an_even_subset_and_say_so(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    cfg.agents.colorist.max_images = 16  # room for 10 clips' stills after the preview reserve
    ctx = context(project, cfg, FakeRunner({}))
    plan = ReelPlan.model_validate_json(json.dumps(director_plan(project, cfg)))
    many = plan.model_copy(update={"clips": [plan.clips[0].model_copy(update={"id": f"k{i}"}) for i in range(30)]})
    shown = colorist.shown_clips(ctx, many.clips)
    ids = [c.id for c in shown]
    assert len(ids) == 10 and ids[0] == "k0" and ids[-1] == "k29" and ids == sorted(ids, key=lambda x: int(x[1:]))
    stills = colorist.base_stills(ctx, 1, many, [])
    assert len(stills) == 10
    runner = FakeRunner({"colorist": [lambda call: colorist_script()(call)]})
    try:
        colorist.run_base(context(project, cfg, runner), 1, many, [])
    except Exception:  # the scripted answer is for three clips; only the prompt matters here
        pass
    text = " ".join(b for b in runner.calls[0].content if isinstance(b, str))
    assert "stills are given for 10 of them" in text
