"""What the runners that serve tools out of process share (claude-code, codex, interactive):

- the call folder: call.json (callfile.py) and the MCP server command that serves it (`editz mcp-serve`);
- after a session, its submissions are replayed into the call's own submit_result handler, in order, so the
  orchestrator's Submission ends exactly where the server's did (same attempts, errors and accepted value,
  checked again in this process) and run_agent's retry rules apply unchanged; the session's tool calls and
  the images it used come from the server's state.json;
- running the CLI: editz.proc.run_supervised (one wall-clock deadline, prompt written from a thread, the whole
  process group stopped INT -> TERM -> KILL on timeout, stop or Ctrl-C).
"""
import json
import os
import shutil
from collections.abc import Callable
from pathlib import Path

from editz.agents.callfile import write_call
from editz.agents.runner import SUBMIT, AgentCall, CallUsage
from editz.agents.served import STATE, SUBMISSIONS
from editz.proc import Supervised, run_supervised
from editz.selfexe import editz_argv

KILL_GRACE_S = 5.0
# Where the CLIs' own installers put them, for when PATH (e.g. a GUI or cron environment) lacks them. Linux and
# macOS alike; nonexistent folders are skipped. PATH always wins.
CLI_DIRS = ("~/.local/bin", "~/.claude/local", "~/.npm-global/bin", "~/.bun/bin", "~/.cargo/bin",
            "/usr/local/bin", "/opt/homebrew/bin", "/home/linuxbrew/.linuxbrew/bin", "/usr/bin", "/snap/bin")


def find_cli(name: str, which: Callable[[str], str | None] = shutil.which) -> str | None:
    """`claude` / `codex`: on PATH, else in a usual install folder (executable files only)."""
    hit = which(name)
    if hit:
        return hit
    for d in CLI_DIRS:
        p = Path(os.path.expanduser(d)) / name
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return None


def mcp_server_argv(*args: str) -> list[str]:
    """`editz mcp-serve <args>` through the public CLI, started the way this editz runs (selfexe.editz_argv: the
    standalone binary, or this interpreter with `-m editz`)."""
    return [*editz_argv(), "mcp-serve", *args]


def prepare(call: AgentCall, workdir: Path) -> Path:
    """Write the session's call.json; returns the folder the MCP server is started with."""
    workdir.mkdir(parents=True, exist_ok=True)
    write_call(call, workdir)
    return workdir


def server_command(workdir: Path) -> tuple[str, list[str]]:
    """The MCP server for a call folder, started the way this editz runs (binary or interpreter), so the CLI needs
    no editz on its PATH."""
    cmd = mcp_server_argv("--call", str(workdir))
    return cmd[0], cmd[1:]


def server_env() -> dict[str, str]:
    """The server needs ffmpeg (previews), so PATH; everything else is in call.json."""
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}


def tokens(u: CallUsage) -> int:
    """What the budgets count: input + output + cache writes (as usage.Ledger does)."""
    return u.input_tokens + u.output_tokens + u.cache_write_tokens


def submission_records(workdir: Path) -> list[dict]:
    p = workdir / SUBMISSIONS
    return [json.loads(x) for x in p.read_text().splitlines() if x.strip()] if p.is_file() else []


def replay(call: AgentCall, records: list[dict]) -> None:
    submit = next(t for t in call.tools if t.name == SUBMIT)
    for rec in records:
        submit.handler(rec["args"])


def grace_note(call: AgentCall, workdir: Path) -> str | None:
    """A submission this session committed during a timeout's cleanup grace (accepted, but flagged)."""
    if any(r.get("during_grace") and r.get("accepted") for r in submission_records(workdir)
           if r.get("session") == call.session):
        return "accepted_during_grace: the result was submitted after the timeout, while the session was stopping"
    return None


def finish_session(call: AgentCall, workdir: Path) -> list[str]:
    """Replay this session's submissions and charge its images; returns the tool calls it made."""
    replay(call, [r for r in submission_records(workdir) if r.get("session") == call.session])
    p = workdir / STATE
    state = (json.loads(p.read_text()) if p.is_file() else {}).get("sessions", {}).get(str(call.session), {})
    if call.budget is not None:
        call.budget.left = max(0, call.budget.left - int(state.get("images", 0)))
    return list(state.get("tool_calls", []))


def run_process(argv: list[str], stdin: str, env: dict[str, str], cwd: Path, timeout_s: float,
                on_line: Callable[[str], str | None] | None = None,
                close: Callable[[str], None] | None = None,
                at_deadline: Callable[[], None] | None = None) -> Supervised:
    """editz.proc.run_supervised: one deadline over writing the prompt, reading events and waiting; the CLI's whole
    process group (its MCP server included) is stopped INT -> TERM -> KILL on a timeout, a stop request or
    Ctrl-C (re-raised after the cleanup), with KILL_GRACE_S per step."""
    return run_supervised(argv, stdin, env, str(cwd), timeout_s, on_line, grace=KILL_GRACE_S, after_stop=close,
                          at_deadline=at_deadline)
