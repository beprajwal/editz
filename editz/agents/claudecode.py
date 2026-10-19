"""The claude-code runner: one headless `claude -p` session per AgentCall, on the user's own Claude Code login
(subscription or whatever `claude auth status` reports). Checked against Claude Code 2.1.302.

The session is locked down with documented flags, plus a check of what the session reports it loaded:
- `--tools ""`: no built-in tools (Bash, Read, Write, WebFetch, Agent, ...);
- `--mcp-config <call>/mcp.json --strict-mcp-config`: the only MCP server is `editz mcp-serve --call <call>`,
  which serves exactly the call's tools; `--allowedTools mcp__editz__<each>` + `--permission-mode dontAsk`
  pre-approves those and denies anything else without prompting;
- `--setting-sources ""`: no user, project or local settings, so no hooks, user plugins, permissions rules or
  CLAUDE.md files; CLAUDE_CODE_DISABLE_CLAUDE_MDS / _AUTO_MEMORY / _EXPLORE_PLAN_AGENTS drop memory and the
  built-in Explore/Plan agents; `--disable-slash-commands` drops skills; `--no-session-persistence` keeps
  the transcript off disk; cwd is an empty folder in the call folder;
- not `--bare`: it would force ANTHROPIC_API_KEY auth. ANTHROPIC_API_KEY is removed from the environment so
  the login is what pays (use the sdk runner for API-key billing);
- the init message is checked before the model runs: its tools must be exactly the call's, the only MCP
  server editz (connected), no plugin beyond Claude Code's built-in ones, no skills or slash commands, no
  API key, permission mode dontAsk. Anything else kills the session and fails the stage (not retried).

What stays: the session runs under the user's ~/.claude config dir (that is where the login lives), so
Claude Code's built-in plugins and agent definitions are listed (without the Agent tool they can't be used),
and Claude Code may attach a short note about the account to the prompt. The sdk runner is stricter
(--bare, its own CLAUDE_CONFIG_DIR, API key only).

Costs: only a login detected as a SUBSCRIPTION (`claude auth status`: claude.ai, run by editz.agents.select when
the run starts; the init message must also say apiKeySource none) is $0 per call. With an API-key/console
login, or when the login can't be identified, calls are billed in dollars: Claude Code's figure, else tokens x
[agents.prices], else the call's cap (cost_source "estimated"/"cap", never $0), and --max-budget-usd applies.
On a subscription, Claude Code reports total_cost_usd, a list-price estimate; on a Claude
login nothing is billed per call, so unless the user priced the model in [agents.prices] a call is $0 billed
(cost_source "subscription"; Claude Code's own figure goes in the note) and the dollar budget does not move: the
hard limits are tokens, turns and time. With a configured price the call is tokens x price (cost_source
"estimated"), the dollar budget applies and --max-budget-usd is passed per call; a session with no result and no
usage is then charged the call's cap. (A Claude Code login on a console/API account is billed per call: price the
model.) Tokens are capped
per call ([agents.<name>] max_tokens: the stream's usage is summed per message and the session is killed when it
passes the cap, subtype error_max_tokens, not retried; a submission the MCP server accepted before the stop
stands, and nothing can be submitted after it: the whole process group is gone) and per run, with turns
(--max-turns) and time.
"""
import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from editz.agents.external import (find_cli, finish_session, grace_note, prepare, run_process, server_command,
                                  server_env, tokens)
from editz.agents.pricing import charge
from editz.agents.served import close_session, mark_grace
from editz.agents.runner import AgentCall, AgentFailed, CallUsage, RunOutcome, scrub
from editz.agents.wire import user_blocks
from editz.fsutil import write_json

CLAUDE = "claude"
SERVER = "editz"
TESTED_VERSION = "2.1.302"
ENV_ON = {"CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
          "CLAUDE_CODE_DISABLE_EXPLORE_PLAN_AGENTS": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
          "ENABLE_TOOL_SEARCH": "false"}
ENV_OFF = ("ANTHROPIC_API_KEY",)
COST_NOTE = "subscription: not billed per call (Claude Code's list-price estimate: ${listed:.4f})"


def tool_name(name: str) -> str:
    return f"mcp__{SERVER}__{name}"


