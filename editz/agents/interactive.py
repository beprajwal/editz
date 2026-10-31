"""Interactive mode (`editz run --runner interactive`): editz calls no model. Each agent call and each checkpoint
is handed to the Claude Code (or Codex) session the user is working in, and `editz run` exits:

- exit 10 (EXIT_AGENT): an agent task waits in <project>/interactive/pending.json; its call folder is
  interactive/calls/<key>/ (call.json etc.). The repo's .mcp.json starts `editz mcp-serve --interactive
  --agent <name>` for each agent; the matching subagent (.claude/agents/editz-<name>.md) calls get_task, its
  tools and submit_result there. Re-running the same `editz run` replays those submissions into the call
  (the same checks again, in this process) and carries on.
- exit 11 (EXIT_CHECKPOINT): a checkpoint waits in interactive/checkpoint.json (a summary, the review page and
  its stills); `editz checkpoint <project> --approve | --edit | --feedback "..." | --look <name>` records the
  answer in interactive/decision.json, and the re-run uses it once.

The call key (AgentRequest.key) is what the agent is asked, so a re-run finds the same call folder even
though each run gets a new runs/<ts>/ folder. Submissions are counted across re-runs (at most 2 per call),
like sessions of any other runner.
"""
import json
import secrets
from datetime import UTC, datetime
from pathlib import Path

from editz.agents.checkpoints import Decision, split_stage
from editz.agents.external import prepare, replay, submission_records
from editz.agents.pending import find_pending, inbox, pending_for_token, read_pending, task_token  # noqa: F401
from editz.agents.runner import AgentCall, CallUsage, RunOutcome
from editz.agents.schemas import REDO_ORDER
from editz.agents.served import read_state
from editz.fsutil import write_json

EXIT_AGENT = 10
EXIT_CHECKPOINT = 11
NOTE = "interactive: the session's own usage is not reported to editz"


class AwaitingAgent(Exception):
    def __init__(self, pending: dict):
        super().__init__(f"waiting for the {pending['agent']} ({pending['stage']}"
                         + (f", reel {pending['reel']}" if pending.get("reel") else "") + ")")
        self.pending = pending


class AwaitingCheckpoint(Exception):
    def __init__(self, pending: dict):
        super().__init__(f"waiting at checkpoint {pending['checkpoint']}")
        self.pending = pending


def _clear(path: Path, key: str | None = None) -> None:
    if path.is_file():
        if key is None or json.loads(path.read_text()).get("key") == key:
            path.unlink()


class InteractiveRunner:
    name = "interactive"

    def __init__(self, project_root: Path, resume: list[str] | None = None, role_runner=None,
                 role_mode: str = "auto"):
        """`role_runner`: makes the claude-code runner a dynamic role falls back to ([roles] interactive)."""
        self.role_runner, self.role_mode = role_runner, role_mode
        self._headless = None
        self.root = inbox(project_root)
        self.project = project_root
        self.resume = resume or []
        self.seen: dict[str, int] = {}
        self.charged: dict[str, set[str]] = {}  # call key -> sessions whose images and tool calls are accounted

    def headless(self, agent: str) -> bool:
        """A dynamic role (x-<slug>) runs headless through the claude-code runner (`claude -p` with its generated
        definition, MCP server and budget) when the session can't be expected to have loaded its new files:
        [roles] interactive = headless, or auto with `claude` on PATH. The session just waits for that stage."""
        if not agent.startswith("x-") or self.role_runner is None or self.role_mode == "session":
            return False
        if self.role_mode == "headless":
            return True
        from editz.agents.external import find_cli
        return find_cli("claude") is not None

    def run(self, call: AgentCall, workdir: Path) -> RunOutcome:
        if self.headless(call.agent):
            if self._headless is None:
                self._headless = self.role_runner()
            return self._headless.run(call, workdir)
        folder = self.root / "calls" / call.key
        records = submission_records(folder)
        new = records[self.seen.get(call.key, 0):]
        self.seen[call.key] = len(records)
        if new:  # the session submitted since we last looked: hand it to run_agent like any session's outcome
            replay(call, new)
            _clear(self.root / "pending.json", call.key)
            # account each session's images and tool calls once: an outcome reports only what is new since the
            # last outcome of this call (a retry must not charge the first session again)
            done = self.charged.setdefault(call.key, set())
            sessions = {k: v for k, v in read_state(folder).get("sessions", {}).items() if k not in done}
            done.update(sessions)
            tools = [t for s in sessions.values() for t in s.get("tool_calls", [])]
            if call.budget is not None:  # images the session's tools returned count, like finish_session does
                call.budget.left = max(0, call.budget.left - sum(int(s.get("images", 0)) for s in sessions.values()))
            return RunOutcome("success", CallUsage(cost_source="subscription"), tools, note=NOTE, runner=self.name)
        prepare(call, folder)
        pending = {"kind": "agent", "agent": call.agent, "stage": call.stage, "reel": call.reel, "key": call.key,
                   "session": call.session, "nonce": secrets.token_hex(8), "dir": str(folder),
                   "project": self.project.name,
                   "subagent": f"editz-{call.agent}", "mcp_server": f"editz_{call.agent}",
                   "tools": call.tool_names(), "resume": self.resume,
                   "created_at": datetime.now(UTC).isoformat()}
        write_json(self.root / "pending.json", pending)
        raise AwaitingAgent(pending)


