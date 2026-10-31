"""What one agent call can do, as data: a Binding is a kind (one per stage) and JSON params (ids, file paths,
counts). bind() turns it into the call's output model, tools and checks.

The same bind() runs in two places, so every runner gets the same tools and the same validation:
- in the orchestrator: the sdk runner serves the tools in-process, and every runner's accepted answer goes
  through this Submission (an out-of-process session's submissions are replayed into it);
- in `editz mcp-serve`, the stdio MCP server the claude-code, codex and interactive runners talk to.
Stage modules register their binder with @binder(kind) when they are imported; bind() imports them all.
"""
from collections.abc import Callable
from dataclasses import dataclass, field
from importlib import import_module
from typing import TYPE_CHECKING

from pydantic import BaseModel

from editz.agents.runner import ToolSpec

if TYPE_CHECKING:
    from editz.agents.context import RunContext
    from editz.agents.tools import ToolContext

STAGE_MODULES = ("scout", "director", "crafter", "colorist", "cameraman", "qa", "asset_review", "roles")
AGENTS = ("scout", "director", "crafter", "colorist", "cameraman", "qa")
OPTIONAL_TOOLS = frozenset({"role_draft"})  # bound only when the run allows it


@dataclass(frozen=True)
class Binding:
    kind: str
    params: dict = field(default_factory=dict)

    def to_json(self) -> dict:
        return {"kind": self.kind, "params": self.params}

    @classmethod
    def from_json(cls, data: dict) -> "Binding":
        return cls(data["kind"], dict(data.get("params") or {}))


@dataclass
class Bound:
    """A bound call: the output model, its tools (without submit_result), the stage's checks and any state the
    stage reads back after acceptance (e.g. the Director's snapped plans)."""

    output: type[BaseModel]
    tools: list[ToolSpec]
    check: Callable | None = None
    state: object = None
    submissions: int = 2  # submit_result attempts per call (runner.MAX_SUBMISSIONS; more for stages with many checks)


Binder = Callable[["RunContext", "ToolContext", dict], Bound]


@dataclass(frozen=True)
class Kind:
    """A registered binding kind: its binder and, statically, its output model and tool names (the interactive
    MCP server lists them before any call exists)."""

    name: str
    agent: str
    output: type[BaseModel]
    tools: tuple[str, ...]
    fn: Binder


_KINDS: dict[str, Kind] = {}


def binder(kind: str, agent: str, output: type[BaseModel], tools: tuple[str, ...] = ()) -> Callable[[Binder], Binder]:
    def register(fn: Binder) -> Binder:
        _KINDS[kind] = Kind(kind, agent, output, tuple(tools), fn)
        return fn

    return register


def kinds() -> dict[str, Kind]:
    _load()
    return dict(_KINDS)


def kinds_of(agent: str) -> list[Kind]:
    """The kinds of a built-in agent; a dynamic role ("x-<slug>") has the four role kinds (one per contract)."""
    owner = "x" if agent.startswith("x-") else agent
    return [k for k in kinds().values() if k.agent == owner]


def _load() -> None:
    for name in STAGE_MODULES:
        import_module(f"editz.agents.{name}")


def bind(ctx: "RunContext", tctx: "ToolContext", binding: Binding) -> Bound:
    _load()
    if binding.kind not in _KINDS:
        raise KeyError(f"unknown agent binding {binding.kind!r}")
    kind = _KINDS[binding.kind]
    bound = kind.fn(ctx, tctx, binding.params)
    names = tuple(t.name for t in bound.tools)
    # a dynamic role gets the subset of the role tools its manifest lists; the Director gets role_draft only when
    # the run allows new roles. Every other tool is exactly the registration, in its order.
    optional = set(kind.tools) if kind.agent == "x" else OPTIONAL_TOOLS
    if (names != tuple(n for n in kind.tools if n in names) or set(kind.tools) - optional - set(names)
            or bound.output is not kind.output):
        raise AssertionError(f"binding {kind.name}: tools/output differ from its registration")
    return bound
