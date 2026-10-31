"""One call's tools served out of process (by `editz mcp-serve`), with the same rules as in-process:

- the tools and checks come from the call file's Binding (editz/agents/binding.py), so they are the ones the
  orchestrator would build;
- submit_result is the same Submission (strict model, then the stage's checks, at most 2 submissions per call
  across all its sessions); every submission is appended to submissions.jsonl, and the accepted result is
  written to result.json (atomically);
- the call's image budget (max_images less the prompt's images) is spent by tools that return images;
- a session may make at most max_turns tool calls: the last one is kept for submit_result;
- calls run one at a time, under a file lock on the call folder (two server processes for one call stay
  consistent: each replays submissions the other recorded before it handles a new one).

The runner reads state.json (tool calls and images per session) and replays submissions.jsonl into its own
Submission after the session, so the orchestrator's accepted value is checked in its own process too.
"""
import fcntl
import json
import os
import time
import traceback
from contextlib import contextmanager
from pathlib import Path

from editz.agents.binding import Binding, bind
from editz.agents.callfile import CallFile, read_call
from editz.agents.context import RunContext, RunOptions
from editz.agents.runner import SUBMIT, ImageBudget, Submission, ToolResult, ToolSpec
from editz.config import Config
from editz.fsutil import write_json
from editz.project import load_project

SUBMISSIONS = "submissions.jsonl"
RESULT = "result.json"
STATE = "state.json"


def read_submissions(workdir: Path) -> list[dict]:
    p = workdir / SUBMISSIONS
    if not p.is_file():
        return []
    return [json.loads(line)["args"] for line in p.read_text().splitlines() if line.strip()]


def read_state(workdir: Path) -> dict:
    p = workdir / STATE
    return json.loads(p.read_text()) if p.is_file() else {"sessions": {}}


@contextmanager
def call_lock(workdir: Path):
    """The per-call lock: every server process for the call and the runner that supervises it take it."""
    workdir.mkdir(parents=True, exist_ok=True)
    with (workdir / ".lock").open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


CLOSE_WAIT_S = 0.5  # the most close_session waits for the call lock


def grace_marker(workdir: Path, session: int) -> Path:
    return workdir / f"grace-{session}"


def mark_grace(workdir: Path, session: int) -> None:
    """The session's deadline passed and it is being stopped (timeout): written atomically, no lock, never
    blocks. Submissions committed from now until the close are accepted but flagged during_grace."""
    marker = grace_marker(workdir, session)
    if not marker.exists():
        tmp = marker.with_name(f".{marker.name}.{os.getpid()}")
        tmp.write_text("timeout")
        os.replace(tmp, marker)


def closed_marker(workdir: Path, session: int) -> Path:
    return workdir / f"closed-{session}"


def closed(workdir: Path, session: int) -> str | None:
    p = closed_marker(workdir, session)
    try:
        return p.read_text() or "stopped"
    except OSError:
        return None


def close_session(workdir: Path, session: int, reason: str, wait_s: float = CLOSE_WAIT_S) -> None:
    """The runner stops a session (token cap, timeout, refusal, Ctrl-C). Never blocks for long: the closed-<n>
    marker is written first, atomically and without the lock; then the call lock is tried for at most wait_s to
    record it in state.json too. A server checks the marker before a call and again before it records a
    submission, so a submission either was recorded before the marker (it stands) or is refused, whatever the
    timing; and a tool handler that hangs while holding the lock can't keep the supervisor from killing it."""
    workdir.mkdir(parents=True, exist_ok=True)
    marker = closed_marker(workdir, session)
    if not marker.exists():
        tmp = marker.with_name(f".{marker.name}.{os.getpid()}")
        tmp.write_text(reason)
        os.replace(tmp, marker)
    with (workdir / ".lock").open("a") as f:
        deadline = time.monotonic() + wait_s
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    return  # the marker is enough; state.json is finalized by the next server or resume
                time.sleep(0.01)
        try:
            state = read_state(workdir)
            s = state.setdefault("sessions", {}).setdefault(str(session), {"tool_calls": [], "images": 0})
            s.setdefault("closed", reason)
            write_json(workdir / STATE, state)
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def reopen(cf: CallFile) -> RunContext:
    sc = cf.scope
    root = Path(sc["project"])
    project = load_project(root.parent, str(root))
    cfg = Config.model_validate(sc["config"])
    return RunContext.reopen(project, cfg, RunOptions.from_json(sc["options"]), Path(sc["run_dir"]), sc["sources"],
                             sc["platforms"], sc.get("aspects"), sc.get("outputs"), sc.get("role_agents"))


