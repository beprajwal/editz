"""Bounded closure ordering, retry isolation, and interrupt cleanup; no models or rendering."""
import json
import os
import signal
import sys
import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest

from editz.agents.binding import Binding
from editz.agents.callfile import CallFile
from editz.agents.context import RunContext, RunOptions
from editz.agents.served import ServedCall, close_session, read_submissions
from editz.config import Config
from editz.fsutil import write_json
from editz.project import Manifest, Project


def call_folder(tmp_path):
    project = Project(tmp_path / "trip", Manifest(name="trip", created_at=datetime.now(UTC)))
    project.save()
    ctx = RunContext.reopen(project, Config(), RunOptions(), project.root / "runs" / "review", [], [])
    cf = CallFile(key="review", agent="qa", stage="qa", model="test", effort="low", max_turns=4,
                  max_images=0, prompt_images=0, timeout_s=1, system="Review", content=[{"text": "Review"}],
                  tools=["submit_result"], submit_help="Submit QA",
                  binding=Binding("qa", {"ids": [], "room": 30, "auto": 0}).to_json(), scope=ctx.scope())
    folder = tmp_path / "call"
    write_json(folder / "call.json", cf.model_dump(mode="json"))
    return folder, cf


def test_inflight_submission_cannot_commit_after_session_close(tmp_path):
    folder, _ = call_folder(tmp_path)
    server = ServedCall(folder)
    validating, release, closed = threading.Event(), threading.Event(), threading.Event()
    results, errors = [], []

    def check(value):
        validating.set()
        assert release.wait(3), "test failed to release validator"
        return []

    server.sub.check = check

    def submit():
        try:
            results.append(server.call("submit_result", {"passed": True}))
        except BaseException as e:
            errors.append(e)

    def close():
        try:
            close_session(folder, 1, "token cap")
        except BaseException as e:
            errors.append(e)
        finally:
            closed.set()

    submitter = threading.Thread(target=submit, daemon=True)
    closer = threading.Thread(target=close, daemon=True)
    submitter.start()
    try:
        assert validating.wait(1)
        closer.start()
        assert closed.wait(1), "Closing must not wait for the in-flight tool's lock"
    finally:
        release.set()
        submitter.join(2)
        if closer.ident is not None:
            closer.join(2)
    assert not errors
    assert results and results[0].is_error, "Result became accepted after the cap had already closed the session"
    assert not (folder / "result.json").exists()
    assert not read_submissions(folder), "Post-close submission must not be replayable by the orchestrator"


def test_accepted_submission_before_close_is_preserved(tmp_path):
    folder, _ = call_folder(tmp_path)
    server = ServedCall(folder)
    assert not server.call("submit_result", {"passed": True, "notes": "before close"}).is_error
    close_session(folder, 1, "timeout")
    assert json.loads((folder / "result.json").read_text())["notes"] == "before close"
    assert len(read_submissions(folder)) == 1
    assert server.call("submit_result", {"passed": True, "notes": "after close"}).is_error
    assert len(read_submissions(folder)) == 1


def test_session_close_does_not_close_retry_or_reset_submission_count(tmp_path):
    folder, cf = call_folder(tmp_path)
    first = ServedCall(folder)
    assert first.call("submit_result", {"passed": False, "issues": []}).is_error
    close_session(folder, 1, "timeout")
    # prepare writes session 2 to the same folder, while the old server can still exist.
    write_json(folder / "call.json", cf.model_copy(update={"session": 2}).model_dump(mode="json"))
    retry = ServedCall(folder)
    assert first.call("submit_result", {"passed": True, "notes": "old session"}).is_error
    assert not retry.call("submit_result", {"passed": True, "notes": "retry"}).is_error
    assert json.loads((folder / "result.json").read_text())["notes"] == "retry"
    records = [json.loads(line) for line in (folder / "submissions.jsonl").read_text().splitlines()]
    assert [r["session"] for r in records] == [1, 2]
    assert retry.sub.attempts == 2


def test_keyboard_interrupt_during_after_stop_still_stops_group(tmp_path):
    import editz.proc as procmod

    # The close hook deterministically stands in for Ctrl-C arriving during closure.
    children = []
    original = procmod.subprocess.Popen

    def remember(*args, **kwargs):
        child = original(*args, **kwargs)
        children.append(child)
        return child

    def interrupted_close(why):
        raise KeyboardInterrupt("interrupted during session close")

    from unittest.mock import patch
    with patch.object(procmod.subprocess, "Popen", side_effect=remember):
        try:
            with pytest.raises(KeyboardInterrupt):
                procmod.run_supervised([sys.executable, "-c", "import time; time.sleep(30)"], "",
                                       dict(os.environ), str(tmp_path), .1, grace=.05,
                                       after_stop=interrupted_close)
            assert children and children[0].poll() is not None, "Ctrl-C in close hook skipped process cleanup"
            assert not procmod.group_alive(children[0].pid), "Child process group survived interrupted close hook"
        finally:
            for child in children:
                if procmod.group_alive(child.pid):
                    try:
                        os.killpg(child.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                child.wait(timeout=2)
