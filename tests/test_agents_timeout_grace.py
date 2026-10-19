"""A timeout is SOFT, the token cap HARD (test_agents_cap_order.py): a valid submission arriving during a
timeout's cleanup grace (after the deadline, before the close) is accepted, charged and flagged during_grace;
after the close nothing is accepted. A real child process; bounded, self-cleaning."""
import json

from editz.agents.served import ServedCall


def test_timeout_is_soft_during_the_grace_and_hard_after_the_close(tmp_path, monkeypatch):
    """A CLI whose shutdown handler submits after the deadline (SIGINT): accepted and flagged; after the close
    (once the group is gone) a submission is refused."""
    import os
    import sys

    from test_agents_interactive_state import cf, put_call

    from editz.agents import external
    from editz.agents.served import close_session, mark_grace, read_submissions

    folder = put_call(cf(f"grace-{os.getpid()}-{tmp_path.name}"))
    ready = tmp_path / "ready"
    child = f"""
import signal, sys, time
from pathlib import Path
from editz.agents.served import ServedCall
server = ServedCall(Path({str(folder)!r}))
def stopping(sig, frame):
    server.call("submit_result", {{"passed": True, "notes": "submitted while stopping"}})
    sys.exit(0)
signal.signal(signal.SIGINT, stopping)
signal.signal(signal.SIGTERM, signal.SIG_DFL)
Path({str(ready)!r}).write_text("ready")
time.sleep(30)
"""
    monkeypatch.setattr(external, "KILL_GRACE_S", .5)
    result = external.run_process([sys.executable, "-c", child], "", dict(os.environ), tmp_path, 1.0,
                                  close=lambda why: close_session(folder, 1, why),
                                  at_deadline=lambda: mark_grace(folder, 1))
    assert ready.exists() and result.timed_out, result.stderr
    records = [json.loads(x) for x in (folder / "submissions.jsonl").read_text().splitlines()]
    assert records == [{"session": 1, "args": {"passed": True, "notes": "submitted while stopping"},
                        "accepted": True, "during_grace": True}]
    late = ServedCall(folder).call("submit_result", {"passed": True})  # after the close: refused
    assert late.is_error and "stopped" in late.text and len(read_submissions(folder)) == 1