def argv(call: AgentCall, workdir: Path, exe: str = CLAUDE, dollars: bool = True) -> list[str]:
    """`dollars`: pass --max-budget-usd (only when a price is configured: a subscription has no dollar budget)."""
    allowed = ",".join(tool_name(n) for n in call.tool_names())
    out = [exe, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
            "--model", call.model, "--effort", call.effort, "--system-prompt-file", str(workdir / "system.md"),
            "--tools", "", "--mcp-config", str(workdir / "mcp.json"), "--strict-mcp-config",
            "--allowedTools", allowed, "--permission-mode", "dontAsk", "--setting-sources", "",
            "--disable-slash-commands", "--no-session-persistence", "--max-turns", str(call.max_turns)]
    return out + ["--max-budget-usd", f"{call.max_usd:.4f}"] if dollars else out


def environment(base: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in (os.environ if base is None else base).items() if k not in ENV_OFF}
    return {**env, **ENV_ON}


def write_session(call: AgentCall, workdir: Path) -> None:
    prepare(call, workdir)
    (workdir / "sandbox").mkdir(exist_ok=True)
    (workdir / "system.md").write_text(call.system)
    command, args = server_command(workdir)
    write_json(workdir / "mcp.json", {"mcpServers": {SERVER: {"type": "stdio", "command": command, "args": args,
                                                              "env": server_env()}}})


def check_init(msg: dict, call: AgentCall) -> str | None:
    """Why the session must not run, from its init message (None: it is as locked down as editz asked)."""
    want = {tool_name(n) for n in call.tool_names()}
    tools = set(msg.get("tools") or [])
    if tools != want:
        return (f"the session's tools are not the call's: extra {sorted(tools - want)}, missing "
                f"{sorted(want - tools)}")
    servers = {s.get("name"): s.get("status") for s in msg.get("mcp_servers") or []}
    if set(servers) != {SERVER}:
        return f"MCP servers other than editz were loaded: {sorted(set(servers) - {SERVER})}"
    if servers[SERVER] != "connected":
        return f"the editz MCP server is {servers[SERVER]} (see server-errors.log in the call folder)"
    extra = [p.get("name") for p in msg.get("plugins") or [] if p.get("path") != "builtin"]
    if extra:
        return f"user plugins were loaded: {extra}"
    if msg.get("skills") or msg.get("slash_commands"):
        return "skills or slash commands were loaded"
    if msg.get("apiKeySource") not in (None, "none"):
        return f"an API key is in use ({msg.get('apiKeySource')}), not the Claude Code login"
    if msg.get("permissionMode") != "dontAsk":
        return f"permission mode is {msg.get('permissionMode')}, not dontAsk"
    return None


CAPPED = "token cap"


@dataclass
class Stream:
    """The stream-json messages of one session. Usage is summed per assistant message (a message's blocks may
    arrive as several lines with the same usage) so the per-call token cap can stop the session early."""

    call: AgentCall
    workdir: Path | None = None  # where the call's state lives: a cap stop is recorded there first
    init: dict | None = None
    result: dict | None = None
    texts: list[str] = field(default_factory=list)
    usage: dict[str, CallUsage] = field(default_factory=dict)

    def so_far(self) -> CallUsage:
        u = CallUsage()
        for m in self.usage.values():
            u.input_tokens += m.input_tokens
            u.output_tokens += m.output_tokens
            u.cache_read_tokens += m.cache_read_tokens
            u.cache_write_tokens += m.cache_write_tokens
            u.turns += 1
        return u

    def feed(self, line: str) -> str | None:
        try:
            msg = json.loads(line)
        except ValueError:
            return None
        kind = msg.get("type")
        if kind == "system" and msg.get("subtype") == "init":
            self.init = msg
            return check_init(msg, self.call)
        if kind == "assistant":
            m = msg.get("message") or {}
            for block in m.get("content") or []:
                if block.get("type") == "text":
                    self.texts.append(block.get("text", ""))
            u = m.get("usage")
            if u:
                self.usage[m.get("id") or str(len(self.usage))] = CallUsage(
                    input_tokens=int(u.get("input_tokens", 0)), output_tokens=int(u.get("output_tokens", 0)),
                    cache_read_tokens=int(u.get("cache_read_input_tokens", 0)),
                    cache_write_tokens=int(u.get("cache_creation_input_tokens", 0)))
                if self.call.max_tokens and tokens(self.so_far()) > self.call.max_tokens:
                    if self.workdir is not None:  # from now on the MCP server refuses this session's calls
                        close_session(self.workdir, self.call.session, CAPPED)
                    return CAPPED
        elif kind == "result":
            self.result = msg
        return None


