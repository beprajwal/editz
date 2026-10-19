import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import IO

from editz.runtime import container_name

# Sends "INT" / "TERM" / "KILL" (or "CLEANUP") to the thing a command started. For container runs this goes
# through the runtime by container name: apple/container 1.5.0 does not forward signals sent to the client process
# (upstream bug #1941), so signalling the client alone would leave the container running.
Signaller = Callable[[str], None]


def _wait(proc: subprocess.Popen, timeout: float) -> bool:
    """True if the child exited within timeout. A Ctrl-C counts as 'stop waiting'."""
    try:
        proc.wait(timeout=timeout)
        return True
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        return False


def runtime_signaller(cmd: list[str]) -> Signaller | None:
    """For a named `<runtime> run` command: signal the container through the runtime (`kill --signal`)."""
    name = container_name(cmd)
    if name is None:
        return None
    runtime = cmd[0]

    def send(action: str) -> None:
        argv = [runtime, "rm", "-f", name] if action == "CLEANUP" else [runtime, "kill", "--signal", action, name]
        try:
            subprocess.run(argv, capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            pass  # best effort: the container may already be gone
        except KeyboardInterrupt:
            pass  # another Ctrl-C mid-signal: treat it as "go on to the next escalation step"

    return send


def _stop(proc: subprocess.Popen, signaller: Signaller | None = None) -> int:
    """After a Ctrl-C: INT, then escalate TERM, then KILL. Returns 130.

    With a signaller the signals go to the container via the runtime, and the client process is only killed
    (with its whole session) if it still hasn't exited after the container was killed.
    """
    def send(sig: str, direct: Callable[[], None]) -> None:
        if signaller:
            signaller(sig)
        else:
            direct()

    send("INT", lambda: proc.send_signal(signal.SIGINT))
    if not _wait(proc, 10):
        send("TERM", lambda: proc.terminate())
        if not _wait(proc, 5):
            send("KILL", lambda: proc.kill())
            if signaller:
                if not _wait(proc, 5):
                    _kill_group(proc)
                signaller("CLEANUP")  # --rm may not have run: remove the container if it is still around
            while True:  # reap, even through further Ctrl-Cs
                try:
                    proc.wait()
                    break
                except KeyboardInterrupt:
                    continue
    return 130


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        proc.kill()


def _spawn(cmd: list[str], **kwargs) -> subprocess.Popen | None:
    try:
        return subprocess.Popen(cmd, start_new_session=True, **kwargs)
    except FileNotFoundError:
        print(f"`{cmd[0]}` not found on PATH — run `editz doctor`", file=sys.stderr)
        return None


def run_passthrough(cmd: list[str], signaller: Signaller | None = None) -> int:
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
    signaller = signaller or runtime_signaller(cmd)
    try:
        return proc.wait()
    except KeyboardInterrupt:
        return _stop(proc, signaller)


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


def run_streaming(cmd: list[str], on_line: Callable[[str], None], signaller: Signaller | None = None) -> int:
    """Like run_passthrough, but stdout is read line by line and handed to on_line (stderr is inherited)."""
    proc = _spawn(cmd, stdout=subprocess.PIPE, bufsize=1, **_TEXT)
    if proc is None:
        return 127
    errors: list[BaseException] = []
    reader = threading.Thread(target=_pump, args=(proc.stdout, on_line, errors), daemon=True)
    reader.start()
    signaller = signaller or runtime_signaller(cmd)
    try:
        code = proc.wait()
    except KeyboardInterrupt:
        code = _stop(proc, signaller)
    reader.join(timeout=5)
    if errors:
        raise errors[0]  # after the child is reaped and the pipe drained
    return code


def _stop_capture(proc: subprocess.Popen, signaller: Signaller | None = None) -> tuple[str, str]:
    """Like _stop, but keeps draining the pipes with communicate() at every step: a child that writes while
    shutting down must not block on a full pipe, and nothing it wrote is lost (communicate() resumes where a
    timed-out call stopped). With a signaller, signals go to the container via the runtime."""
    def send(sig: str, direct: Callable[[], None]) -> None:
        if signaller:
            signaller(sig)
        else:
            direct()

    send("INT", lambda: proc.send_signal(signal.SIGINT))
    for sig, direct, wait in (("", None, 10), ("TERM", lambda: proc.terminate(), 5)):
        if sig:
            send(sig, direct)
        try:
            return proc.communicate(timeout=wait)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            continue  # escalate (a further Ctrl-C skips to the next step)
    if signaller:
        signaller("KILL")
        try:
            return proc.communicate(timeout=5)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            pass
    _kill_group(proc)  # SIGKILL the whole session: grandchildren holding the pipes open would stall communicate()
    for _ in range(3):
        try:
            result = proc.communicate(timeout=5)
            break
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            continue
    else:
        result = ("", "")  # give up gracefully: the child is dead, its output is not worth hanging for
    if signaller:
        signaller("CLEANUP")
    return result


def run_capture(cmd: list[str], timeout: int, signaller: Signaller | None = None) -> tuple[int, str, str]:
    """Run to completion, capturing stdout and stderr separately.

    Never raises for a missing binary or timeout (124). The child gets its own session; a timeout or
    Ctrl-C stops it with INT -> TERM -> KILL escalation (Ctrl-C returns 130), draining output throughout.
    """
    proc = _spawn(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **_TEXT)
    if proc is None:
        return 127, "", f"`{cmd[0]}` not found on PATH — run `editz doctor`"
    signaller = signaller or runtime_signaller(cmd)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        out, err = _stop_capture(proc, signaller)
        return 124, out, f"timed out after {timeout}s: {' '.join(cmd)}\n{err}"
    except KeyboardInterrupt:
        out, err = _stop_capture(proc, signaller)
        return 130, out, err
    return proc.returncode, out, err


# ---- supervised runs: a CLI that talks over stdin/stdout, with a deadline (Plan 4's agent runners) ------------


def group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:  # a process in the group we can't signal still exists
        return True


def ensure_dead(proc: subprocess.Popen, wait: float = 1.0) -> None:
    """Idempotent last step: SIGKILL whatever is left of the child's group, then reap the leader (bounded; a
    Ctrl-C here only moves on to the next attempt)."""
    for _ in range(3):
        try:
            if group_alive(proc.pid):
                os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, KeyboardInterrupt):
            pass
        try:
            proc.wait(timeout=wait)
            return
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            continue


