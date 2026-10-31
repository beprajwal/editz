"""One agent call: the request, the runner interface (real SDK or fake), and the submit/retry rules.

Every agent answers through one tool, `submit_result`, whose handler validates the JSON (strict pydantic model,
then the stage's own checks). A rejected submission returns the errors as the tool result, so the agent fixes
them in the same session. The spec's rule holds: one retry with the validation error, then the stage fails:
- at most 2 submissions per stage call (the second rejection ends it);
- at most 2 sessions: a session that ends with no accepted submission (e.g. out of turns, or it never
  submitted) gets one more session whose prompt carries the last errors.
"""
import hashlib
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Generic, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from editz.agents.usage import Ledger

T = TypeVar("T", bound=BaseModel)
SUBMIT = "submit_result"
MAX_SUBMISSIONS = 2
MAX_SESSIONS = 2
MAX_RETRY_ERRORS = 12  # validation errors carried into a retry session
FATAL_SUBTYPES = ("error_max_budget_usd", "error_max_tokens")  # never retried: budgets are hard stops


class AgentFailed(Exception):
    pass


@dataclass(frozen=True)
class ImageBlock:
    path: Path
    label: str

    @property
    def media_type(self) -> str:
        return "image/jpeg" if self.path.suffix.lower() in (".jpg", ".jpeg") else "image/png"


Block = str | ImageBlock


@dataclass
class ToolResult:
    text: str = ""
    images: list[ImageBlock] = field(default_factory=list)
    is_error: bool = False


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict
    handler: Callable[[dict], ToolResult]


@dataclass
class ImageBudget:
    """Images one call may still receive from tools (its prompt images are counted first)."""

    left: int

    def take(self, n: int = 1) -> bool:
        if n > self.left:
            return False
        self.left -= n
        return True


@dataclass
class AgentCall:
    """Everything a runner needs for one session. `content` is the user message, in order.

    The fields after `tools` are for runners that serve the tools out of process (claude-code, codex,
    interactive): the call's Binding and scope (editz/agents/callfile.py) rebuild the same tools there, `key`
    names the request across sessions and re-runs, and `budget` is the call's image budget (the runner sets
    what the out-of-process session used, for the ledger)."""

    agent: str
    stage: str
    model: str
    effort: str
    max_turns: int
    max_usd: float
    timeout_s: int
    system: str
    content: list[Block]
    tools: list[ToolSpec]
    reel: int | None = None
    session: int = 1
    key: str = ""
    max_images: int = 0
    max_tokens: int = 0  # per session (0: no cap)
    binding: object = None  # editz.agents.binding.Binding
    scope: dict | None = None
    budget: ImageBudget | None = None
    submit_help: str = ""

    @property
    def images(self) -> int:
        return sum(isinstance(b, ImageBlock) for b in self.content)

    def tool_names(self) -> list[str]:
        return [t.name for t in self.tools]


@dataclass
class CallUsage:
    cost_usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    turns: int = 0
    # sdk (the SDK reported it) | subscription (claude-code / codex on a login, and interactive calls: $0 billed,
    # tokens/turns/time are the limits) | estimated (tokens x [agents.prices]) | cap (unknown: the call's cap;
    # the sdk runner never treats unknown cost as free).
    cost_source: str = "sdk"


@dataclass
class RunOutcome:
    subtype: str  # "success" or the SDK's error subtype
    usage: CallUsage
    tool_calls: list[str] = field(default_factory=list)
    text: str = ""
    error: str | None = None
    is_error: bool = False  # the SDK's ResultMessage.is_error, or a failure before any result
    note: str | None = None  # e.g. the cost is an estimate
    runner: str | None = None  # which runner ran the session (sdk, claude-code, codex, interactive)
    model: str | None = None  # the model the runner used, when it isn't the request's Claude model (codex)
    auth: str | None = None  # subscription | api_key | unknown: how the CLI was logged in (None: no CLI login)


class AgentRunner(Protocol):
    def run(self, call: AgentCall, workdir: Path) -> RunOutcome: ...


_ABS_PATH = re.compile(r"(?<![\w.:/>-])/(?:[\w.+@~=-]+/)*[\w.+@~=-]+")
_KNOWN = re.compile(r"\((known|allowed|available): ([^)]*)\)")


def scrub(text: str, roots: dict[str, str] | None = None, limit: int = 600) -> str:
    """Error text meant for an agent: project-relative paths only (absolute ones are cut to their last part),
    catalog listings reduced to a count, and a length cap. `roots` maps absolute folders to short names."""
    for root, name in sorted((roots or {}).items(), key=lambda kv: -len(kv[0])):
        text = text.replace(root, name)
    text = _ABS_PATH.sub(lambda m: m.group(0).rsplit("/", 1)[-1], text)
    text = _KNOWN.sub(lambda m: f"({len([x for x in m.group(2).split(',') if x.strip()])} {m.group(1)}; "
                                "use one listed in your task)", text)
    return text if len(text) <= limit else text[:limit - 3] + "..."


