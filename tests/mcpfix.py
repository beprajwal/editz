"""Runners and a client for tests that go through `editz mcp-serve` instead of the in-process tools.

Local(server) is an MCP client for editz's stdio_mcp.Server in this process: each call is a JSON-RPC message
(JSON round-tripped) to Server.handle, and results come back as the mcp SDK's own types (mcp is a dev
dependency), so tests read them like any MCP client would. LoopbackRunner plays FakeRunner scripts, but every
step is an MCP tool call to the server `editz mcp-serve --call <dir>` would run, and the submissions are
replayed into the orchestrator exactly as the claude-code and codex runners do. CaptureRunner only writes the
call folder and stops, so a test can serve it however it likes. Interop with a real MCP client over stdio is
tested separately (test_agents_mcpserve.py)."""
from pathlib import Path

import json

import anyio
from mcp.types import CallToolResult, ListToolsResult

from editz.agents.external import finish_session, prepare
from editz.agents.mcpserve import CallTools, build_server
from editz.agents.runner import AgentCall, CallUsage, FakeRunner, RunOutcome


class Captured(Exception):
    def __init__(self, call: AgentCall, workdir: Path):
        super().__init__(workdir)
        self.call, self.workdir = call, workdir


class CaptureRunner:
    def run(self, call: AgentCall, workdir: Path) -> RunOutcome:
        prepare(call, workdir)
        raise Captured(call, workdir)


def capture(fn) -> Captured:
    """Run a stage function whose context uses CaptureRunner; returns its first call."""
    try:
        fn()
    except Captured as c:
        return c
    raise AssertionError("the stage made no agent call")


class Local:
    """`async with Local(server) as c`: initialize, then c.list_tools() / c.call_tool(name, args)."""

    def __init__(self, server):
        self.server, self.n = server, 0

    def _rpc(self, method: str, params: dict) -> dict:
        self.n += 1
        reply = self.server.handle(json.loads(json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method,
                                                          "params": params})))
        reply = json.loads(json.dumps(reply))
        assert "error" not in reply, reply
        return reply["result"]

    async def __aenter__(self):
        self._rpc("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                 "clientInfo": {"name": "tests", "version": "0"}})
        return self

    async def __aexit__(self, *exc):
        return False

    async def list_tools(self) -> ListToolsResult:
        return ListToolsResult.model_validate(self._rpc("tools/list", {}))

    async def call_tool(self, name: str, args: dict) -> CallToolResult:
        return CallToolResult.model_validate(self._rpc("tools/call", {"name": name, "arguments": args}))


async def play(workdir: Path, steps) -> list:
    async with Local(build_server(CallTools(workdir))) as client:
        return [await client.call_tool(s.tool, s.args) for s in steps]


class LoopbackRunner(FakeRunner):
    def run(self, call: AgentCall, workdir: Path) -> RunOutcome:
        self.calls.append(call)
        queue = self.scripts.get(call.agent)
        if not queue:
            raise AssertionError(f"LoopbackRunner has no script left for {call.agent}")
        script = queue.pop(0) if len(queue) > 1 else queue[0]
        steps = script(call) if callable(script) else script
        prepare(call, workdir)
        self.results.append(anyio.run(play, workdir, steps))
        names = finish_session(call, workdir)
        return RunOutcome("success", CallUsage(cost_usd=self.cost_usd, input_tokens=1000, output_tokens=100,
                                               turns=len(steps) + 1), names, runner="loopback")