class ServedCall:
    def __init__(self, workdir: Path, cf: CallFile | None = None):
        self.dir = workdir
        self.cf = cf or read_call(workdir)
        self.ctx = reopen(self.cf)
        self.budget = ImageBudget(self.cf.max_images - self.cf.prompt_images)
        tctx = self.ctx.tool_context(workdir / "tools" / f"session-{self.cf.session}", self.budget)
        self.bound = bind(self.ctx, tctx, Binding.from_json(self.cf.binding))
        from editz.agents.library_tools import bind_provenance
        bind_provenance(self.ctx, self.bound, self.cf)
        self.sub = Submission(self.bound.output, self.bound.check, self.bound.submissions)
        self.replayed = 0
        specs = [*self.bound.tools, self.sub.tool(self.cf.submit_help)]
        self.tools: dict[str, ToolSpec] = {t.name: t for t in specs if t.name in self.cf.tools}

    def _session(self) -> dict:
        """This session's persisted state: the tool calls and images every server process has recorded."""
        s = read_state(self.dir).get("sessions", {}).get(str(self.cf.session), {})
        return {"tool_calls": list(s.get("tool_calls", [])), "images": int(s.get("images", 0)),
                "closed": s.get("closed") or closed(self.dir, self.cf.session)}

    def specs(self) -> list[ToolSpec]:
        return list(self.tools.values())

    def _locked(self):
        return call_lock(self.dir)

    def _catch_up(self) -> None:
        """Replay submissions recorded since we last looked (earlier sessions, or another server process)."""
        subs = read_submissions(self.dir)
        for raw in subs[self.replayed:]:
            self.sub.handle(raw)
        self.replayed = len(subs)

    def call(self, name: str, args: dict) -> ToolResult:
        """Everything that decides (budgets, turns, submissions) is re-read from disk under the call's lock, and
        written back there: another server process for the same call can't make us exceed a limit or lose
        history."""
        with self._locked():
            self._catch_up()
            state = self._session()
            if state["closed"]:
                return ToolResult(f"this session was stopped ({state['closed']}): nothing more is accepted",
                                  is_error=True)
            self.budget.left = self.cf.max_images - self.cf.prompt_images - state["images"]
            if name not in self.tools:
                return ToolResult(f"{name} is not a tool of this call ({', '.join(self.tools)})", is_error=True)
            if name != SUBMIT and len(state["tool_calls"]) >= self.cf.max_turns - 1:
                return ToolResult("the turn limit of this call is reached: call submit_result now with your "
                                  "whole result", is_error=True)
            before, attempts = self.budget.left, self.sub.attempts
            try:
                result = self.tools[name].handler(args)
            except Exception as e:  # a bug, not the agent's fault: keep the details out of the session
                (self.dir / "server-errors.log").open("a").write(traceback.format_exc())
                result = ToolResult(f"{name} failed with an internal error ({type(e).__name__})", is_error=True)
            # The commit point (linearization) of a submission is this final check for the closed marker,
            # made under the call lock after validation: no marker -> the submission is accepted and its line is
            # then appended (fsync'd) to submissions.jsonl, which the orchestrator replays; marker -> nothing is
            # recorded. A close writes its marker without the lock, so a submission may pass this check, then
            # the marker appears, then its line is appended: it was accepted before the close.
            # Two policies, side by side: the token cap is HARD (the stream handler closes the session before
            # the supervisor stops it, so nothing after the cap is accepted); a timeout is SOFT (the grace marker
            # is written at the deadline, the group is signalled and the close follows only once it is gone, so
            # a valid submission arriving in that cleanup grace is accepted, charged normally, and flagged
            # during_grace). result.json is written after the append and is a convenience copy.
            if self.sub.attempts > attempts and closed(self.dir, self.cf.session):
                # the session was stopped while this call ran: nothing it decided is recorded
                return ToolResult("this session was stopped while the call ran: nothing was accepted", is_error=True)
            if self.sub.attempts > attempts:  # a counted submission (not one after acceptance or the last)
                with (self.dir / SUBMISSIONS).open("a") as f:
                    f.write(json.dumps({"session": self.cf.session, "args": args,
                                        "accepted": self.sub.accepted is not None,
                                        "during_grace": grace_marker(self.dir, self.cf.session).exists()}) + "\n")
                    f.flush()
                    os.fsync(f.fileno())
                self.replayed += 1
                if self.sub.accepted is not None:
                    write_json(self.dir / RESULT, self.sub.accepted.model_dump(mode="json"))
            self._record(name, images=before - self.budget.left)
            return result

    def _record(self, name: str, images: int) -> None:
        """Append this call to the persisted state (read-modify-write, inside the lock)."""
        state = read_state(self.dir)
        s = state.setdefault("sessions", {}).setdefault(str(self.cf.session), {"tool_calls": [], "images": 0})
        s["tool_calls"] = [*s.get("tool_calls", []), name]
        s["images"] = int(s.get("images", 0)) + images
        write_json(self.dir / STATE, state)