def errors_of(e: ValidationError, limit: int = 12) -> list[str]:
    out = []
    for err in e.errors()[:limit]:
        loc = ".".join(str(x) for x in err["loc"]) or "(root)"
        out.append(f"{loc}: {err['msg']}")
    if len(e.errors()) > limit:
        out.append(f"... and {len(e.errors()) - limit} more")
    return out


def _inline(node, defs: dict):
    """Resolve local $refs (our models are not recursive) and turn tuples (prefixItems) into fixed arrays, so
    the tool schema is plain JSON Schema any MCP client accepts."""
    if isinstance(node, list):
        return [_inline(x, defs) for x in node]
    if not isinstance(node, dict):
        return node
    if "$ref" in node:
        target = _inline(defs[node["$ref"].rsplit("/", 1)[-1]], defs)
        rest = {k: v for k, v in node.items() if k != "$ref"}
        return {**target, **_inline(rest, defs)}
    out = {k: _inline(v, defs) for k, v in node.items() if k not in ("$defs", "$schema")}
    if "prefixItems" in out:
        items = out.pop("prefixItems")
        out["items"] = items[0] if all(i == items[0] for i in items) else {"anyOf": items}
        out["minItems"] = out["maxItems"] = len(items)
    return out


def tool_schema(model: type[BaseModel]) -> dict:
    schema = model.model_json_schema()
    return _inline(schema, schema.get("$defs", {}))


class Submission(Generic[T]):
    """The submit_result tool for one stage call: strict validation, then the stage's checks."""

    def __init__(self, model: type[T], check: Callable[[T], list[str]] | None = None,
                 max_attempts: int = MAX_SUBMISSIONS):
        self.model = model
        self.check = check or (lambda _: [])
        self.max_attempts = max_attempts
        self.accepted: T | None = None
        self.attempts = 0
        self.errors: list[str] = []
        self.raw: dict | None = None

    def handle(self, args: dict) -> ToolResult:
        if self.accepted is not None:
            return ToolResult("already accepted; end your turn now")
        if self.attempts >= self.max_attempts:
            return ToolResult("no submissions left; end your turn now", is_error=True)
        self.attempts += 1
        self.raw = args
        try:
            value = self.model.model_validate_json(json.dumps(args))
            errors = self.check(value)
        except ValidationError as e:
            errors = errors_of(e)
        if not errors:
            self.accepted = value
            self.errors = []
            return ToolResult("accepted. End your turn now; do not call any more tools.")
        errors = [scrub(e) for e in errors]
        self.errors = errors
        if self.attempts >= self.max_attempts:
            return ToolResult("rejected again; no submissions left. End your turn now.\n- " + "\n- ".join(errors),
                              is_error=True)
        left = self.max_attempts - self.attempts
        note = "this is your last attempt" if left == 1 else f"{left} attempts left"
        return ToolResult("rejected. Fix every problem below and call submit_result again with the whole "
                          f"corrected result ({note}):\n- " + "\n- ".join(errors), is_error=True)

    def tool(self, description: str) -> ToolSpec:
        return ToolSpec(SUBMIT, description, tool_schema(self.model), self.handle)


@dataclass
class AgentRequest(Generic[T]):
    """A stage's call before the runner sees it. build() makes the session's AgentCall."""

    agent: str
    stage: str
    reel: int | None
    model: str
    effort: str
    max_turns: int
    max_usd: float
    max_images: int
    timeout_s: int
    system: str
    content: list[Block]
    output: type[T]
    submit_help: str
    tools: list[ToolSpec] = field(default_factory=list)
    check: Callable[[T], list[str]] | None = None
    budget: ImageBudget = field(default_factory=lambda: ImageBudget(0))
    binding: object = None  # editz.agents.binding.Binding: lets a runner rebuild the tools out of process
    max_tokens: int = 0  # per session (0: no cap); enforced by the claude-code and codex runners
    scope: dict | None = None  # the run the call belongs to (RunContext.scope())
    max_sessions: int = MAX_SESSIONS
    max_submissions: int = MAX_SUBMISSIONS

    def prompt_images(self) -> int:
        return sum(isinstance(b, ImageBlock) for b in self.content)

    def key(self) -> str:
        """Stable across sessions and re-runs of the same request: what the agent is asked, not when. Images count
        by content (sha256 of their bytes), so a frame re-rendered at the same path with other pixels is a new
        request and never reuses an answer given about the old one."""
        blocks = [{"image": str(b.path), "label": b.label, "sha256": _digest(b.path)} if isinstance(b, ImageBlock)
                  else b for b in self.content]
        binding = self.binding.to_json() if self.binding is not None else None
        data = json.dumps([self.agent, self.stage, self.reel, self.system, blocks, binding], sort_keys=True,
                          default=str)
        return hashlib.sha256(data.encode()).hexdigest()[:16]


def _digest(path: Path) -> str:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return "missing"


