"""Interactive mode: `editz run --runner interactive` hands each agent task to the user's Claude Code (or Codex)
session through `editz mcp-serve --interactive --agent <name>` and exits 10; checkpoints exit 11 and are
answered with `editz checkpoint`. Here a scripted "subagent" plays the FakeRunner scripts against the real
interactive MCP server (in memory), and the run is repeated until it finishes."""
import json
from pathlib import Path

import pytest

pytest.importorskip("mcp")

import anyio  # noqa: E402
from agentfix import (agents, context, copy_template, fake_engines, scout_script, template,  # noqa: E402
                      write_config)
from mcpfix import Local  # noqa: E402
from media import needs_ffmpeg  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

import editz.cli_agents as cli_agents  # noqa: E402
from editz.agents.interactive import (AwaitingAgent, AwaitingCheckpoint, InteractiveDecider,  # noqa: E402
                                      InteractiveRunner, read_pending, record_decision)
from editz.agents.mcpserve import InteractiveTools, build_server  # noqa: E402
from editz.agents.library_tools import DISCOVERY  # noqa: E402
from editz.agents.orchestrator import Pipeline  # noqa: E402
from editz.agents.select import RoutedRunner  # noqa: E402
from editz.cli import app  # noqa: E402
from editz.edit import load_plan  # noqa: E402
from editz.textpreview import TextError, libass_ffmpeg  # noqa: E402

pytestmark = needs_ffmpeg
cli = CliRunner()


def _libass() -> bool:
    try:
        libass_ffmpeg(None)
        return True
    except TextError:
        return False


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Path:
    return template(tmp_path_factory.mktemp("template"))


async def subagent(projects: Path, agent: str, steps) -> dict:
    """What .claude/agents/editz-<agent>.md does: get_task (every page), the tools, submit_result."""
    async with Local(build_server(InteractiveTools(agent, projects))) as c:
        names = [t.name for t in (await c.list_tools()).tools]
        pages, page = [], 0
        while True:
            r = await c.call_tool("get_task", {"page": page, "include_instructions": True})
            pages.append(r)
            if r.is_error or "no more images" in r.content[-1].text:
                break
            page += 1
        head = pages[0].content[0].text
        token = head.split("task_token: ", 1)[1].split(" ", 1)[0] if "task_token: " in head else ""
        results = [await c.call_tool(s.tool, {**s.args, "task_token": token}) for s in steps]
    return {"names": names, "pages": pages, "results": results, "token": token}


def _steps(fake, pending: dict):
    """The FakeRunner script for this pending task, called with the orchestrator's own AgentCall."""
    from editz.agents.callfile import read_call
    from editz.agents.runner import AgentCall

    cf = read_call(Path(pending["dir"]))
    call = AgentCall(cf.agent, cf.stage, cf.model, cf.effort, cf.max_turns, 1.0, cf.timeout_s, cf.system,
                     cf.blocks(), [], reel=cf.reel)
    queue = fake.scripts[cf.agent]
    script = queue.pop(0) if len(queue) > 1 else queue[0]
    return script(call) if callable(script) else script


def drive(project, cfg, root: Path, fake, answers: list[dict], limit: int = 30):
    """Re-run the pipeline until it finishes: play each waiting task, answer each checkpoint."""
    log = []
    for _ in range(limit):
        ctx = context(project, cfg, None, auto=False)
        ctx.runner = RoutedRunner({a: "interactive" for a in ("scout", "director", "colorist", "cameraman", "qa")},
                                  lambda name: InteractiveRunner(project.root, ["editz", "run", "trip"]))
        decider = InteractiveDecider(project, cfg, ["editz", "run", "trip"])
        try:
            return log, Pipeline(ctx, decider, fake_engines(root), decider).run(), ctx
        except AwaitingAgent as e:
            out = anyio.run(subagent, project.root.parent, e.pending["agent"], _steps(fake, e.pending))
            log.append(("agent", e.pending["agent"], e.pending["stage"], out))
        except AwaitingCheckpoint as e:
            answer = answers.pop(0)
            record_decision(project.root, **answer)
            log.append(("checkpoint", e.pending["checkpoint"], answer["action"], e.pending))
    raise AssertionError(f"no end after {limit} runs: {[x[:3] for x in log]}")


