import signal
import sys

import editz.proc as proc


def test_returns_child_exit_code():
    assert proc.run_passthrough([sys.executable, "-c", "raise SystemExit(4)"]) == 4


def test_keyboard_interrupt_forwards_sigint(monkeypatch):
    class FakeProc:
        def __init__(self, cmd):
            self.waits = 0
            self.signals = []

        def wait(self, timeout=None):
            self.waits += 1
            if self.waits == 1:
                raise KeyboardInterrupt
            return 0

        def send_signal(self, sig):
            self.signals.append(sig)

        def poll(self):
            return 0

    fake = FakeProc([])
    monkeypatch.setattr(proc.subprocess, "Popen", lambda cmd: fake)
    assert proc.run_passthrough(["x"]) == 130
    assert fake.signals == [signal.SIGINT]
