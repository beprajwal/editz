"""Session closure never blocks terminating the process that holds the call lock (P4-M9, ported from the
independent review): the group is killed first; closing is a marker plus a bounded lock attempt."""
import os
import signal
import subprocess
import sys
import time


def test_timeout_kills_child_holding_call_lock(tmp_path):
    lock = tmp_path / '.lock'
    ready = tmp_path / 'child.pid'
    child = ('import os,time,fcntl,signal\nfrom pathlib import Path\n'
             'signal.signal(signal.SIGINT, signal.SIG_DFL)\n'
             f'f=open({str(lock)!r},"a"); fcntl.flock(f,fcntl.LOCK_EX)\n'
             f'Path({str(ready)!r}).write_text(str(os.getpid()))\n'
             'time.sleep(60)\n')
    worker = ('import os,sys,signal\nfrom pathlib import Path\n'
              'signal.signal(signal.SIGINT, signal.default_int_handler)\n'
              'from editz.agents import external\n'
              'from editz.agents.served import close_session\n'
              'external.KILL_GRACE_S=.1\n'
              f'd=Path({str(tmp_path)!r})\n'
              f'r=external.run_process([sys.executable,"-c",{child!r}],"",dict(os.environ),d,.4,\n'
              ' close=lambda why: close_session(d,1,why))\n'
              'assert r.timed_out\n')
    proc = subprocess.Popen([sys.executable, '-c', worker], start_new_session=True,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 3
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(.01)
        assert ready.exists(), 'child failed to start'
        try:
            out, err = proc.communicate(timeout=2)
        except subprocess.TimeoutExpired:
            raise AssertionError('timeout .4s never reaches process-group termination: before_stop waits on the lock held by the hung child')
        assert proc.returncode == 0, (out, err)
    finally:
        if ready.exists():
            try: os.killpg(int(ready.read_text()), signal.SIGKILL)
            except ProcessLookupError: pass
        if proc.poll() is None:
            try: os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError: pass
        proc.communicate(timeout=3)
