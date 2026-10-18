import os
import signal
import subprocess
import sys
import threading
from collections.abc import Callable
from typing import IO


def _wait(proc: subprocess.Popen, timeout: float) -> bool:
    """True if the child exited within timeout. A Ctrl-C counts as 'stop waiting'."""
    try:
        proc.wait(timeout=timeout)
        return True
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        return False


def _stop(proc: subprocess.Popen) -> int:
    """After a Ctrl-C: forward SIGINT, then escalate SIGTERM, then SIGKILL. Returns 130."""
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


def _spawn(cmd: list[str], **kwargs) -> subprocess.Popen | None:
    try:
        return subprocess.Popen(cmd, start_new_session=True, **kwargs)
    except FileNotFoundError:
        print(f"`{cmd[0]}` not found on PATH — run `editz doctor`", file=sys.stderr)
        return None


def run_passthrough(cmd: list[str]) -> int:
    """Run cmd with inherited stdio.

    The child runs in its own session so the tty's SIGINT reaches only us; on Ctrl-C we
    forward SIGINT, then escalate SIGTERM, then SIGKILL (a further Ctrl-C skips to the next
    step). Returns 130 after an interrupt, 127 if the binary is missing.
    """
    # Own session: only our forwarded SIGINT reaches the child. Consequence: terminal
    # SIGHUP / Ctrl-Z don't reach it, and interactive `-it` use would need a non-session mode.
    proc = _spawn(cmd)
    if proc is None:
        return 127
    try:
        return proc.wait()
    except KeyboardInterrupt:
        return _stop(proc)


CaptureRunner = Callable[[list[str], int], tuple[int, str, str]]

_TEXT = {"text": True, "encoding": "utf-8", "errors": "replace"}


def _pump(stream: IO[str], on_line: Callable[[str], None], errors: list[BaseException]) -> None:
    """Hand lines to on_line. A raising callback must not stop the drain (the child would block on a full pipe)."""
    for line in stream:
        try:
            on_line(line.rstrip("\n"))
        except BaseException as e:  # noqa: BLE001 - stored and re-raised by the caller
            if not errors:
                errors.append(e)


def run_streaming(cmd: list[str], on_line: Callable[[str], None]) -> int:
    """Like run_passthrough, but stdout is read line by line and handed to on_line (stderr is inherited)."""
    proc = _spawn(cmd, stdout=subprocess.PIPE, bufsize=1, **_TEXT)
    if proc is None:
        return 127
    errors: list[BaseException] = []
    reader = threading.Thread(target=_pump, args=(proc.stdout, on_line, errors), daemon=True)
    reader.start()
    try:
        code = proc.wait()
    except KeyboardInterrupt:
        code = _stop(proc)
    reader.join(timeout=5)
    if errors:
        raise errors[0]  # after the child is reaped and the pipe drained
    return code


def _stop_capture(proc: subprocess.Popen) -> tuple[str, str]:
    """Like _stop, but keeps draining the pipes with communicate() at every step: a child that writes while
    shutting down must not block on a full pipe, and nothing it wrote is lost (communicate() resumes where a
    timed-out call stopped)."""
    proc.send_signal(signal.SIGINT)
    for step, wait in (("", 10), ("terminate", 5)):
        if step:
            getattr(proc, step)()
        try:
            return proc.communicate(timeout=wait)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            continue  # escalate (a further Ctrl-C skips to the next step)
    try:  # SIGKILL the whole session: grandchildren holding the pipes open would otherwise stall communicate()
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        proc.kill()
    for _ in range(3):
        try:
            return proc.communicate(timeout=5)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            continue
    return "", ""  # give up gracefully: the child is dead, its output is not worth hanging for


def run_capture(cmd: list[str], timeout: int) -> tuple[int, str, str]:
    """Run to completion, capturing stdout and stderr separately.

    Never raises for a missing binary or timeout (124). The child gets its own session; a timeout or
    Ctrl-C stops it with SIGINT -> SIGTERM -> SIGKILL escalation (Ctrl-C returns 130), draining output throughout.
    """
    proc = _spawn(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **_TEXT)
    if proc is None:
        return 127, "", f"`{cmd[0]}` not found on PATH — run `editz doctor`"
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        out, err = _stop_capture(proc)
        return 124, out, f"timed out after {timeout}s: {' '.join(cmd)}\n{err}"
    except KeyboardInterrupt:
        out, err = _stop_capture(proc)
        return 130, out, err
    return proc.returncode, out, err
