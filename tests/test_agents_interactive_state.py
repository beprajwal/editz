"""Interactive/served-call state under concurrency and task changes (ported from the independent review of the
Plan 4 prototype: P4-M1 task binding, P4-M2 shared counters, P4-M3/M3b image accounting per session, P4-M7 a rejected approval). No network,
no media; the files go to a temp folder."""
import json
import secrets
import tempfile
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pytest
from editz.agents.binding import Binding, Bound, binder
from editz.agents.callfile import CallFile
from editz.agents.context import RunContext, RunOptions
from editz.agents.interactive import AwaitingCheckpoint, InteractiveDecider, InteractiveRunner, record_decision
from editz.agents.mcpserve import InteractiveTools
from editz.agents.orchestrator import Pipeline
from editz.agents.runner import AgentCall, ImageBlock, ImageBudget, Submission, ToolResult, ToolSpec
from editz.agents.schemas import QAOutput
from editz.agents.served import ServedCall, read_state
from editz.config import Config
from editz.fsutil import write_json
from editz.project import Manifest, Project

ROOT = Path(tempfile.mkdtemp(prefix="editz-state-"))


def project_scope(name):
    root = ROOT / "projects" / name
    root.mkdir(parents=True)
    project = Project(root, Manifest(name=name, created_at=datetime.now(UTC)))
    project.save()
    cfg = Config()
    ctx = RunContext.reopen(project, cfg, RunOptions(), root / "runs" / "test", [], [])
    return project, ctx.scope()


def cf(name, *, key=None, images=1, turns=2, kind="qa", tools=None):
    project, scope = project_scope(name)
    return CallFile(key=key or name, agent="qa", stage="qa", model="test", effort="low", max_turns=turns,
                    max_images=images, prompt_images=0, timeout_s=1, system="Review this project.",
                    content=[{"text": "Review " + name}], tools=tools or ["submit_result"],
                    submit_help="Submit QA", binding=Binding(kind, {"ids": [], "room": 30, "auto": 0}).to_json(),
                    scope=scope)


def put_call(c):
    folder = Path(c.scope["project"]) / "interactive" / "calls" / c.key
    write_json(folder / "call.json", c.model_dump(mode="json"))
    return folder


def pending(c, folder, timestamp):
    write_json(Path(c.scope["project"]) / "interactive" / "pending.json",
               {"key": c.key, "agent": c.agent, "stage": c.stage, "dir": str(folder), "created_at": timestamp,
                "project": Path(c.scope["project"]).name, "session": c.session, "nonce": secrets.token_hex(8)})


def cheap_image_tool(ctx, tctx, params):
    """Only the expensive image renderer is replaced; the binding registry, ImageBudget, ServedCall lock/replay
    and on-disk state are real."""
    def image(_):
        if not tctx.budget.take():
            return ToolResult("image budget spent", is_error=True)
        return ToolResult("rendered", [ImageBlock(ROOT / "not-read.png", "probe")])
    return Bound(QAOutput, [ToolSpec("preview", "probe", {"type": "object"}, image),
                           ToolSpec("ping", "probe", {"type": "object"}, lambda _: ToolResult("pong"))])


@pytest.fixture(autouse=True)
def probe_kind():
    """Registered per test; conftest's _restore_binders removes it again."""
    binder("review_budget_probe", "review-probe", QAOutput, ("preview", "ping"))(cheap_image_tool)


def stale_counters(expect_fixed=False):
    c = cf("concurrent", kind="review_budget_probe", tools=["preview", "ping", "submit_result"], images=1, turns=2)
    folder = put_call(c)
    a, b = ServedCall(folder), ServedCall(folder)
    first = a.call("preview", {})
    second = b.call("preview", {})
    state = read_state(folder)["sessions"]["1"]
    print("COUNTERS", json.dumps({"max_images": 1, "max_non_submit_calls": 1,
          "returned_images": len(first.images) + len(second.images),
          "first_error": first.is_error, "second_error": second.is_error,
          "persisted_images": state["images"], "persisted_calls": state["tool_calls"]}))
    if expect_fixed:
        assert second.is_error and not second.images
        assert state["images"] == 1
    else:
        assert not second.is_error and len(first.images) + len(second.images) == 2
    assert state["tool_calls"] == ["preview"]  # history lost one call


