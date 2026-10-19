"""The CLI supervisor (external.run_process -> editz.proc.run_supervised), ported from the independent review of
the Plan 4 prototype (P4-R1 Ctrl-C, P4-R2 TERM-ignoring descendants, P4-R3 a prompt the CLI never reads). Every
spawned process has a bounded watchdog and is cleaned up in finally. POSIX (Linux and macOS).

Signals are explicit: a job started in the background by a shell inherits SIGINT ignored (SIG_IGN), so every
spawned script resets SIGINT/SIGTERM to their defaults itself, and the supervisor's grace per escalation step
(external.KILL_GRACE_S, 5 s in production) is set low here so each watchdog (1.5-3 s) outlasts INT -> TERM ->
KILL (3 x grace)."""
import json
import os
import signal
import subprocess
import sys
import time

from editz.agents import external


def live(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def kill(pid, group=False):
    try:
        (os.killpg if group else os.kill)(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def wait_file(path, seconds=4):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if path.is_file():
            return path.read_text()
        time.sleep(.01)
    raise AssertionError(f'child did not start: {path}')


def test_timeout_kills_descendant_even_when_cli_exits_on_term(tmp_path, monkeypatch):
    monkeypatch.setattr(external, 'KILL_GRACE_S', .15)
    ready, pids = tmp_path / 'ready', tmp_path / 'pids'
    child = f'import signal,time,pathlib; signal.signal(signal.SIGINT, signal.SIG_IGN); signal.signal(signal.SIGTERM, signal.SIG_IGN); pathlib.Path({str(ready)!r}).write_text("ready"); time.sleep(60)'
    parent = ('import subprocess,sys,os,time,pathlib,json,signal\n'
              'signal.signal(signal.SIGINT, signal.SIG_DFL); signal.signal(signal.SIGTERM, signal.SIG_DFL)\n'
              f'p=subprocess.Popen([sys.executable,"-c",{child!r}])\n'
              f'pathlib.Path({str(pids)!r}).write_text(json.dumps([os.getpid(),p.pid]))\n'
              f'while not pathlib.Path({str(ready)!r}).exists(): time.sleep(.01)\n'
              'time.sleep(60)\n')
    ids = []
    try:
        result = external.run_process([sys.executable, '-c', parent], '', dict(os.environ), tmp_path, .5)
        ids = json.loads(pids.read_text())
        assert result.timed_out
        assert not live(ids[1]), f'CLI leader exited but its TERM-ignoring MCP/ffmpeg descendant {ids[1]} is still running'
    finally:
        if pids.exists():
            ids = json.loads(pids.read_text())
        if ids:
            kill(ids[0], group=True)
            kill(ids[1])


def worker(tmp_path, payload):
    pidfile = tmp_path / 'child.pid'
    child = (f'import os,time,pathlib,signal; signal.signal(signal.SIGINT, signal.SIG_DFL); '
             f'signal.signal(signal.SIGTERM, signal.SIG_DFL); pathlib.Path({str(pidfile)!r}).write_text(str(os.getpid())); '
             'time.sleep(60)')
    script = ('import os,sys,signal\nsignal.signal(signal.SIGINT, signal.default_int_handler)\n'
              'signal.signal(signal.SIGTERM, signal.SIG_DFL)\nfrom pathlib import Path\nimport editz.agents.external as ext\n'
              'ext.KILL_GRACE_S = 0.3\nfrom editz.agents.external import run_process\n'
              'try:\n'
              f' run_process([sys.executable,"-c",{child!r}], "x"*{payload}, dict(os.environ), Path({str(tmp_path)!r}), .2)\n'
              'except KeyboardInterrupt:\n sys.exit(130)\n')
    proc = subprocess.Popen([sys.executable, '-c', script], stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True, env=dict(os.environ))
    return proc, pidfile


def cleanup(proc, pidfile):
    if pidfile.exists():
        kill(int(pidfile.read_text()), group=True)
    if proc.poll() is None:
        kill(proc.pid, group=True)
    proc.wait(timeout=3)


def test_ctrl_c_cleans_up_cli_process_group(tmp_path):
    proc, pidfile = worker(tmp_path, 0)
    try:
        child = int(wait_file(pidfile))
        proc.send_signal(signal.SIGINT)
        proc.wait(timeout=3)
        assert proc.returncode == 130
        assert not live(child), f'Ctrl-C returned but CLI {child} remains alive'
    finally:
        cleanup(proc, pidfile)


def test_wallclock_timeout_includes_blocked_prompt_write(tmp_path):
    proc, pidfile = worker(tmp_path, 2_000_000)
    try:
        wait_file(pidfile)
        try:
            proc.wait(timeout=1.5)
        except subprocess.TimeoutExpired:
            raise AssertionError('timeout_s=.2 did not fire: synchronous stdin.write blocks before wait(timeout), for a CLI that does not read stdin')
        assert proc.returncode == 0
    finally:
        cleanup(proc, pidfile)
