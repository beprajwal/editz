"""A submission triggered by the timeout shutdown signal is too late to accept."""
import json
import os
import sys

from test_agents_review_session_closure import call_folder
from editz.agents import external
from editz.agents.served import close_session, mark_grace, read_submissions


def test_timeout_shutdown_handler_submission_stands_but_is_flagged(tmp_path, monkeypatch):
    folder, _ = call_folder(tmp_path)
    observed = tmp_path / "shutdown-submit.json"
    ready = tmp_path / "ready"
    child = f'''
import json, signal, sys, time
from pathlib import Path
from editz.agents.served import ServedCall
server = ServedCall(Path({str(folder)!r}))
def stopping(sig, frame):
    result = server.call("submit_result", {{"passed": True, "notes": "submitted only after timeout SIGINT"}})
    Path({str(observed)!r}).write_text(json.dumps({{"signal": sig, "is_error": result.is_error, "text": result.text}}))
    sys.exit(0)
signal.signal(signal.SIGINT, stopping)
Path({str(ready)!r}).write_text("ready")
time.sleep(30)
'''
    monkeypatch.setattr(external, "KILL_GRACE_S", .3)
    result = external.run_process([sys.executable, "-c", child], "", dict(os.environ), tmp_path, 1.0,
                                  close=lambda reason: close_session(folder, 1, reason),
                                  at_deadline=lambda: mark_grace(folder, 1))
    assert ready.exists(), result.stderr
    assert result.timed_out
    assert observed.exists(), result.stderr
    late = json.loads(observed.read_text())
    print(json.dumps({"timed_out": result.timed_out, "shutdown_submission": late,
                      "records": read_submissions(folder)}))
    # contract (decided, see test_agents_timeout_grace.py): a valid result during the cleanup grace stands, is
    # flagged, and is charged; the timeout itself is still reported. After the close nothing more is accepted.
    assert not late["is_error"]
    records = read_submissions(folder)
    raw = [json.loads(x) for x in (folder / "submissions.jsonl").read_text().splitlines()]
    assert len(records) == 1 and raw[0]["during_grace"] is True and raw[0]["accepted"] is True
    from editz.agents.served import ServedCall
    assert ServedCall(folder).call("submit_result", {"passed": True}).is_error