def stop_group(proc: subprocess.Popen, grace: float, settle: bool = False) -> None:
    """Stop the child's whole process group (its own session): INT, then TERM, then KILL, each followed by a
    bounded wait for the GROUP to be gone, whatever the leader does (a leader that exits on TERM must not leave
    a TERM-ignoring descendant behind). The leader is reaped as we go, so it doesn't count as alive as a zombie.
    With settle, the group first gets `grace` to finish on its own (after a normal exit). Every operation of a
    step (the liveness probes included) is inside the guard: a Ctrl-C anywhere moves on to the next step,
    ensure_dead() always runs last, so an interrupt can never leave the group alive (P4-R4), and the Ctrl-C is
    re-raised once it is gone."""
    pgid = proc.pid
    steps = ([(None, grace)] if settle else []) + [(signal.SIGINT, grace), (signal.SIGTERM, grace),
                                                   (signal.SIGKILL, grace)]
    interrupted: KeyboardInterrupt | None = None
    try:
        for sig, wait in steps:
            try:
                proc.poll()
                if not group_alive(pgid):
                    break
                if sig is not None:
                    os.killpg(pgid, sig)
                deadline = time.monotonic() + wait
                while time.monotonic() < deadline:
                    proc.poll()
                    if not group_alive(pgid):
                        break
                    time.sleep(0.02)
            except ProcessLookupError:
                break
            except KeyboardInterrupt as e:
                interrupted = e
                continue
    finally:
        ensure_dead(proc, max(grace, 0.2))
    if interrupted is not None:
        raise interrupted  # the user's Ctrl-C still counts, after the group is gone


