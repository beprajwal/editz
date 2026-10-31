import json

import pytest
from pydantic import ValidationError

from editz.assetlib.plan import asset_uses, render_plan_data
from editz.compose import plan_digest
from editz.edit import ReelPlan, SfxCue
from editz.sfxcue import Anchors, SfxCueError, anchors_for, resolve_at, resolve_cues
from editz.timeline import reel_timeline

SID = "VID_20261012_101500_007"


def plan(**over) -> ReelPlan:
    data = {"version": 1, "clips": [
        {"id": "c1", "source": SID, "in_s": 0.0, "out_s": 2.0},
        {"id": "c2", "source": SID, "in_s": 4.0, "out_s": 7.0,
         "speed": [{"from_s": 4.0, "to_s": 5.0, "speed": 0.5}, {"from_s": 5.0, "to_s": 6.0, "speed": 2.0}]}],
        "cues": [{"role": "hook", "text": "Look", "start_s": 0.2, "end_s": 1.5},
                 {"role": "caption", "text": "Up", "start_s": 2.5, "end_s": 3.0},
                 {"role": "caption", "text": "Down", "start_s": 3.5, "end_s": 4.0}],
        "fonts": {"display": "Anton", "body": "Inter"},
        "music": {"track": "click", "start_s": 1.0}}
    data.update(over)
    return ReelPlan.model_validate_json(json.dumps(data))


def cue(at, **kw) -> dict:
    return {"sound": {"ref": "whoosh-air@1"}, "at": at, **kw}


def test_cue_defaults_and_bounds():
    c = SfxCue.model_validate_json(json.dumps(cue("cut:c2")))
    assert (c.align, c.gain_db, c.pan, c.auto) == ("peak", 0.0, 0.0, False)
    assert SfxCue.model_validate_json(json.dumps(cue(1.25))).at == 1.25
    for bad in ({"at": "bar:1"}, {"at": "beat:0"}, {"at": "cue:title"}, {"at": -1.0}, {"gain_db": 7.0},
                {"pan": 1.5}, {"align": "middle"}, {"extra": 1}, {"at": "cut:C2"}):
        with pytest.raises(ValidationError):
            SfxCue.model_validate_json(json.dumps({**cue("cut:c2"), **bad}))


def test_plan_checks_clip_anchors():
    assert len(plan(sfx=[cue("cut:c2"), cue("ramp:c2:2"), cue("drop:1"), cue("cue:caption:2")]).sfx) == 4
    with pytest.raises(ValidationError, match="no clip with that id"):
        plan(sfx=[cue("cut:c9")])
    with pytest.raises(ValidationError, match="has no speed segments"):
        plan(sfx=[cue("ramp:c1")])
    with pytest.raises(ValidationError):
        plan(sfx=[cue(0.0)] * 61)


def test_sounds_are_asset_uses_and_empty_sfx_keeps_cache_identity():
    p = plan(sfx=[cue("cut:c2"), cue(1.0, sound={"ref": "riser-soft@1"})])
    assert [(k, w) for k, _, w in asset_uses(p)] == [("sound", "sfx:0"), ("sound", "sfx:1")]
    assert "sfx" not in render_plan_data(plan()) and len(render_plan_data(p)["sfx"]) == 2
    assert plan_digest(plan()) == plan_digest(plan(sfx=[])) != plan_digest(p)


def test_placeholder_needs_a_sound_request():
    with pytest.raises(ValidationError, match="no asset request"):
        plan(sfx=[cue("cut:c2", sound={"ref": "new:boom"})])
    req = {"id": "boom", "kind": "transition", "intent": "a boom", "fallback_ref": "impact-sub@1",
           "justification": "none fits"}
    with pytest.raises(ValidationError, match="must have kind sound"):
        plan(sfx=[cue("cut:c2", sound={"ref": "new:boom"})], asset_requests=[req])
    assert plan(sfx=[cue("cut:c2", sound={"ref": "new:boom"})], asset_requests=[{**req, "kind": "sound"}])


def test_anchors_from_the_timeline_and_grid():
    p = plan()
    timings = reel_timeline([(c, 25.0, round(c.in_s * 25), round(c.out_s * 25)) for c in p.clips], 25,
                            "none", "blend")
    # c2: 1 s at 0.5x = 2 s, 1 s at 2x = 0.5 s, 1 s at 1x: starts at 2.0, changes at 4.0 and 4.5; ends at 5.5
    a = anchors_for(p, timings, beats=[0.5, 1.0, 1.5, 2.0, 7.0], downbeats=[1.0, 3.0], drops=[3.5, 9.0])
    assert a.duration_s == pytest.approx(5.5, abs=0.05)  # 12.5 frames at 2x round up
    assert a.cuts == {"c1": 0.0, "c2": 2.0} and a.ramps == {"c1": [], "c2": [4.0, 4.5]}
    assert a.beats == [0.0, 0.5, 1.0] and a.downbeats == [0.0, 2.0] and a.drops == [2.5]  # 7.0 - 1.0 = 6 > 5.5
    assert resolve_at("cut:c2", a) == 2.0 and resolve_at("ramp:c2", a) == 4.0 and resolve_at("ramp:c2:2", a) == 4.5
    assert resolve_at("beat:2", a) == 0.5 and resolve_at("downbeat:2", a) == 2.0 and resolve_at("drop:1", a) == 2.5
    assert resolve_at("cue:hook", a) == 0.2 and resolve_at("cue:caption:2", a) == 3.5
    assert resolve_at("drop:2", a) is None and resolve_at("cue:cta", a) is None and resolve_at(9.0, a) is None


def test_resolution_order_errors_and_authored_cues_replace_auto():
    a = Anchors(duration_s=10.0, cuts={"c1": 0.0, "c2": 2.0}, beats=[0.0, 0.5, 1.0, 1.5, 2.1], drops=[6.0])
    p = plan(sfx=[cue(5.0), cue("cut:c2", auto=True), cue("drop:1", auto=True), cue("drop:2", auto=True),
                  cue("beat:5"), cue(3.0, auto=True)])
    placed = resolve_cues(p.sfx, a)
    # beat:5 (2.1 s) replaces the automatic cut:c2 (2.0 s, closer than REPLACE_S); drop:2 is not on the reel
    assert [(c.index, c.t) for c in placed] == [(4, 2.1), (5, 3.0), (0, 5.0), (2, 6.0)]
    same = plan(sfx=[cue("cut:c2", auto=True), cue("cut:c2", sound={"ref": "impact-sub@1"})])
    assert [c.index for c in resolve_cues(same.sfx, a)] == [1]
    near = plan(sfx=[cue("cut:c2", auto=True), cue("drop:1", auto=True, sound={"ref": "impact-sub@1"}),
                     cue("cut:c2", auto=True, sound={"ref": "impact-sub@1"})])
    b = Anchors(duration_s=10.0, cuts={"c1": 0.0, "c2": 2.0}, drops=[2.5])
    assert [c.index for c in resolve_cues(near.sfx, b)] == [0, 2]  # the drop 0.5 s after the cut's pair is left out
    with pytest.raises(SfxCueError, match="not on this reel"):
        resolve_cues(plan(sfx=[cue("drop:2")]).sfx, a)
