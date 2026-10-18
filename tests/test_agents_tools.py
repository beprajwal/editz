import json
from pathlib import Path

import pytest
from agentfix import TRACK_ID, copy_template, fake_stitch, fake_track, template
from images import still
from media import SID, needs_ffmpeg

from editz.agents.runner import ImageBudget
from editz.agents.stills import StitchedClip
from editz.agents.tools import (
    ToolContext, beats_tool, grade_preview_tool, look_preview_tool, stitched_view_tool, text_preview_tool,
    track_query_tool,
)
from editz.config import music_root
from editz.stitch import StitchJob, StitchParams
from editz.track import stitched_input

pytestmark = needs_ffmpeg


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Path:
    return template(tmp_path_factory.mktemp("template"))


@pytest.fixture
def ctx(tmp_path: Path, built: Path) -> ToolContext:
    project, cfg = copy_template(built, tmp_path)
    return ToolContext(project, cfg, project.root / "runs" / "t" / "tools", ImageBudget(2), ["reels"])


def test_beats_window_and_unknown_ids(ctx: ToolContext):
    tool = beats_tool(ctx, {TRACK_ID: music_root(ctx.cfg) / "click.mp3"})
    out = json.loads(tool.handler({"track": TRACK_ID, "from_s": 2.0, "to_s": 6.0}).text)
    assert out["bpm"] == pytest.approx(120, abs=2) and all(2.0 <= b <= 6.0 for b in out["beats"])
    assert 7 <= len(out["beats"]) <= 9 and len(out["energy_2hz"]) in (8, 9)
    bad = tool.handler({"track": "../../etc/passwd"})
    assert bad.is_error and "unknown track id" in bad.text
    assert tool.handler({"track": TRACK_ID, "from_s": 5, "to_s": 200}).is_error  # window too long
    assert tool.handler({"track": TRACK_ID, "path": "/tmp/x"}).is_error  # unknown argument


def test_image_tools_write_inside_the_run_and_respect_the_budget(ctx: ToolContext, tmp_path: Path):
    s = still(tmp_path / "s.png")
    grade = grade_preview_tool(ctx, {"s": s})
    first = grade.handler({"still": "s", "color": {"exposure": 20}})
    assert not first.is_error and first.images[0].path.parent == ctx.out_dir
    look = look_preview_tool(ctx, {"s": s})
    assert not look.handler({"still": "s", "look": {"name": "x", "colour": {"eq": {"saturation": 1.3}}}}).is_error
    third = grade.handler({"still": "s", "color": {"exposure": 1}})
    assert third.is_error and "image budget" in third.text
    assert grade.handler({"still": "/etc/hosts", "color": {}}).is_error
    assert look.handler({"still": "s", "library": "missing", "look": None}).is_error


def test_stitched_view_and_track_query(ctx: ToolContext):
    stitch = fake_stitch(ctx.project.root.parent.parent)
    key = stitch(ctx.project, ctx.cfg, [StitchJob(source=SID, in_s=4.0, out_s=6.0, params=StitchParams())])[0]["key"]
    tf, _ = fake_track()(ctx.project, stitched_input(ctx.project, key), ctx.cfg, 4.0, 6.0)
    view = stitched_view_tool(ctx, {"a": StitchedClip(key, 10.0, 40, 60)})
    out = view.handler({"clip": "a", "t": 9.0, "yaw": 30, "pitch": 0, "fov": 70})
    assert not out.is_error and json.loads(out.text)["t_used"] == 5.9  # clamped into the clip
    assert view.handler({"clip": "z", "t": 4, "yaw": 0, "pitch": 0}).is_error
    q = json.loads(track_query_tool(ctx, {"a": tf}).handler({"clip": "a", "from_s": 4.0, "to_s": 5.0}).text)
    assert q["space"] == "stitched" and q["primary"] == 1 and len(q["tracks"][0]["samples_t_yaw_pitch_w_h"]) == 6


def test_text_preview_renders_or_reports_layout(ctx: ToolContext, tmp_path: Path):
    tool = text_preview_tool(ctx, {"s": still(tmp_path / "t.png", width=540, height=960)})
    out = tool.handler({"still": "s", "hook": "WATCH THIS", "display": "Test Display", "body": "Test Body"})
    assert not out.is_error and json.loads(out.text)["items"][0]["role"] == "hook"
    assert tool.handler({"still": "s", "hook": "x", "display": "Nope", "body": "Test Body"}).is_error


def test_tool_errors_hide_paths_and_catalogs(ctx: ToolContext, tmp_path: Path):
    s = still(tmp_path / "s.png")
    look = look_preview_tool(ctx, {"s": s})
    out = look.handler({"still": "s", "library": "missing", "look": None})
    assert out.is_error and str(ctx.project.root) not in out.text and "/Users" not in out.text
    unknown = look.handler({"still": "nope", "library": "x", "look": None})
    assert "1 known" in unknown.text and "s" not in unknown.text.split("(")[0].split()[-1:]
    fonts = text_preview_tool(ctx, {"s": s}).handler({"still": "s", "hook": "x", "display": "Nope", "body": "Nope"})
    assert fonts.is_error and "known;" in fonts.text and "Test Display" not in fonts.text


def test_text_preview_never_refunds_an_image_it_did_not_take(ctx: ToolContext, tmp_path: Path):
    ctx.budget.left = 0
    tool = text_preview_tool(ctx, {"s": still(tmp_path / "t.png", width=540, height=960)})
    out = tool.handler({"still": "s", "hook": "HI", "display": "Test Display", "body": "Test Body"})
    assert not out.is_error and "layout only" in out.text and ctx.budget.left == 0