def usage_of(result: dict) -> CallUsage:
    u = result.get("usage") or {}
    return CallUsage(cost_usd=float(result.get("total_cost_usd") or 0.0),
                     input_tokens=int(u.get("input_tokens", 0)), output_tokens=int(u.get("output_tokens", 0)),
                     cache_read_tokens=int(u.get("cache_read_input_tokens", 0)),
                     cache_write_tokens=int(u.get("cache_creation_input_tokens", 0)),
                     turns=int(result.get("num_turns") or 0))


class ClaudeCodeRunner:
    name = "claude-code"

    def __init__(self, exe: str | None = None, environ: dict[str, str] | None = None, prices: dict | None = None,
                 auth: str = "unknown"):
        self.exe = exe or find_cli(CLAUDE)
        if self.exe is None:
            raise AgentFailed("the claude-code runner needs Claude Code: `claude` is not on PATH")
        self.environ = environ
        self.prices = prices or {}
        self.auth = auth  # subscription | api_key | unknown (only subscription is $0)

    def run(self, call: AgentCall, workdir: Path) -> RunOutcome:
        write_session(call, workdir)
        stream = Stream(call, workdir)
        message = {"type": "user", "message": {"role": "user", "content": user_blocks(call.content)},
                   "parent_tool_use_id": None}
        proc = run_process(argv(call, workdir, self.exe, self.auth != "subscription" or call.model in self.prices), json.dumps(message) + "\n", environment(self.environ),
                           workdir / "sandbox", call.timeout_s, stream.feed,
                           lambda why: close_session(workdir, call.session, why),
                           lambda: mark_grace(workdir, call.session))
        if stream.init is not None:
            write_json(workdir / "init.json", {k: stream.init.get(k) for k in (
                "tools", "mcp_servers", "plugins", "agents", "skills", "slash_commands", "model", "permissionMode",
                "apiKeySource", "claude_code_version")})
        if proc.stopped and proc.stopped != CAPPED:
            raise AgentFailed(f"{call.agent}: Claude Code session refused: {proc.stopped}")
        tools = finish_session(call, workdir)
        grace = grace_note(call, workdir)
        text = "\n".join(stream.texts)
        r = stream.result
        if proc.stopped == CAPPED:  # killed at the per-call token cap: charge what it used
            u = charge(stream.so_far(), self.auth, call.model, self.prices, call.max_usd)
            return RunOutcome("error_max_tokens", u, tools, text, f"passed the per-call cap of {call.max_tokens} "
                              "tokens", is_error=True, note="killed at the token cap", runner=self.name,
                              auth=self.auth)
        if r is None:
            subtype = "error_timeout" if proc.timed_out else "error_during_execution"
            error = (f"no result within {call.timeout_s}s" if proc.timed_out else
                     f"claude exited {proc.code}: {scrub(proc.stderr.strip()[-400:]) or 'no output'}")
            u = charge(stream.so_far(), self.auth, call.model, self.prices, call.max_usd, lost=True)
            return RunOutcome(subtype, u, tools, text, error, is_error=True, note=grace or (
                "no result message: " + ("charged the call's cap" if u.cost_source == "cap" else
                                         "tokens seen so far; not billed on a subscription" if
                                         u.cost_source == "subscription" else "estimated from the tokens seen")),
                              runner=self.name, auth=self.auth)
        errors = "; ".join(str(e) for e in r.get("errors") or []) or None
        if r.get("is_error") and not errors:
            errors = scrub(str(r.get("result") or r.get("subtype")))
        u = usage_of(r)
        note = COST_NOTE.format(listed=u.cost_usd)
        listed = float(r.get("total_cost_usd") or 0)
        charge(u, self.auth, call.model, self.prices, call.max_usd)
        if u.cost_source == "estimated":
            note = (f"{self.auth} login, billed in dollars: Claude Code's list-price figure ${listed:.4f}"
                    if self.auth != "subscription" else
                    f"estimated from [agents.prices] (Claude Code's list-price figure: ${listed:.4f})")
        elif u.cost_source == "cap":
            note = f"{self.auth} login and no cost reported: charged the call's cap"
        return RunOutcome(r.get("subtype", "success"), u, tools, text, errors, is_error=bool(r.get("is_error")),
                          note=note, runner=self.name, auth=self.auth)
