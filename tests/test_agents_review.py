import json
from pathlib import Path

from editz.agents.checkpoints import ScriptedConsole, checkpoint1, checkpoint2, split_stage
from editz.agents.review import CSP, draft_page, plan_page, plan_section
from editz.edit import ReelPlan

EVIL = '<script>alert(1)</script><img src="http://evil.example/x.png">'


def plan() -> ReelPlan:
    return ReelPlan.model_validate_json(json.dumps({"version": 1,
        "clips": [{"id": "a", "source": "S1", "in_s": 1.0, "out_s": 3.0, "intent": EVIL}],
        "cues": [{"role": "hook", "text": EVIL, "start_s": 0, "end_s": 1.5}],
        "music": {"track": "t", "start_s": 0.25, "reason": EVIL},
        "fonts": {"display": "Anton", "body": "Inter", "reason": EVIL}}))


def test_pages_escape_everything_and_stay_local(tmp_path: Path):
    page = tmp_path / "review" / "plan.html"
    thumb = tmp_path / "reels" / "1" / "t.jpg"
    thumb.parent.mkdir(parents=True)
    thumb.write_bytes(b"x")
    section = plan_section(page, plan(), [(0.0, 2.0)], {"a": [thumb]}, None, EVIL,
                           [{"source": "S1", "files": [EVIL], "in_s": 1.0, "out_s": 3.0, "frames": (10, 30)}], EVIL, 180)
    html = plan_page(page, "trip", [section]).read_text()
    assert "<script>" not in html and 'src="http' not in html and "&lt;script&gt;" in html
    assert CSP in html and 'src="../reels/1/t.jpg"' in html
    draft = draft_page(tmp_path / "review" / "reel-1.html", "trip", 1, tmp_path / "reels/1/draft.mp4",
                       {"duration_s": 6.0, "beats": {"ok": True}, "fits": {"reels": True}, "music": {}},
                       [{"name": "warm", "reason": EVIL, "still": None}], "warm",
                       [{"stage": "compose", "issue": EVIL}]).read_text()
    assert "<script>" not in draft and "../reels/1/draft.mp4" in draft and "(chosen)" in draft


def test_checkpoint_answers():
    c = ScriptedConsole(["x", "f", "", "f", "tighter", ])
    assert checkpoint1(c, "p.html").text == "tighter"
    assert checkpoint1(ScriptedConsole(["e"]), "p").action == "edited"
    assert checkpoint2(ScriptedConsole(["3"]), "p", 3).look == 2
    d = checkpoint2(ScriptedConsole(["f", "keep the rider in frame", "camera", "cameraman"]), "p", 3)
    assert (d.stage, d.text) == ("cameraman", "keep the rider in frame")
    assert checkpoint2(ScriptedConsole(["f", "Colorist look: less teal"]), "p", 3).stage == "colorist-look"
    assert split_stage("compose: move the caption up") == ("compose", "move the caption up")
    assert split_stage("just better") == (None, "just better")
