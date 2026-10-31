"""`editz mcp-serve --call`: the same tools, checks and rules as in-process, over MCP (in memory and stdio)."""
import json
import sys
from pathlib import Path

import pytest

pytest.importorskip("mcp")

import anyio  # noqa: E402
from agentfix import colorist_script, context, copy_template, director_plan, scout_script, template  # noqa: E402
from mcp import Client, StdioServerParameters  # noqa: E402
from mcpfix import CaptureRunner, Local, LoopbackRunner, capture, play  # noqa: E402
from media import needs_ffmpeg  # noqa: E402

from editz.agents import colorist, director, scout  # noqa: E402
from editz.agents.library_tools import DISCOVERY  # noqa: E402
from editz.agents.mcpserve import CallTools  # noqa: E402
from editz.agents.runner import FakeRunner, FakeStep, submit  # noqa: E402
from editz.agents.schemas import ScoutFile  # noqa: E402
from editz.candidates import load_candidates  # noqa: E402
from editz.edit import ReelPlan  # noqa: E402

pytestmark = needs_ffmpeg


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Path:
    return template(tmp_path_factory.mktemp("template"))


def _scored(project) -> ScoutFile:
    cands = load_candidates(project)
    items = [{"candidate": c.id, "score": 8.0, "tags": ["reveal"], "yaw": 0.0, "pitch": 0.0, "description": "x"}
             for c in cands.candidates]
    return ScoutFile.model_validate_json(json.dumps({"candidates_fingerprint": cands.fingerprint, "model": "m",
                                                     "items": items}))


def _director_call(project, cfg):
    ctx = context(project, cfg, CaptureRunner())
    return capture(lambda: director.run_director(ctx, _scored(project), [1], {}))


def test_the_server_lists_exactly_the_calls_tools(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    cap = _director_call(project, cfg)
    served = CallTools(cap.workdir).specs()
    assert [t.name for t in served] == ["beats", "text_preview", "check_plan", *DISCOVERY, "recipe_expand_preview", "asset_schema", "asset_draft", "asset_validate", "asset_save", "asset_fork", "submit_result"]
    assert [t.input_schema for t in served] == [t.input_schema for t in cap.call.tools]

    async def listed():
        from editz.agents.mcpserve import build_server
        async with Local(build_server(CallTools(cap.workdir))) as c:
            return (await c.list_tools()).tools

    tools = anyio.run(listed)
    assert [t.name for t in tools] == ["beats", "text_preview", "check_plan", *DISCOVERY, "recipe_expand_preview", "asset_schema", "asset_draft", "asset_validate", "asset_save", "asset_fork", "submit_result"]
    assert tools[0].input_schema["additionalProperties"] is False


def test_submit_result_checks_and_writes_the_result(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    cap = _director_call(project, cfg)
    good = director_plan(project, cfg)
    results = anyio.run(play, cap.workdir, [FakeStep("submit_result", {"plans": []}),
                                            FakeStep("submit_result", {"plans": [good]}),
                                            FakeStep("submit_result", {"plans": [good]})])
    first = results[0].content[0].text
    assert results[0].is_error and first.startswith('<untrusted_data name="tool_result">') and "at least 1 item" in first
    assert not results[1].is_error and "accepted" in results[1].content[0].text
    assert "already accepted" in results[2].content[0].text
    saved = json.loads((cap.workdir / "result.json").read_text())
    assert saved["plans"][0]["clips"][0]["id"] == "a"
    lines = (cap.workdir / "submissions.jsonl").read_text().splitlines()
    assert [json.loads(x)["accepted"] for x in lines] == [False, True]  # the third call was not a submission
    state = json.loads((cap.workdir / "state.json").read_text())["sessions"]["1"]
    assert state["tool_calls"] == ["submit_result"] * 3


def test_a_new_server_process_keeps_the_submission_count(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    cap = _director_call(project, cfg)
    anyio.run(play, cap.workdir, [FakeStep("submit_result", {"plans": []})])
    again = anyio.run(play, cap.workdir, [FakeStep("submit_result", {"plans": []})])  # a second session
    assert "no submissions left" in again[0].content[0].text or "rejected again" in again[0].content[0].text


def test_images_spend_the_calls_budget_and_turns_are_capped(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    cfg.agents.colorist.max_images, cfg.agents.colorist.max_turns = 4, 6
    plan = ReelPlan.model_validate_json(json.dumps(director_plan(project, cfg)))
    ctx = context(project, cfg, CaptureRunner())
    cap = capture(lambda: colorist.run_base(ctx, 1, plan, []))
    assert cap.call.images == 1  # one still of one clip fits: 3 images are left for previews
    step = FakeStep("grade_preview", {"still": "a-0", "color": {"exposure": 5}})
    r = anyio.run(play, cap.workdir, [step] * 6)
    assert [b.type for b in r[0].content] == ["text", "text", "image"]
    assert not any(x.is_error for x in r[:3])
    assert r[3].is_error and "image budget" in r[3].content[0].text
    assert r[5].is_error and "turn limit" in r[5].content[0].text  # 6 turns: the last is kept for submit_result
    assert json.loads((cap.workdir / "state.json").read_text())["sessions"]["1"]["images"] == 3


def test_the_stdio_server_runs_as_a_subprocess(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    ctx = context(project, cfg, CaptureRunner())
    cands = load_candidates(project).candidates
    cap = capture(lambda: scout.scout_batch(ctx, cands, 1, 1))
    items = scout_script(project)(None)[0].args

    async def go():
        params = StdioServerParameters(command=sys.executable, args=["-m", "editz", "mcp-serve", "--call",
                                                                     str(cap.workdir)])
        async with Client(params) as c:
            names = [t.name for t in (await c.list_tools()).tools]
            return names, await c.call_tool("submit_result", items)

    names, result = anyio.run(go)
    assert names == ["submit_result"] and not result.is_error
    assert (cap.workdir / "result.json").is_file()


def test_scout_and_colorist_through_mcp_match_in_process(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    loop = LoopbackRunner({"scout": [scout_script(project)], "colorist": [colorist_script()]})
    fake = FakeRunner({"scout": [scout_script(project)], "colorist": [colorist_script()]})
    a = scout.run_scout(context(project, cfg, loop), out=tmp_path / "a.json")
    b = scout.run_scout(context(project, cfg, fake), out=tmp_path / "b.json")
    assert a.items == b.items
    plan = ReelPlan.model_validate_json(json.dumps(director_plan(project, cfg)))
    grades = colorist.run_base(context(project, cfg, loop), 1, plan, [])
    assert set(grades) == {"a", "b", "c"}
    assert loop.results[-1][0].content[2].type == "image"  # grade_preview's image came back over MCP


def test_only_the_calls_own_tools_can_be_called(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    ctx = context(project, cfg, CaptureRunner())
    cap = capture(lambda: scout.scout_batch(ctx, load_candidates(project).candidates, 1, 1))
    r = anyio.run(play, cap.workdir, [FakeStep("grade_preview", {"still": "x", "color": {}}),
                                      *submit({"items": []})])
    assert r[0].is_error and "not a tool of this call" in r[0].content[0].text
    assert r[1].is_error and "missing" in r[1].content[0].text  # the stage's own check, served out of process
