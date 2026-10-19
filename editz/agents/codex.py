"""The codex runner: one `codex exec` session per AgentCall, on the user's own Codex login (ChatGPT or API
key, whatever `codex login status` reports). Checked against Codex CLI 0.162.1.

Lock-down, all documented `codex exec` flags and config keys (-c values are TOML; --strict-config makes Codex
reject any key it doesn't know, so a typo can't silently weaken this):
- `--ignore-user-config --ignore-rules --ephemeral`: none of ~/.codex/config.toml (its MCP servers, hooks,
  plugins, features, notify), no execpolicy rules, no session files; auth still comes from CODEX_HOME;
- `-s read-only -C <call>/sandbox -c approval_policy="never"`: anything that would need approval fails;
- built-in tools off: `--disable` shell_tool, unified_exec, view_image (reads local images by path), multi_agent,
  apps, plugins, image_generation, browser_use, computer_use, in_app_browser, sleep_tool, goals, tool_suggest,
  skill_search, hooks, memories; `-c web_search="disabled"`; `-c project_doc_max_bytes=0` (no AGENTS.md);
- the only MCP server is editz (`mcp_servers.editz.*`): `required=true` (no session without it),
  `enabled_tools` = the call's tools, `default_tools_approval_mode="approve"` (MCP tool calls would otherwise
  need an approval that `never` refuses);
- the system prompt goes in as `developer_instructions`; images as `--image` files, in prompt order;
- the event stream is watched: an item that ran a command, changed files, searched the web or called another
  MCP server kills the session and fails the stage (not retried).
Residual: Codex's current models are code-mode only (tool_mode "code_mode_only" in its model catalog), so the
model reaches tools through Codex's code-mode host; apply_patch and the MCP resource tools stay listed (no
switch turns them off): the read-only sandbox and approval "never" block apply_patch, and editz serves no
resources. Network stays off in the read-only sandbox.

Costs: a Codex login reports tokens, not dollars. Unknown cost is never free: each call is charged tokens x
[agents.prices][model] (cost_source "estimated") or, when the model has no price, the call's cap ("cap"), so
the run's dollar budget always advances. Tokens count against [agents] max_tokens_per_run; per call, time and
tool turns are capped (the MCP server refuses tools after max_turns - 1 calls, keeping the last for
submit_result) and [agents.<name>] max_tokens is checked when the turn ends (Codex reports usage only then).
"""
import json
from dataclasses import dataclass, field
from pathlib import Path

from editz.agents.external import (find_cli, finish_session, grace_note, prepare, run_process, server_command,
                                  server_env, tokens)
from editz.agents.pricing import charge_unreported
from editz.agents.served import close_session, mark_grace
from editz.agents.runner import SUBMIT, AgentCall, AgentFailed, CallUsage, ImageBlock, RunOutcome, scrub

CODEX = "codex"
SERVER = "editz"
TESTED_VERSION = "0.162.1"
DISABLED = ("shell_tool", "unified_exec", "view_image", "multi_agent", "apps", "plugins", "image_generation",
            "browser_use", "computer_use", "in_app_browser", "sleep_tool", "goals", "tool_suggest", "skill_search",
            "hooks", "memories")
ALLOWED_ITEMS = ("agent_message", "reasoning", "mcp_tool_call", "error", "todo_list")
NOTE = "Codex login: tokens only; cost {how}"


def _toml_str(text: str) -> str:
    out = ['"']
    for ch in text:
        o = ord(ch)
        if ch in '"\\':
            out.append("\\" + ch)
        elif o < 0x20 or o == 0x7F:
            out.append(f"\\u{o:04x}")
        elif o > 0x7E:  # ASCII-only, so no shell or locale can mangle it; \U for characters past the BMP
            out.append(f"\\u{o:04x}" if o <= 0xFFFF else f"\\U{o:08x}")
        else:
            out.append(ch)
    return "".join(out) + '"'


def toml(value) -> str:
    """A TOML value for -c (Codex parses -c values as TOML)."""
    if isinstance(value, dict):
        return "{" + ", ".join(f"{k} = {toml(v)}" for k, v in value.items()) + "}"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(toml(v) for v in value) + "]"
    return _toml_str(str(value))


def prompt(call: AgentCall) -> str:
    """The user message as text: each image becomes a numbered placeholder; the images are attached in order."""
    out, k = [], 0
    for b in call.content:
        if isinstance(b, ImageBlock):
            k += 1
            out.append(f"[attached image {k}: {b.label}]")
        else:
            out.append(b)
    if k:
        out.append(f"The {k} attached images are in the order of the [attached image n: label] markers above.")
    out.append("Your tools are on the MCP server editz (mcp__editz__<name>); end by calling "
               "mcp__editz__submit_result with your whole result.")
    return "\n".join(out) + "\n"


