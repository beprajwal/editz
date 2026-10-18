import signal
import subprocess
import sys


def _wait(proc: subprocess.Popen, timeout: float) -> bool:
    """True if the child exited within timeout. A Ctrl-C counts as 'stop waiting'."""
    try:
        proc.wait(timeout=timeout)
        return True
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        return False


def run_passthrough(cmd: list[str]) -> int:
    """Run cmd with inherited stdio.

    The child runs in its own session so the tty's SIGINT reaches only us; on Ctrl-C we
    forward SIGINT, then escalate SIGTERM, then SIGKILL (a further Ctrl-C skips to the next
    step). Returns 130 after an interrupt, 127 if the binary is missing.
    """
    # Own session: only our forwarded SIGINT reaches the child. Consequence: terminal
    # SIGHUP / Ctrl-Z don't reach it, and interactive `-it` use would need a non-session mode.
    try:
        proc = subprocess.Popen(cmd, start_new_session=True)
    except FileNotFoundError:
        print(f"`{cmd[0]}` not found on PATH — run `editz doctor`", file=sys.stderr)
        return 127
    try:
        return proc.wait()
    except KeyboardInterrupt:
        pass
    proc.send_signal(signal.SIGINT)
    if not _wait(proc, 10):
        proc.terminate()
        if not _wait(proc, 5):
            proc.kill()
            while True:  # reap, even through further Ctrl-Cs
                try:
                    proc.wait()
                    break
                except KeyboardInterrupt:
                    continue
    return 130