def retry_note(sub: Submission) -> str:
    """The next session's note. Validation errors quote what the agent wrote (even rejected field names), so
    they go in an escaped untrusted block (capped); only fixed sentences stay outside it."""
    from editz.agents.prompting import untrusted  # prompting imports this module

    if sub.errors:
        return ("Your previous session submitted a result that failed validation; the problems are listed below "
                "as data. Fix them and submit the whole corrected result with submit_result (your last attempt).\n"
                + untrusted("validation_errors", [scrub(e, limit=300) for e in sub.errors[:MAX_RETRY_ERRORS]]))
    return "Your previous session ended without an accepted submit_result call. Call submit_result this time."


def run_agent(req: AgentRequest[T], runner: AgentRunner, ledger: Ledger, workdir: Path) -> T:
    """Run the request (at most two sessions) and return the accepted output, or raise AgentFailed."""
    if req.prompt_images() > req.max_images:
        raise AgentFailed(f"{req.agent}: {req.prompt_images()} prompt images exceed max_images={req.max_images}")
    sub: Submission[T] = Submission(req.output, req.check, req.max_submissions)
    submit = sub.tool(req.submit_help)
    key = req.key()
    last = None
    sessions = max(1, min(MAX_SESSIONS, req.max_sessions))
    for session in range(1, sessions + 1):
        ledger.check(req.agent)
        req.budget.left = req.max_images - req.prompt_images()
        content = list(req.content) + ([retry_note(sub)] if session > 1 else [])
        tokens_cap = ledger.tokens_cap(req.max_tokens)
        call = AgentCall(req.agent, req.stage, req.model, req.effort, req.max_turns, ledger.cap(req.max_usd),
                         req.timeout_s, req.system, content, [*req.tools, submit], reel=req.reel, session=session,
                         key=key, max_images=req.max_images, max_tokens=tokens_cap, binding=req.binding,
                         scope=req.scope, budget=req.budget, submit_help=req.submit_help)
        started, t0 = datetime.now(UTC), time.monotonic()
        last = runner.run(call, workdir)
        u = last.usage
        ledger.record(agent=req.agent, stage=req.stage, reel=req.reel, model=last.model or req.model,
                      session=session, subtype=last.subtype, accepted=sub.accepted is not None, cost_usd=u.cost_usd,
                      input_tokens=u.input_tokens, output_tokens=u.output_tokens,
                      cache_read_tokens=u.cache_read_tokens, cache_write_tokens=u.cache_write_tokens,
                      turns=u.turns, cost_source=u.cost_source, images=req.max_images - req.budget.left,
                      tool_calls=last.tool_calls, is_error=last.is_error, note=last.note, runner=last.runner, auth=last.auth,
                      duration_s=round(time.monotonic() - t0, 3), started_at=started)
        if sub.accepted is not None:
            return sub.accepted
        if last.subtype in FATAL_SUBTYPES:
            cap = (f"token cap ({call.max_tokens} tokens)" if last.subtype == "error_max_tokens"
                   else f"budget (${call.max_usd:.2f})")
            raise AgentFailed(f"{req.agent}: the call hit its {cap} before submitting")
        if sub.attempts >= sub.max_attempts:
            break
    detail = "; ".join(sub.errors) if sub.errors else (last.error or f"ended with {last.subtype}") if last else ""
    raise AgentFailed(f"{req.agent}: no valid result after {sessions} sessions: {detail}")


@dataclass(frozen=True)
class FakeStep:
    tool: str
    args: dict


Script = list[FakeStep] | Callable[[AgentCall], list[FakeStep]]


class FakeRunner:
    """Stands in for the SDK: plays scripted tool calls (through the real handlers) per agent, in order.

    scripts[agent] is a list of sessions; each is a list of FakeSteps or a function of the AgentCall that
    returns them. Calling a tool the call doesn't offer fails the test (that would be a disallowed tool)."""

    def __init__(self, scripts: dict[str, list[Script]], cost_usd: float = 0.01):
        self.scripts = {k: list(v) for k, v in scripts.items()}
        self.cost_usd = cost_usd
        self.calls: list[AgentCall] = []
        self.results: list[list[ToolResult]] = []

    def run(self, call: AgentCall, workdir: Path) -> RunOutcome:
        self.calls.append(call)
        queue = self.scripts.get(call.agent)
        if not queue:
            raise AssertionError(f"FakeRunner has no script left for {call.agent}")
        script = queue.pop(0) if len(queue) > 1 else queue[0]
        steps = script(call) if callable(script) else script
        tools = {t.name: t for t in call.tools}
        results, names = [], []
        for step in steps:
            if step.tool not in tools:
                raise AssertionError(f"{call.agent} called {step.tool!r}, not in its allowlist {sorted(tools)}")
            names.append(step.tool)
            results.append(tools[step.tool].handler(step.args))
        self.results.append(results)
        return RunOutcome("success", CallUsage(cost_usd=self.cost_usd, input_tokens=1000, output_tokens=100,
                                               turns=len(steps) + 1), names)


def submit(output: BaseModel | dict) -> list[FakeStep]:
    data = output.model_dump(mode="json", exclude_none=True) if isinstance(output, BaseModel) else output
    return [FakeStep(SUBMIT, data)]
