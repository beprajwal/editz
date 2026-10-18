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
    assert fake.events[-1] == ("wait", None)  # child reaped after kill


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


def test_run_streaming_hands_over_lines_in_order():
    lines: list[str] = []
    code = proc.run_streaming(
        [sys.executable, "-c", "import sys; print('a'); print('{\"progress\": 5}'); sys.exit(3)"], lines.append
    )
    assert code == 3
    assert lines == ["a", '{"progress": 5}']


def test_run_streaming_ctrl_c_forwards_sigint(monkeypatch):
    import io

    fake = FakeProc([KeyboardInterrupt, 0])
    fake.stdout = io.StringIO("x\n")
    seen = _patch(monkeypatch, fake)
    got: list[str] = []
    assert proc.run_streaming(["x"], got.append) == 130
    assert seen["kwargs"]["start_new_session"] is True
    assert _names(fake) == [signal.SIGINT]
    assert got == ["x"]


def test_run_streaming_missing_binary(monkeypatch):
    def popen(cmd, **kwargs):
        raise FileNotFoundError(cmd[0])

    monkeypatch.setattr(proc.subprocess, "Popen", popen)
    assert proc.run_streaming(["nope"], print) == 127


def test_run_capture_separates_streams():
    code, out, err = proc.run_capture(
        [sys.executable, "-c", "import sys; print('out'); print('err', file=sys.stderr)"], 30
    )
    assert (code, out, err) == (0, "out\n", "err\n")


def test_run_capture_missing_binary_and_timeout():
    assert proc.run_capture(["/nonexistent/bin"], 5)[0] == 127
    code, _, err = proc.run_capture([sys.executable, "-c", "import time; time.sleep(5)"], 1)
    assert code == 124 and "timed out" in err


def _guarded(fn, seconds=20):
    """Run fn in a thread; fail instead of hanging the suite."""
    import threading

    box: dict = {}

    def target():
        try:
            box["value"] = fn()
        except BaseException as e:  # noqa: BLE001
            box["error"] = e

    t = threading.Thread(target=target, daemon=True)
    t.start()
    t.join(seconds)
    assert not t.is_alive(), "hung"
    return box


def test_run_streaming_raising_callback_does_not_hang_and_is_reraised():
    calls = []

    def bad(line):
        calls.append(line)
        raise RuntimeError("boom")

    box = _guarded(lambda: proc.run_streaming(
        [sys.executable, "-c", "import sys\nfor i in range(20000): print('x' * 20)"], bad))
    assert isinstance(box.get("error"), RuntimeError)
    assert len(calls) == 20000  # drained fully despite the failures


def test_run_streaming_invalid_utf8_is_replaced():
    lines: list[str] = []
    code = proc.run_streaming(
        [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'ok \\xff\\xfe\\n'); sys.stdout.flush()"],
        lines.append)
    assert code == 0 and lines == ["ok ��"]