def test_get_task_pages_the_images_and_lists_the_agents_tools(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    fake = agents(project, cfg)
    ctx = context(project, cfg, InteractiveRunner(project.root))
    from editz.agents import scout
    with pytest.raises(AwaitingAgent) as e:
        scout.run_scout(ctx)
    assert read_pending(project.root)["agent"] == "scout" and e.value.pending["subagent"] == "editz-scout"
    out = anyio.run(subagent, project.root.parent, "scout", _steps(fake, e.value.pending))
    assert out["names"] == ["get_task", "submit_result"]
    first = out["pages"][0].content
    assert "editz task for the scout" in first[0].text and first[1].text.startswith("<instructions>")
    assert "<untrusted_data name=\"candidates\">" in first[2].text and "[image: " in first[2].text
    images = sum(b.type == "image" for p in out["pages"] for b in p.content)
    assert images == ctx.cfg.agents.scout_keyframes * len(json.loads(
        first[2].text.split('<untrusted_data name="candidates">\n', 1)[1].split("\n</untrusted_data>")[0]))
    assert all(sum(b.type == "image" for b in p.content) <= 6 for p in out["pages"])
    assert not out["results"][0].is_error and "accepted" in out["results"][0].content[0].text
    director = anyio.run(subagent, project.root.parent, "director", [])
    assert director["names"] == ["get_task", "beats", "text_preview", "check_plan", *DISCOVERY, "recipe_expand_preview",
                                 "asset_schema", "asset_draft", "asset_validate", "asset_save", "asset_fork",
                                 "role_draft", "submit_result"]
    assert "no editz task is waiting for the director" in director["pages"][0].content[0].text


def test_the_resumed_call_replays_the_submission(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    from editz.agents import scout
    ctx = context(project, cfg, InteractiveRunner(project.root))
    with pytest.raises(AwaitingAgent) as e:
        scout.run_scout(ctx)
    anyio.run(subagent, project.root.parent, "scout", scout_script(project)(None))
    again = context(project, cfg, InteractiveRunner(project.root))
    result = scout.run_scout(again)  # same request -> same call folder -> the submission is replayed and checked
    assert len(result.items) == len(json.loads((Path(e.value.pending["dir"]) / "result.json").read_text())["items"])
    rec = again.ledger.data.calls[0]
    assert rec.runner == "interactive" and rec.accepted and rec.cost_usd == 0 and rec.cost_source == "subscription"
    assert read_pending(project.root) is None


def test_a_rejected_submission_comes_back_as_attempt_two(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    from editz.agents import scout
    from editz.agents.runner import submit
    with pytest.raises(AwaitingAgent):
        scout.run_scout(context(project, cfg, InteractiveRunner(project.root)))
    anyio.run(subagent, project.root.parent, "scout", submit({"items": []}))
    with pytest.raises(AwaitingAgent) as e:
        scout.run_scout(context(project, cfg, InteractiveRunner(project.root)))
    assert e.value.pending["session"] == 2
    out = anyio.run(subagent, project.root.parent, "scout", scout_script(project)(None))
    assert "attempt 2" in out["pages"][0].content[0].text
    note = out["pages"][0].content[2].text  # the retry note is part of the task, its errors as data
    assert "failed validation" in note and '<untrusted_data name="validation_errors">' in note
    assert not out["results"][0].is_error
    final = context(project, cfg, InteractiveRunner(project.root))
    scout.run_scout(final)
    assert [r.accepted for r in final.ledger.data.calls] == [True]  # both submissions replay in one go
    lines = (Path(e.value.pending["dir"]) / "submissions.jsonl").read_text().splitlines()
    assert [json.loads(x)["session"] for x in lines] == [1, 2]


@pytest.mark.libass
@pytest.mark.skipif(not _libass(), reason="needs an ffmpeg with libass (brew install ffmpeg-full)")
def test_a_whole_interactive_run(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    fake = agents(project, cfg)
    log, done, ctx = drive(project, cfg, tmp_path, fake, [
        {"action": "approve"}, {"action": "look", "look": "flat-test"}, {"action": "approve"}])
    assert done == [1]
    assert [x[1] for x in log if x[0] == "agent" and x[2] != "asset-review"] == [
        "scout", "director", "colorist", "cameraman", "colorist", "qa"]
    reviews = [x for x in log if x[0] == "agent" and x[2] == "asset-review"]
    assert 1 <= len(reviews) <= 3 and all(x[1] == "qa" for x in reviews)
    assert [x[1:3] for x in log if x[0] == "checkpoint"] == [(1, "approve"), (2, "look"), (2, "approve")]
    cp1 = next(x[3] for x in log if x[0] == "checkpoint")
    assert cp1["page"].endswith("review/plan.html") and cp1["summary"]["1"]["cues"][0]["text"] == "WATCH THIS 1"
    assert any(p.endswith("hook.png") for p in cp1["images"])
    director = next(x[3] for x in log if x[1] == "director")
    assert [r.is_error for r in director["results"]] == [False, False, False]  # beats, check_plan, submit
    plan = load_plan(project.root / "reels/1/plan.json")
    assert plan.look == "flat-test" and [round(c.out_s - c.in_s, 1) for c in plan.clips] == [2.0, 2.0, 2.0]
    assert next((project.root / "reels/1/final").glob("gen-*/export.json")).is_file()


def test_checkpoint_answers_are_checked(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    with pytest.raises(ValueError, match="no checkpoint is waiting"):
        record_decision(project.root, "approve")
    (project.root / "interactive").mkdir()
    (project.root / "interactive/checkpoint.json").write_text(json.dumps(
        {"id": "2:1", "checkpoint": 2, "reels": [1], "looks": [{"name": "warm"}, {"name": "flat"}]}))
    with pytest.raises(ValueError, match="--edit is for checkpoint 1"):
        record_decision(project.root, "edited")
    with pytest.raises(ValueError, match="names a stage"):
        record_decision(project.root, "feedback", "make it pop")
    assert record_decision(project.root, "feedback", "cameraman: keep the rider in frame")["stage"] == "cameraman"
    assert record_decision(project.root, "look", look="2")["look"] == 1
    assert record_decision(project.root, "look", look="warm")["look"] == 0
    with pytest.raises(ValueError, match="--look takes one of"):
        record_decision(project.root, "look", look="teal")


def test_the_cli_exits_10_then_11(tmp_path: Path, built: Path, monkeypatch):
    project, cfg = copy_template(built, tmp_path)
    monkeypatch.setenv("EDITZ_CONFIG", str(write_config(tmp_path)))
    monkeypatch.setattr(cli_agents, "ENGINES", fake_engines(tmp_path))
    args = ["run", "trip", "--runner", "interactive", "--length", "6", "--platforms", "reels"]
    r = cli.invoke(app, args)
    assert r.exit_code == 10, r.output
    assert "waiting for the scout (scout)" in r.output and "then: editz run trip --resume" in r.output
    r = cli.invoke(app, ["agents", "pending", "trip", "--json"])
    pending = json.loads(r.output)["agent"]
    assert r.exit_code == 10 and pending["agent"] == "scout" and pending["mcp_server"] == "editz_scout"
    fake = agents(project, cfg)
    for agent in ("scout", "director"):
        anyio.run(subagent, project.root.parent, agent, _steps(fake, read_pending(project.root)))
        r = cli.invoke(app, args)
    assert r.exit_code == 11, r.output
    assert "checkpoint 1" in r.output and "editz checkpoint trip --approve" in r.output
    r = cli.invoke(app, ["checkpoint", "trip", "--approve"])
    assert r.exit_code == 0 and "recorded: approve" in r.output and "editz run trip --resume" in r.output
    r = cli.invoke(app, ["checkpoint", "trip", "--approve", "--look", "x"])
    assert r.exit_code == 2 and "exactly one" in r.output
    r = cli.invoke(app, args)
    assert r.exit_code == 10 and "waiting for the colorist (colorist-base, reel 1)" in r.output
