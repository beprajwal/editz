"""The real runner: one Claude Agent SDK session per AgentCall (claude-agent-sdk 0.2.163, which bundles the
Claude Code CLI 2.1.286; install with `uv sync --extra agents`).

Lock-down, all documented SDK/CLI options:
- tools=[] removes every built-in tool (Bash, Read, Write, ...); only the call's in-process MCP tools exist,
  served by create_sdk_mcp_server in this process;
- allowed_tools lists exactly those tools (mcp__editz__<name>) and permission_mode="dontAsk" denies anything
  else instead of prompting; a PreToolUse hook denies any other tool name as a second line;
- setting_sources=[] and --bare: no user/project settings, CLAUDE.md, plugins, hooks or keychain/OAuth;
  under --bare the CLI authenticates strictly with ANTHROPIC_API_KEY from the environment;
- strict_mcp_config: no MCP servers from anywhere else; ENABLE_TOOL_SEARCH=false loads our few tools upfront;
- CLAUDE_CONFIG_DIR points into the run folder, cwd is an empty sandbox folder there;
- model, effort, adaptive thinking, max_turns and max_budget_usd come from the call.
Images go in as base64 image blocks of one streamed user message (the SDK's streaming input mode).
"""
import asyncio
import base64
import os
import warnings
from pathlib import Path

from editz.agents.prompting import untrusted
from editz.agents.runner import AgentCall, AgentFailed, CallUsage, ImageBlock, RunOutcome, ToolSpec
from editz.config import Config

SERVER = "editz"
SDK_VERSION = "0.2.163"
INSTALL_HINT = "the agents need the Claude Agent SDK: run `uv sync --extra agents`"
KEY_HINT = "set ANTHROPIC_API_KEY in the environment (editz never reads API keys from files)"


def _sdk():
    try:
        import claude_agent_sdk
    except ImportError as e:
        raise AgentFailed(INSTALL_HINT) from e
    return claude_agent_sdk


def tool_name(spec: ToolSpec) -> str:
    return f"mcp__{SERVER}__{spec.name}"


def _b64(path: Path) -> str:
    return base64.b64encode(path.read_bytes()).decode("ascii")


def content_blocks(call: AgentCall) -> list[dict]:
    blocks: list[dict] = []
    for b in call.content:
        if isinstance(b, ImageBlock):
            blocks.append({"type": "text", "text": f"Image: {b.label}"})
            blocks.append({"type": "image", "source": {"type": "base64", "media_type": b.media_type,
                                                      "data": _b64(b.path)}})
        else:
            blocks.append({"type": "text", "text": b})
    return blocks


def mcp_tool(sdk, spec: ToolSpec, lock: asyncio.Lock | None = None):
    """Wrap a ToolSpec for the SDK. Every result text goes back to the model inside an escaped
    <untrusted_data name="tool_result"> block (tool output can carry footage- or metadata-derived text, and
    submit_result rejections quote what the agent wrote). Handlers touch shared state (image budget, file
    counters, the submission), so calls run one at a time under `lock`."""
    lock = lock or asyncio.Lock()

    async def handler(args: dict) -> dict:
        async with lock:
            result = await asyncio.to_thread(spec.handler, args)
        content: list[dict] = [{"type": "text", "text": untrusted(
            "tool_result", result.text or ("error" if result.is_error else "ok"))}]
        for img in result.images:
            content.append({"type": "text", "text": f"Image: {img.label}"})
            content.append({"type": "image", "data": _b64(img.path), "mimeType": img.media_type})
        out: dict = {"content": content}
        if result.is_error:
            out["is_error"] = True
        return out

    return sdk.tool(spec.name, spec.description, spec.input_schema)(handler)


def options(call: AgentCall, workdir: Path, sdk=None):
    sdk = sdk or _sdk()
    allowed = [tool_name(t) for t in call.tools]
    lock = asyncio.Lock()
    server = sdk.create_sdk_mcp_server(name=SERVER, version="1.0.0",
                                       tools=[mcp_tool(sdk, t, lock) for t in call.tools])
    sandbox = workdir / "sandbox"
    sandbox.mkdir(parents=True, exist_ok=True)

    async def only_ours(data, tool_use_id, context):
        name = data.get("tool_name", "")
        if name in allowed:
            return {}
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                       "permissionDecisionReason": f"{name} is not an editz tool for this call"}}

    return sdk.ClaudeAgentOptions(
        system_prompt=call.system,
        model=call.model,
        effort=call.effort,
        thinking={"type": "adaptive"},
        tools=[],
        mcp_servers={SERVER: server},
        strict_mcp_config=True,
        allowed_tools=allowed,
        permission_mode="dontAsk",
        setting_sources=[],
        hooks={"PreToolUse": [sdk.HookMatcher(matcher=None, hooks=[only_ours])]},
        max_turns=call.max_turns,
        max_budget_usd=call.max_usd,
        cwd=str(sandbox),
        env={"CLAUDE_CONFIG_DIR": str(workdir / "claude"), "ENABLE_TOOL_SEARCH": "false",
             "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"},
        extra_args={"bare": None},
    )