def switched_task(expect_fixed=False):
    a = cf("project-a")
    folder_a = put_call(a)
    pending(a, folder_a, "2026-10-19T00:00:00Z")
    # A scoped root avoids the other repro's pending tasks.
    server = InteractiveTools("qa", ROOT / "projects")
    first, error = server.call("get_task", {})
    assert not error and "project-a" in first[0]["text"]
    head = first[0]["text"]
    token = head.split("task_token: ", 1)[1].split(" ", 1)[0] if "task_token: " in head else None
    b = cf("project-b")
    folder_b = put_call(b)
    pending(b, folder_b, "2026-10-19T00:00:01Z")
    args = {"passed": True, "notes": "Reviewed project A only"}
    if token:
        args["task_token"] = token
    submitted, error = server.call("submit_result", args)
    print("SWITCH", json.dumps({"seen_task": first[0]["text"], "submit_error": error,
          "a_has_result": (folder_a / "result.json").is_file(),
          "b_result": json.loads((folder_b / "result.json").read_text())
                      if (folder_b / "result.json").exists() else None}))
    if expect_fixed:
        assert not (folder_b / "result.json").exists(), "A's verdict must never be accepted into B"
        assert error or (folder_a / "result.json").exists(), "Either pin A or reject the changed task"
    else:
        assert not error and not (folder_a / "result.json").exists()
        assert json.loads((folder_b / "result.json").read_text())["notes"] == "Reviewed project A only"


def accounting(expect_fixed=False):
    c = cf("accounting", kind="review_budget_probe", tools=["preview", "ping", "submit_result"], images=2, turns=4)
    folder = put_call(c)
    served = ServedCall(folder)
    served.call("preview", {})
    served.call("submit_result", {"passed": True})
    # As in run_agent, a resumed orchestrator starts its budget at max_images-prompt_images.
    sub, budget = Submission(QAOutput), ImageBudget(2)
    call = AgentCall(c.agent, c.stage, c.model, c.effort, c.max_turns, 1, c.timeout_s, c.system, [],
                     [sub.tool("QA")], key=c.key, max_images=2, binding=Binding.from_json(c.binding),
                     scope=c.scope, budget=budget)
    outcome = InteractiveRunner(Path(c.scope["project"])).run(call, ROOT / "unused")
    print("ACCOUNTING", json.dumps({"actual_images": read_state(folder)["sessions"]["1"]["images"],
          "ledger_will_record_images": call.max_images-budget.left, "tool_calls": outcome.tool_calls}))
    assert sub.accepted is not None and budget.left == (1 if expect_fixed else 2)


def test_two_servers_share_one_budget_and_history():
    stale_counters(expect_fixed=True)


def test_a_submission_without_its_task_token_fails_closed():
    switched_task(expect_fixed=True)


def test_a_task_token_pins_the_task_it_was_given_for():
    a = cf("pinned-a")
    folder_a = put_call(a)
    pending(a, folder_a, "2026-10-19T00:00:00Z")
    server = InteractiveTools("qa", ROOT / "projects")
    first, error = server.call("get_task", {"project": "pinned-a"})
    token = first[0]["text"].split("task_token: ", 1)[1].split(" ", 1)[0]
    assert not error and token.startswith("pinned-a:")
    b = cf("pinned-b")
    pending(b, put_call(b), "2026-10-19T00:00:01Z")
    _, error = server.call("get_task", {})
    assert error  # two projects wait: ambiguous without project, fail closed
    _, error = server.call("submit_result", {"passed": True, "notes": "A", "task_token": token})
    assert not error and json.loads((folder_a / "result.json").read_text())["notes"] == "A"
    _, error = server.call("submit_result", {"passed": True, "task_token": token.rsplit(":", 1)[0] + ":0000"})
    assert error  # a stale or forged nonce names no waiting task


def test_replayed_interactive_results_charge_their_images():
    accounting(expect_fixed=True)


