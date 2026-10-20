from types import SimpleNamespace

from editz.agents.asset_plan import invention_caps
from editz.agents.context import RunContext, RunOptions
from editz.config import Config
from test_expansion import plan


def ctx(**kwargs):
    return RunContext(SimpleNamespace(name="test"), Config(), RunOptions(**kwargs), None, None, None)


def requested(reel=1):
    return plan(reel=reel, filters=[{"ref": "new:warm"}], asset_requests=[{
        "id": "warm", "kind": "filter", "intent": "warm", "fallback_ref": "warm@1", "justification": "new mood"}])


def test_invention_is_shared_across_reels_and_off_stays_off():
    assert not invention_caps(ctx(), [requested()])
    assert invention_caps(ctx(), [requested(1), requested(2)])
    assert invention_caps(ctx(invent="off", brief="experimental"), [requested()])


def test_brief_escalation_has_maximum_and_auto_does_not_escalate():
    assert ctx(brief="an experimental signature style").authoring_invention == "normal"
    assert ctx(auto=True, brief="experimental").authoring_invention == "low"
    assert ctx(invent="bold", brief="consistent with earlier reels").authoring_invention == "low"


def test_authoring_scope_survives_resume_and_output_format_changes():
    before = ctx()
    after = ctx(from_stage="director", auto=True, aspects=["16:9"], look="warm")
    assert before.authoring_scope_id == after.authoring_scope_id
    assert before.authoring_scope_id != ctx(brief="a different story").authoring_scope_id