def test_run_capture_invalid_utf8_is_replaced():
    code, out, _ = proc.run_capture(
        [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'a\\xffb')"], 30)
    assert code == 0 and out == "a�b"


def test_run_capture_timeout_stops_child_politely(tmp_path):
    marker = tmp_path / "got-sigint"
    script = (
        "import signal, time, pathlib\n"
        f"def h(*a):\n    pathlib.Path({str(marker)!r}).write_text('x'); raise SystemExit(0)\n"
        "signal.signal(signal.SIGINT, h)\n"
        "print('ready', flush=True)\n"
        "time.sleep(30)\n"
    )
    code, out, err = proc.run_capture([sys.executable, "-c", script], 5)
    assert code == 124 and "timed out" in err
    assert marker.exists()  # SIGINT was forwarded before any escalation


def test_run_capture_ctrl_c_returns_130(monkeypatch):
    class P:
        returncode = None
        events: list = []

        def communicate(self, timeout=None):
            if not self.events:
                self.events.append("c")
                raise KeyboardInterrupt
            return "o", "e"

        def wait(self, timeout=None):
            return 0

        def send_signal(self, sig):
            self.events.append(("sig", sig))

    p = P()
    monkeypatch.setattr(proc.subprocess, "Popen", lambda cmd, **kw: p)
    assert proc.run_capture(["x"], 5) == (130, "o", "e")
    assert ("sig", signal.SIGINT) in p.events


def test_capture_runner_alias_lives_in_proc():
    assert proc.CaptureRunner is not None


def test_run_capture_keeps_draining_while_child_shuts_down():
    script = (
        "import signal, sys, time\n"
        "def h(*a):\n    sys.stdout.write('y' * 500_000); sys.stdout.flush(); raise SystemExit(0)\n"
        "signal.signal(signal.SIGINT, h)\n"
        "print('ready', flush=True)\n"
        "time.sleep(60)\n"
    )
    box = _guarded(lambda: proc.run_capture([sys.executable, "-c", script], 4), seconds=30)
    code, out, err = box["value"]
    assert code == 124
    assert len(out) == len("ready\n") + 500_000  # not truncated at the 64 KB pipe buffer, and no stall into SIGKILL


# ---- container runs are signalled through the runtime, by name (apple/container bug #1941) ----

def test_runtime_signaller_only_for_named_runs():
    assert proc.runtime_signaller(["echo", "x"]) is None
    assert proc.runtime_signaller(["container", "run", "--rm", "img"]) is None  # unnamed
    assert proc.runtime_signaller(["container", "build", "--name", "x"]) is None


def test_runtime_signaller_argv(monkeypatch):
    seen = []
    monkeypatch.setattr(proc.subprocess, "run", lambda argv, **kw: seen.append(argv))
    send = proc.runtime_signaller(["container", "run", "--rm", "--name", "editz-ab", "img"])
    send("INT"), send("TERM"), send("KILL"), send("CLEANUP")
    assert seen == [
        ["container", "kill", "--signal", "INT", "editz-ab"],
        ["container", "kill", "--signal", "TERM", "editz-ab"],
        ["container", "kill", "--signal", "KILL", "editz-ab"],
        ["container", "rm", "-f", "editz-ab"],
    ]
    seen.clear()
    proc.runtime_signaller(["docker", "run", "--name", "n", "i"])("INT")
    assert seen == [["docker", "kill", "--signal", "INT", "n"]]


def test_runtime_signaller_swallows_errors(monkeypatch):
    def boom(argv, **kw):
        raise OSError("gone")

    monkeypatch.setattr(proc.subprocess, "run", boom)
    proc.runtime_signaller(["container", "run", "--name", "n", "i"])("KILL")  # must not raise


def test_stop_uses_runtime_signals_in_order_then_cleans_up(monkeypatch):
    t = subprocess.TimeoutExpired("x", 1)
    fake = FakeProc([KeyboardInterrupt, t, t, t, 0])  # Ctrl-C, INT waits out, TERM waits out, KILL waits out, reaped
    _patch(monkeypatch, fake)
    sent = []
    monkeypatch.setattr(proc.os, "killpg", lambda pid, sig: sent.append(("killpg", sig)))
    fake.pid = 123
    assert proc.run_passthrough(["x"], signaller=sent.append) == 130
    assert sent == ["INT", "TERM", "KILL", ("killpg", signal.SIGKILL), "CLEANUP"]
    assert _names(fake) == []  # the client itself was never signalled directly


def test_stop_stops_at_int_when_the_container_exits(monkeypatch):
    fake = FakeProc([KeyboardInterrupt, 0])
    _patch(monkeypatch, fake)
    sent = []
    assert proc.run_passthrough(["x"], signaller=sent.append) == 130
    assert sent == ["INT"]


def test_capture_timeout_signals_through_runtime(monkeypatch):
    sent = []
    code, _, err = proc.run_capture(
        [sys.executable, "-c", "import time; time.sleep(30)"], 1, signaller=lambda s: sent.append(s))
    # the fake signaller does nothing, so the escalation runs to the end and kills the client's session
    assert code == 124 and sent == ["INT", "TERM", "KILL", "CLEANUP"]


def test_second_interrupt_during_runtime_signal_still_reaps_child(monkeypatch):
    class Child:
        waits = 0
        reaped = False

        def wait(self, timeout=None):
            self.waits += 1
            if self.waits == 1:
                raise KeyboardInterrupt
            if self.waits == 2:
                raise subprocess.TimeoutExpired("container", 1)
            self.reaped = True
            return 143

    child = Child()
    calls = []
    monkeypatch.setattr(proc.subprocess, "Popen", lambda *a, **k: child)

    def runtime_command(argv, **kwargs):
        calls.append(argv)
        if len(calls) == 1:
            raise KeyboardInterrupt("second Ctrl-C while the runtime command is running")
        assert kwargs["timeout"] <= 10  # every runtime call is bounded
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(proc.subprocess, "run", runtime_command)
    code = proc.run_passthrough(["container", "run", "--name", "test", "image"])
    assert code == 130 and child.reaped
    assert [c[3] for c in calls[:2]] == ["INT", "TERM"]