class InteractiveDecider:
    """Checkpoint answers from `editz checkpoint` (interactive/decision.json), used once each. Also a Console:
    what the pipeline says is printed and kept, so the next checkpoint summary shows it (e.g. plan problems)."""

    def __init__(self, project, cfg, resume: list[str] | None = None):
        self.project, self.cfg, self.resume = project, cfg, resume or []
        self.root = inbox(project.root)
        self.notes: list[str] = []
        self.asset_context = None

    # Console
    def say(self, text: str) -> None:
        print(text)
        self.notes.append(text)

    def ask(self, prompt: str) -> str:  # never asked: the decider answers checkpoints itself
        raise AssertionError("the interactive decider does not prompt")

    def _decision(self, cid: str) -> Decision | None:
        """The recorded answer for this checkpoint. It stays on disk until the pipeline commit()s it, i.e. until
        its effect (or its feedback, in revisions.json) is saved, so a stop in between loses nothing."""
        p = self.root / "decision.json"
        if not p.is_file():
            return None
        d = json.loads(p.read_text())
        if d.get("id") != cid:
            return None
        self.notes = []
        return Decision(d["action"], d.get("text", ""), d.get("stage"), d.get("look"))

    def commit(self) -> None:
        _clear(self.root / "decision.json")
        _clear(self.root / "checkpoint.json")

    def _wait(self, pending: dict) -> None:
        if self.asset_context is not None:
            from editz.agents.asset_checkpoints import assets_summary
            pending["new_assets"] = assets_summary(self.asset_context, pending["reels"])
            pending["answers"].append("--reject-asset <ref>")
        pending.update(notes=[n.strip() for n in self.notes if n.strip().startswith("!")], resume=self.resume,
                       project=self.project.name, created_at=datetime.now(UTC).isoformat())
        write_json(self.root / "checkpoint.json", pending)
        raise AwaitingCheckpoint(pending)

    def checkpoint1(self, page: Path, reels: list[int]) -> Decision:
        cid = "1:" + ",".join(map(str, reels))
        got = self._decision(cid)
        if got is not None:
            return got
        self._wait({"id": cid, "checkpoint": 1, "reels": reels, "page": str(page),
                    "summary": plan_summary(self.project, reels), "images": review_images(self.project, reels),
                    "answers": ["--approve", "--edit (after editing reels/<n>/plan.json)", "--feedback \"...\""]})

    def checkpoint2(self, page: Path, reel: int, looks: list) -> Decision:
        cid = f"2:{reel}"
        got = self._decision(cid)
        if got is not None:
            return got
        self._wait({"id": cid, "checkpoint": 2, "reels": [reel], "page": str(page),
                    "summary": draft_summary(self.project, reel),
                    "looks": [{"n": k + 1, "name": lk.name, "reason": lk.reason,
                               "still": str(self.project.root / lk.still) if lk.still else None}
                              for k, lk in enumerate(looks)],
                    "answers": ["--approve", "--look <name or number>", f"--feedback \"<stage>: ...\" "
                                f"(stages: {', '.join(REDO_ORDER)})"]})


