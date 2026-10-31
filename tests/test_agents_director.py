import json
from pathlib import Path

import pytest
from agentfix import TRACK_ID, context, copy_template, director_plan, director_script, template
from media import SID, needs_ffmpeg

from editz.agents import director
from editz.agents.context import MustSpec
from editz.agents.runner import FakeRunner
from editz.agents.schemas import DirectorOutput, ScoutFile, ScoutItem
from editz.candidates import load_candidates
from editz.edit import ReelPlan
from editz.music import MusicError

pytestmark = needs_ffmpeg


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Path:
    return template(tmp_path_factory.mktemp("template"))


def _plan(project, cfg, **over) -> ReelPlan:
    return ReelPlan.model_validate_json(json.dumps({**director_plan(project, cfg), **over}))


def checker(ctx, reels=(1,), existing=None, pool=1):
    return director.PlanChecker(ctx, director.allowed_tracks(ctx), list(reels), existing or {}, pool)


def test_director_checks(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    ctx = context(project, cfg, FakeRunner({}))
    good, errors = checker(ctx).one(_plan(project, cfg), 1)
    assert errors == [] and good.platforms == ["reels"] and good.clips[0].stitched is None
    cases = {
        "not a catalog id": {"music": {"track": "other/song.mp3", "start_s": 0.0}},
        "no font family 'Comic'": {"fonts": {"display": "Comic", "body": "Test Body"}},
        "overlap in": {"clips": [{"id": "a", "source": SID, "in_s": 4.0, "out_s": 6.0},
                                 {"id": "b", "source": SID, "in_s": 5.0, "out_s": 7.0}]},
        "past the end": {"clips": [{"id": "a", "source": SID, "in_s": 10.0, "out_s": 13.0}]},
        "needs a hook cue": {"cues": [{"role": "caption", "text": "hi", "start_s": 0, "end_s": 1}]},
        "after the reel": {"cues": [{"role": "hook", "text": "GO", "start_s": 0, "end_s": 1},
                                    {"role": "caption", "text": "late", "start_s": 5.5, "end_s": 9.0}]},
        "must be 4.5-7.5s": {"clips": [{"id": "a", "source": SID, "in_s": 4.0, "out_s": 6.0}]},
    }
    for needle, over in cases.items():
        _, errs = checker(ctx).one(_plan(project, cfg, **over), 1)
        assert any(needle in e for e in errs), (needle, errs)
    with pytest.raises(ValueError, match="catalogue id or a path inside the music folder"):  # Plan 2d: the model refuses it
        _plan(project, cfg, music={"track": "/etc/passwd", "start_s": 0.0})
    _, errs = checker(ctx).one(_plan(project, cfg, music={"track": TRACK_ID, "start_s": 0.4}), 1)
    assert any("not on a downbeat" in e for e in errs)


def test_director_options_and_reels(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    ctx = context(project, cfg, FakeRunner({}), font=("Test Body", "Test Body"), captions="top",
                  must=[MustSpec(SID, 1.0, 2.0)])
    plan, errs = checker(ctx).one(_plan(project, cfg), 1)
    assert plan.fonts.display == "Test Body" and plan.placement == "top"
    assert errs == [f"--must {SID}@1-2: no clip uses it"]
    two = checker(context(project, cfg, FakeRunner({})), reels=(1, 2), pool=100)
    out = DirectorOutput.model_validate_json(json.dumps({"plans": [director_plan(project, cfg, 1, "SAME"),
                                                                   director_plan(project, cfg, 2, "same")]}))
    errs = two.all(out)
    assert any("reuses too much" in e for e in errs) and any("share the hook" in e for e in errs)
    assert two.all(DirectorOutput.model_validate_json(json.dumps({"plans": [director_plan(project, cfg)]}))) == \
        ["plan exactly 2 reel(s); got 1"]


def test_run_director_with_tools(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    runner = FakeRunner({"director": [director_script(project, cfg)]})
    ctx = context(project, cfg, runner)
    c = load_candidates(project).candidates[0]
    sc = ScoutFile(candidates_fingerprint="x", model="m", items=[ScoutItem(candidate=c.id, score=8, tags=["reveal"],
                                                                           yaw=0, pitch=0, description="d")])
    plans = director.run_director(ctx, sc, [1], {})
    call = runner.calls[0]
    assert call.tool_names() == ["beats", "text_preview", "check_plan", "library_search", "library_show",
                                 "recipe_expand_preview", *director.DIRECTOR_AUTHORING, "submit_result"]
    assert call.images == 1 and any('name="music_catalog"' in b for b in call.content if isinstance(b, str))
    beats, checked, accepted = runner.results[0]
    assert json.loads(beats.text)["bpm"] > 100 and json.loads(checked.text)["ok"] and not accepted.is_error
    assert [round(x.out_s - x.in_s, 1) for x in plans[1].clips] == [2.0, 2.0, 2.0]
    assert not (project.root / "reels" / "1" / "plan.json").exists()  # the orchestrator saves plans


def test_director_needs_catalogs_and_candidates(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    ctx = context(project, cfg, FakeRunner({}))
    empty = ScoutFile(candidates_fingerprint="x", model="m", items=[])
    with pytest.raises(director.DirectorError, match="no scored candidates"):
        director.run_director(ctx, empty, [1], {})
    (tmp_path / "music" / "music.json").write_text('{"version": 1, "tracks": []}')
    with pytest.raises(MusicError, match="music catalog is empty"):
        director.run_director(ctx, empty, [1], {})


def test_a_brief_may_ask_for_a_reel_without_text(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    plain = context(project, cfg, FakeRunner({}))
    _, errs = checker(plain).one(_plan(project, cfg, cues=[], fonts=None), 1)
    assert any("needs a hook cue" in e for e in errs)  # without a brief a reel still opens on a hook
    briefed = context(project, cfg, FakeRunner({}), brief="No text at all, just the ride.")
    _, errs = checker(briefed).one(_plan(project, cfg, cues=[], fonts=None), 1)
    assert not any("hook" in e for e in errs), errs
    _, errs = checker(briefed).one(_plan(project, cfg, cues=[{"role": "caption", "text": "hi", "start_s": 0,
                                                              "end_s": 1}]), 1)
    assert any("needs a hook cue" in e for e in errs)  # text, but no hook: still refused


def test_director_checks_format_sections(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    ctx = context(project, cfg, FakeRunner({}))
    sections = [{"name": "before", "first": "a", "last": "a"}, {"name": "switch", "first": "b", "last": "b"},
                {"name": "after", "first": "c", "last": "c"}]
    _, errors = checker(ctx).one(_plan(project, cfg, format={"ref": "before-after@1"}, sections=sections), 1)
    assert "reel 1: assets: section switch: needs one of the transitions whip, zoom, slide, asset" not in errors
    assert "assets: section switch: needs one of the transitions whip, zoom, slide, asset" in errors
    assert any(e.startswith("assets: section before: 33% of the reel") for e in errors)
    _, errors = checker(ctx).one(_plan(project, cfg, format={"ref": "before-after@1"}, sections=sections[:2]), 1)
    assert errors == ["assets: format: sections must be before, switch, after in this order (got before, switch)"]