def argv(call: AgentCall, workdir: Path, model: str | None, exe: str = CODEX) -> list[str]:
    command, args = server_command(workdir)
    images = [b.path for b in call.content if isinstance(b, ImageBlock)]
    a = [exe, "exec", "--json", "--skip-git-repo-check", "--ignore-user-config", "--ignore-rules", "--ephemeral",
         "--strict-config", "-s", "read-only", "-C", str(workdir / "sandbox")]
    if model:
        a += ["-m", model]
    conf = {"model_reasoning_effort": call.effort, "approval_policy": "never", "project_doc_max_bytes": 0,
            "web_search": "disabled", "developer_instructions": call.system,
            "mcp_servers.editz.command": command, "mcp_servers.editz.args": args,
            "mcp_servers.editz.env": server_env(), "mcp_servers.editz.required": True,
            "mcp_servers.editz.enabled_tools": call.tool_names(),
            "mcp_servers.editz.default_tools_approval_mode": "approve",
            "mcp_servers.editz.startup_timeout_sec": 60, "mcp_servers.editz.tool_timeout_sec": call.timeout_s}
    for key, value in conf.items():
        a += ["-c", f"{key}={toml(value)}"]
    a += [f"--disable={f}" for f in DISABLED]
    a += [f"--image={p}" for p in images]
    return a + ["-o", str(workdir / "last-message.txt")]


@dataclass
class Events:
    """The JSONL events of one `codex exec --json` session."""

    usage: CallUsage = field(default_factory=CallUsage)
    completed: bool = False
    errors: list[str] = field(default_factory=list)
    texts: list[str] = field(default_factory=list)

    def feed(self, line: str) -> str | None:
        try:
            ev = json.loads(line)
        except ValueError:
            return None
        kind = ev.get("type")
        if kind == "turn.completed":
            self.completed = True
            u = ev.get("usage") or {}
            cached = int(u.get("cached_input_tokens", 0))
            self.usage.input_tokens += max(0, int(u.get("input_tokens", 0)) - cached)
            self.usage.cache_read_tokens += cached
            self.usage.cache_write_tokens += int(u.get("cache_write_input_tokens", 0))
            self.usage.output_tokens += int(u.get("output_tokens", 0))
        elif kind in ("turn.failed", "error"):
            err = ev.get("error") or {}
            self.errors.append(scrub(str(err.get("message") if isinstance(err, dict) else ev.get("message"))))
        elif kind in ("item.started", "item.completed"):
            item = ev.get("item") or {}
            t = item.get("type")
            if t not in ALLOWED_ITEMS:
                return f"Codex ran a {t} item, which editz does not allow"
            if t == "mcp_tool_call":
                if item.get("server") != SERVER:
                    return f"Codex called the MCP server {item.get('server')!r}, not editz"
                if kind == "item.completed":
                    self.usage.turns += 1
            elif t == "agent_message" and kind == "item.completed":
                self.texts.append(item.get("text", ""))
        return None


class CodexRunner:
    name = "codex"

    def __init__(self, models: dict[str, str | None] | None = None, exe: str | None = None,
                 environ: dict[str, str] | None = None, prices: dict | None = None):
        self.exe = exe or find_cli(CODEX)
        if self.exe is None:
            raise AgentFailed("the codex runner needs the Codex CLI: `codex` is not on PATH")
        self.models = models or {}
        self.environ = environ
        self.prices = prices or {}

    def run(self, call: AgentCall, workdir: Path) -> RunOutcome:
        import os

        prepare(call, workdir)
        (workdir / "sandbox").mkdir(exist_ok=True)
        events = Events()
        env = dict(os.environ if self.environ is None else self.environ)
        proc = run_process(argv(call, workdir, self.models.get(call.agent), self.exe), prompt(call), env,
                           workdir / "sandbox", call.timeout_s, events.feed,
                           lambda why: close_session(workdir, call.session, why),
                           lambda: mark_grace(workdir, call.session))
        if proc.stopped:
            raise AgentFailed(f"{call.agent}: Codex session refused: {proc.stopped}")
        tools = finish_session(call, workdir)
        events.usage.turns += 1
        text = "\n".join(events.texts)
        model = self.models.get(call.agent) or "codex-default"
        u = events.usage
        if proc.timed_out or not events.completed:  # usage unknown: charge the cap
            u.cost_usd, u.cost_source = call.max_usd, "cap"
        else:
            charge_unreported(u, model, self.prices, call.max_usd)
            if u.cost_source == "sdk":  # no tokens at all: nothing was spent
                u.cost_source = "estimated"
        how = {"cap": "unknown, charged the call's cap", "estimated": "estimated from [agents.prices]"}[u.cost_source]
        common = dict(note=NOTE.format(how=how), runner=self.name, model=model)
        if proc.timed_out:
            grace = grace_note(call, workdir)
            return RunOutcome("error_timeout", u, tools, text, f"no result within {call.timeout_s}s", is_error=True,
                              **{**common, "note": grace or common["note"]})
        if not events.completed or proc.code != 0:
            detail = "; ".join(events.errors) or scrub(proc.stderr.strip()[-400:]) or "no output"
            return RunOutcome("error_during_execution", u, tools, text, f"codex exited {proc.code}: {detail}",
                              is_error=True, **common)
        if call.max_tokens and tokens(u) > call.max_tokens and SUBMIT not in tools:
            return RunOutcome("error_max_tokens", u, tools, text, f"used {tokens(u)} tokens, over the per-call cap "
                              f"of {call.max_tokens}", is_error=True, **common)
        return RunOutcome("success", u, tools, text, None, **common)
