import signal
import subprocess
import sys

import editz.proc as proc


def test_returns_child_exit_code():
    assert proc.run_passthrough([sys.executable, "-c", "raise SystemExit(4)"]) == 4


class FakeProc:
    """wait() pops scripted outcomes: an exception class/instance to raise, or an int to return."""

    def __init__(self, script):
        self.script = list(script)
        self.events: list = []

    def wait(self, timeout=None):
        self.events.append(("wait", timeout))
        out = self.script.pop(0) if self.script else 0
        if isinstance(out, BaseException) or (isinstance(out, type) and issubclass(out, BaseException)):
            raise out
        return out

    def send_signal(self, sig):
        self.events.append(("signal", sig))

    def terminate(self):
        self.events.append(("terminate",))

    def kill(self):
        self.events.append(("kill",))


def _patch(monkeypatch, fake):
    seen = {}

    def popen(cmd, **kwargs):
        seen["cmd"], seen["kwargs"] = cmd, kwargs
        return fake

    monkeypatch.setattr(proc.subprocess, "Popen", popen)
    return seen


def _names(fake):
    return [e[0] if e[0] != "signal" else e[1] for e in fake.events if e[0] != "wait"]


def test_new_session_and_sigint_forwarded(monkeypatch):
    fake = FakeProc([KeyboardInterrupt, 0])
    seen = _patch(monkeypatch, fake)
    assert proc.run_passthrough(["x"]) == 130
    assert seen["kwargs"].get("start_new_session") is True
    assert _names(fake) == [signal.SIGINT]


def test_timeout_escalates_to_terminate_then_kill(monkeypatch):
    t = subprocess.TimeoutExpired("x", 1)
    fake = FakeProc([KeyboardInterrupt, t, t, 0])
    _patch(monkeypatch, fake)
    assert proc.run_passthrough(["x"]) == 130
    assert _names(fake) == [signal.SIGINT, "terminate", "kill"]
    assert fake.events[-1] == ("kill",) or fake.events[-1][0] == "wait"


def test_second_ctrl_c_jumps_to_next_step(monkeypatch):
    # first wait: Ctrl-C; wait after SIGINT: second Ctrl-C -> terminate; wait after terminate: third Ctrl-C -> kill
    fake = FakeProc([KeyboardInterrupt, KeyboardInterrupt, KeyboardInterrupt, 0])
    _patch(monkeypatch, fake)
    assert proc.run_passthrough(["x"]) == 130
    assert _names(fake) == [signal.SIGINT, "terminate", "kill"]
    assert fake.events[-1] == ("wait", None)  # child reaped


def test_missing_binary_returns_127(monkeypatch, capsys):
    def popen(cmd, **kwargs):
        raise FileNotFoundError(cmd[0])

    monkeypatch.setattr(proc.subprocess, "Popen", popen)
    assert proc.run_passthrough(["container", "run"]) == 127
    err = capsys.readouterr().err
    assert "`container` not found on PATH" in err and "editz doctor" in err
