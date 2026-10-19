"""A real SIGINT at stop_group's first liveness probe must not skip the group cleanup (P4-R4, ported from the
independent review; bounded, self-cleaning)."""
import inspect
import os
import signal
import sys

import pytest


def test_interrupt_at_group_cleanup_entry_still_kills_child(tmp_path, monkeypatch):
    import editz.proc as procmod

    original_popen, original_poll = procmod.subprocess.Popen, procmod.subprocess.Popen.poll
    children, injected = [], []

    def remember(*args, **kwargs):
        child = original_popen(*args, **kwargs)
        children.append(child)
        return child

    def interrupted_poll(child):
        caller = inspect.currentframe().f_back.f_code.co_name
        if caller == "stop_group" and not injected:
            injected.append(True)
            # Real SIGINT, at a deterministic boundary before the first group signal.
            os.kill(os.getpid(), signal.SIGINT)
        return original_poll(child)

    monkeypatch.setattr(original_popen, "poll", interrupted_poll)
    monkeypatch.setattr(procmod.subprocess, "Popen", remember)
    previous_handler = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        with pytest.raises(KeyboardInterrupt):
            procmod.run_supervised([sys.executable, "-c", "import time; time.sleep(30)"], "",
                                   dict(os.environ), str(tmp_path), .1, grace=.05)
        assert injected
        assert children and original_poll(children[0]) is not None, "SIGINT at cleanup entry left the child alive"
        assert not procmod.group_alive(children[0].pid)
    finally:
        signal.signal(signal.SIGINT, previous_handler)
        for child in children:
            if procmod.group_alive(child.pid):
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            child.wait(timeout=2)