def shared_image_state():
    c = cf("shared-image", kind="review_budget_probe", tools=["preview", "ping", "submit_result"],
                 images=1, turns=6)
    folder = put_call(c)
    a, b = ServedCall(folder), ServedCall(folder)
    assert not a.call("preview", {}).is_error
    # Plenty of turns left: this refusal must be the image cap, not the turn cap.
    second = b.call("preview", {})
    assert second.is_error and "image budget" in second.text
    assert not a.call("ping", {}).is_error
    state = read_state(folder)["sessions"]["1"]
    assert state["images"] == 1
    assert state["tool_calls"] == ["preview", "preview", "ping"]
    print("PASS shared_image_state", json.dumps(state))


def two_session_accounting():
    c = cf("two-sessions", kind="review_budget_probe", tools=["preview", "ping", "submit_result"],
                 images=4, turns=6)
    folder = put_call(c)
    served = ServedCall(folder)
    assert not served.call("preview", {}).is_error
    assert served.call("submit_result", {"passed": False, "issues": []}).is_error
    sub, budget = Submission(QAOutput), ImageBudget(4)
    call = AgentCall(c.agent, c.stage, c.model, c.effort, c.max_turns, 1, c.timeout_s, c.system, [],
                     [sub.tool("QA")], key=c.key, max_images=4, binding=Binding.from_json(c.binding),
                     scope=c.scope, budget=budget)
    runner = InteractiveRunner(Path(c.scope["project"]))
    first = runner.run(call, ROOT / "unused")
    first_images = call.max_images - budget.left
    assert sub.accepted is None and first_images == 1

    second_cf = c.model_copy(update={"session": 2})
    put_call(second_cf)
    served2 = ServedCall(folder)
    assert not served2.call("preview", {}).is_error
    assert not served2.call("submit_result", {"passed": True}).is_error
    budget.left = call.max_images  # run_agent resets this before a retry session
    second = runner.run(replace(call, session=2), ROOT / "unused")
    second_images = call.max_images - budget.left
    actual = sum(s["images"] for s in read_state(folder)["sessions"].values())
    print("ACCOUNTING_RETRY", json.dumps({"actual_images": actual,
          "first_ledger_images": first_images, "second_ledger_images": second_images,
          "first_tools": first.tool_calls, "second_tools": second.tool_calls}))
    assert sub.accepted is not None
    assert first_images + second_images == actual, "Do not charge session 1 images again in session 2"
    assert second.tool_calls == ["preview", "submit_result"], "Each outcome must list only its new tool calls"


def test_the_image_cap_is_shared_and_every_call_recorded():
    shared_image_state()


def test_a_retry_charges_only_its_own_session():
    two_session_accounting()


def test_a_rejected_approval_asks_again_instead_of_looping():
    project, _ = project_scope("bad-approval")
    cfg = Config()
    ctx = RunContext.create(project, cfg, RunOptions(), None)
    decider = InteractiveDecider(project, cfg)
    pipeline = Pipeline(ctx, decider, decider=decider)
    pipeline.render_plans = lambda reels: Path(ROOT / "review.html")
    calls = []

    class ApprovalLoop(Exception):
        pass

    def recheck(reels, save=False):
        calls.append(1)
        if len(calls) >= 4:
            raise ApprovalLoop("same saved approve decision replayed 4 times without yielding for a new answer")
        return ["edited plan fails validation"]

    pipeline.recheck = recheck
    write_json(project.root / "interactive" / "checkpoint.json",
               {"id": "1:1", "checkpoint": 1, "reels": [1], "looks": []})
    record_decision(project.root, "approve")

    with patch("editz.agents.interactive.plan_summary", return_value={}), \
         patch("editz.agents.interactive.review_images", return_value=[]):
        try:
            pipeline.checkpoint1([1])
        except AwaitingCheckpoint:
            assert len(calls) == 1
            assert not (project.root / "interactive" / "decision.json").exists()
        except ApprovalLoop as e:
            raise AssertionError(str(e)) from e
        else:
            raise AssertionError("Invalid plan must not be approved")