def plan_summary(project, reels: list[int]) -> dict:
    """What checkpoint 1 shows, as data (the plan's texts were written by an agent)."""
    from editz.edit import load_plan
    from editz.reel import plan_path

    out = {}
    for r in reels:
        p = load_plan(plan_path(project, r))
        out[str(r)] = {"clips": [{"id": c.id, "source": c.source, "in_s": c.in_s, "out_s": c.out_s,
                                  "intent": c.intent} for c in p.clips],
                       "cues": [{"role": c.role, "text": c.text, "start_s": c.start_s, "end_s": c.end_s}
                                for c in p.cues],
                       "music": {"track": p.music.track, "start_s": p.music.start_s, "reason": p.music.reason},
                       "fonts": p.fonts.model_dump(mode="json") if p.fonts else None,
                       "plan_file": str(plan_path(project, r))}
    return out


def draft_summary(project, reel: int) -> dict:
    from editz.compose import load_draft
    from editz.reel import reel_dir

    gen, report = load_draft(project, reel)
    qa = reel_dir(project, reel) / "qa.json"
    return {"draft": str(gen / "draft.mp4"), "duration_s": report.get("duration_s"),
            "qa": json.loads(qa.read_text()) if qa.is_file() else None}


def review_images(project, reels: list[int]) -> list[str]:
    out = []
    for r in reels:
        folder = project.root / "review" / "assets" / f"reel-{r}"
        out += [str(p) for p in sorted(folder.glob("*")) if p.suffix in (".jpg", ".png")]
    return out


def record_decision(project_root: Path, action: str, text: str = "", stage: str | None = None,
                    look: str | None = None) -> dict:
    """`editz checkpoint`: check the answer against the waiting checkpoint and write decision.json."""
    p = inbox(project_root) / "checkpoint.json"
    if not p.is_file():
        raise ValueError("no checkpoint is waiting (run `editz run <project> --runner interactive` first)")
    cp = json.loads(p.read_text())
    n = cp["checkpoint"]
    d = {"id": cp["id"], "action": action}
    if action not in ("approve", "edited", "feedback", "look", "reject-asset"):
        raise ValueError("unknown checkpoint action")
    if action == "reject-asset":
        from editz.assetlib.models import parse_ref
        parse_ref(text)
        d["text"] = text
    if action == "edited" and n != 1:
        raise ValueError("--edit is for checkpoint 1 (the plan); at checkpoint 2 give --feedback or --look")
    if action == "look":
        if n != 2:
            raise ValueError("--look is for checkpoint 2")
        names = [lk["name"] for lk in cp.get("looks", [])]
        k = int(look) - 1 if look and look.isdigit() else (names.index(look) if look in names else -1)
        if not 0 <= k < len(names):
            raise ValueError(f"--look takes one of {names} or 1-{len(names)}")
        d["look"] = k
    if action == "feedback":
        if not text.strip():
            raise ValueError("--feedback needs text")
        if n == 1:
            d.update(text=text.strip(), stage="director")
        else:
            named, rest = split_stage(text)
            stage = stage or named
            if stage not in REDO_ORDER:
                raise ValueError(f"checkpoint 2 feedback names a stage: --stage one of {', '.join(REDO_ORDER)} "
                                 "or start the text with '<stage>:'")
            d.update(text=rest if named else text.strip(), stage=stage)
    write_json(inbox(project_root) / "decision.json", d)
    return {**d, "resume": cp.get("resume")}