@dataclass
class Supervised:
    code: int | None
    timed_out: bool = False
    interrupted: bool = False
    stopped: str | None = None  # why on_line asked to stop
    stderr: str = ""


def run_supervised(cmd: list[str], input: str, env: dict[str, str], cwd: str, timeout: float,
                   on_line: Callable[[str], str | None] | None = None, grace: float = 5.0,
                   after_stop: Callable[[str], None] | None = None,
                   at_deadline: Callable[[], None] | None = None) -> Supervised:
    """Run cmd in its own session with one wall-clock deadline over everything: writing `input` to its stdin
    (from a thread, so a child that never reads can't block us), reading stdout line by line (on_line may
    return a reason to stop), and waiting. On the deadline, a stop request, Ctrl-C or any error, the whole
    process group is stopped (stop_group) before returning; a Ctrl-C is re-raised after the cleanup.
    after_stop(reason) runs once the group is gone when we stopped it early ("timeout", "interrupted" or
    on_line's reason), e.g. to finalize the session's state; termination never waits for it. at_deadline() runs
    when the deadline passes, just before the group is signalled; it must not block (it marks the grace)."""
    deadline = time.monotonic() + timeout
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                cwd=cwd, env=env, start_new_session=True, **_TEXT)
    except FileNotFoundError:
        return Supervised(127, stderr=f"`{cmd[0]}` not found")
    out = Supervised(None)
    stop = threading.Event()
    err: list[str] = []

    def write():
        try:
            proc.stdin.write(input)
        except (BrokenPipeError, OSError, ValueError):
            pass
        finally:
            try:
                proc.stdin.close()
            except (BrokenPipeError, OSError, ValueError):
                pass

    def read_out():
        for line in proc.stdout:
            if on_line is not None and out.stopped is None:
                reason = on_line(line.rstrip("\n"))
                if reason:
                    out.stopped = reason
                    stop.set()

    def read_err():
        for line in proc.stderr:
            err.append(line)
            del err[:-200]

    threads = [threading.Thread(target=f, daemon=True) for f in (write, read_out, read_err)]
    interrupted = None
    try:  # from here on, whatever happens (a Ctrl-C included), the group is stopped before we return or raise
        for t in threads:
            t.start()
        while proc.poll() is None:
            if stop.is_set():
                break
            if time.monotonic() >= deadline:
                out.timed_out = True
                if at_deadline is not None:
                    try:
                        at_deadline()
                    except Exception:  # noqa: BLE001 - a marker for the record; the stop goes ahead regardless
                        pass
                break
            stop.wait(0.05)
    except KeyboardInterrupt as e:
        interrupted = e
    finally:
        early = "interrupted" if interrupted else "timeout" if out.timed_out else out.stopped
        try:  # the group is stopped first and unconditionally: nothing below may wait on what it holds
            stop_group(proc, grace, settle=proc.poll() is not None and not stop.is_set())
        except KeyboardInterrupt as e:  # survive a Ctrl-C during cleanup; stop_group already reaped
            interrupted = interrupted or e
        if early and after_stop is not None:
            try:
                after_stop(early)
            except KeyboardInterrupt as e:
                interrupted = interrupted or e
            except Exception:  # noqa: BLE001 - finalizing state is best effort; the next run reconciles it
                pass
        until = time.monotonic() + grace  # one bound for all three pipe threads (daemons: never block exit)
        for t in threads:
            if t.is_alive() or t.ident is not None:
                t.join(timeout=max(0.0, until - time.monotonic()))
    out.code, out.stderr = proc.returncode, "".join(err)[-4000:]
    if interrupted is not None:
        out.interrupted = True
        raise interrupted
    return out