def usage_of(result, call: AgentCall | None = None, prices: dict | None = None) -> CallUsage:
    """Tokens and cost of a finished session. A missing cost (None or 0 with tokens used) is never free: it is
    estimated from the model's list price when the table has it, else the call's cap is charged."""
    u = (result.usage or {}) if result is not None else {}
    usage = CallUsage(cost_usd=float(result.total_cost_usd or 0.0) if result is not None else 0.0,
                      input_tokens=int(u.get("input_tokens", 0)), output_tokens=int(u.get("output_tokens", 0)),
                      cache_read_tokens=int(u.get("cache_read_input_tokens", 0)),
                      cache_write_tokens=int(u.get("cache_creation_input_tokens", 0)),
                      turns=int(result.num_turns) if result is not None else 0)
    used = usage.input_tokens + usage.output_tokens + usage.cache_read_tokens + usage.cache_write_tokens
    if result is not None and usage.cost_usd <= 0 and used > 0:
        warnings.warn("the SDK reported tokens but no cost for this call; charging an estimate so the run's "
                      "budget still advances", stacklevel=2)
        price = (prices or {}).get(call.model) if call is not None else None
        if price is not None:
            usage.cost_usd = round((usage.input_tokens * price.input + usage.output_tokens * price.output
                                    + usage.cache_read_tokens * price.cache_read
                                    + usage.cache_write_tokens * price.cache_write) / 1e6, 6)
            usage.cost_source = "estimated"
        else:
            usage.cost_usd = call.max_usd if call is not None else 0.0
            usage.cost_source = "cap"
        usage.cost_usd = max(usage.cost_usd, 1e-6)
    return usage


class SdkRunner:
    def __init__(self, environ: dict[str, str] | None = None, prices: dict | None = None):
        env = os.environ if environ is None else environ
        if not env.get("ANTHROPIC_API_KEY"):
            raise AgentFailed(KEY_HINT)
        self.sdk = _sdk()
        self.prices = Config().agents.prices if prices is None else prices

    async def _session(self, call: AgentCall, workdir: Path) -> RunOutcome:
        sdk = self.sdk
        opts = options(call, workdir, sdk)
        message = {"type": "user", "message": {"role": "user", "content": content_blocks(call)},
                   "parent_tool_use_id": None}

        async def prompt():
            yield message

        result, calls, texts = None, [], []
        try:
            async for m in sdk.query(prompt=prompt(), options=opts):
                if isinstance(m, sdk.AssistantMessage):
                    for block in m.content:
                        if isinstance(block, sdk.ToolUseBlock):
                            calls.append(block.name.removeprefix(f"mcp__{SERVER}__"))
                        elif isinstance(block, sdk.TextBlock):
                            texts.append(block.text)
                elif isinstance(m, sdk.ResultMessage):
                    result = m
        except Exception as e:  # query() raises after yielding an error result; keep that result's usage
            if result is None:
                return self.lost(call, "error_during_execution", calls, texts, str(e))
        if result is None:
            return self.lost(call, "error_during_execution", calls, texts, "no result message")
        return RunOutcome(result.subtype, usage_of(result, call, self.prices), calls, "\n".join(texts),
                          "; ".join(result.errors or []) or None, is_error=bool(result.is_error))

    @staticmethod
    def lost(call: AgentCall, subtype: str, calls: list[str], texts: list[str], error: str) -> RunOutcome:
        """No result message (timeout, crash): the real cost is unknown, so the call's cap is charged. That is
        the most it could have spent (max_budget_usd), and it keeps the run budget a hard stop."""
        return RunOutcome(subtype, CallUsage(cost_usd=call.max_usd, cost_source="cap"), calls, "\n".join(texts), error,
                          is_error=True, note="no result message: charged the call's cap")

    def run(self, call: AgentCall, workdir: Path) -> RunOutcome:
        async def bounded():
            return await asyncio.wait_for(self._session(call, workdir), call.timeout_s)

        try:
            return asyncio.run(bounded())
        except TimeoutError:
            return self.lost(call, "error_timeout", [], [], f"no result within {call.timeout_s}s")
