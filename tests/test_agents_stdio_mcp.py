"""editz's own stdio MCP server (no dependencies, so it works from the standalone binary): the handshake, tool
calls, errors, and a real MCP client (the mcp SDK, a dev dependency) talking to it over stdio."""
import io
import json
import sys

import pytest

from editz.agents.stdio_mcp import VERSIONS, Server, serve


def server():
    tools = [{"name": "echo", "description": "echo", "inputSchema": {"type": "object"}}]

    def call(name, args):
        if name == "boom":
            raise RuntimeError("bug")
        if name != "echo":
            return [{"type": "text", "text": f"unknown tool {name}"}], True
        return [{"type": "text", "text": args.get("x", "")}], False

    return Server("editz", lambda: tools, call)


def rpc(s, method, params=None, mid=1):
    return s.handle({"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}})


def test_the_handshake_negotiates_a_known_revision():
    s = server()
    r = rpc(s, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "c"}})
    assert r["result"]["protocolVersion"] == "2025-06-18" and r["result"]["capabilities"] == {"tools": {"listChanged": False}}
    assert rpc(s, "initialize", {"protocolVersion": "2099-01-01"})["result"]["protocolVersion"] == VERSIONS[-1]
    assert s.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert rpc(s, "ping") == {"jsonrpc": "2.0", "id": 1, "result": {}}
    assert rpc(s, "server/discover")["error"]["code"] == -32601  # 2026-era probe: clients fall back


def test_tools_and_errors():
    s = server()
    assert rpc(s, "tools/list")["result"]["tools"][0]["name"] == "echo"
    assert rpc(s, "tools/call", {"name": "echo", "arguments": {"x": "hi"}})["result"] == {
        "content": [{"type": "text", "text": "hi"}], "isError": False}
    assert rpc(s, "tools/call", {"name": "nope", "arguments": {}})["result"]["isError"] is True
    bug = rpc(s, "tools/call", {"name": "boom", "arguments": {}})["result"]
    assert bug["isError"] and "RuntimeError" in bug["content"][0]["text"]
    assert rpc(s, "tools/call", {"name": "echo", "arguments": []})["error"]["code"] == -32602
    assert s.handle(["batch"])["error"]["code"] == -32600


def test_the_line_loop_keeps_stdout_clean():
    out = io.BytesIO()
    lines = [b'{"jsonrpc": "2.0", "id": 1, "method": "ping"}\n', b"\n", b"not json\n",
             b'{"jsonrpc": "2.0", "method": "notifications/cancelled"}\n',
             json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                         "params": {"name": "echo", "arguments": {"x": "é"}}}).encode() + b"\n"]
    serve(server(), io.BytesIO(b"".join(lines)), out)
    replies = [json.loads(x) for x in out.getvalue().splitlines()]
    assert [r.get("id") for r in replies] == [1, None, 2] and replies[1]["error"]["code"] == -32700
    assert replies[2]["result"]["content"][0]["text"] == "é"


def test_a_real_mcp_client_over_stdio(tmp_path):
    mcp = pytest.importorskip("mcp")
    import anyio

    script = tmp_path / "srv.py"
    script.write_text("import sys\nsys.path[:0] = %r\nfrom test_agents_stdio_mcp import server\n"
                      "from editz.agents.stdio_mcp import serve\nprint('stray print goes to stderr')\n"
                      "serve(server())\n" % [str(__import__("pathlib").Path(__file__).parent)])

    async def go(mode):
        params = mcp.StdioServerParameters(command=sys.executable, args=[str(script)])
        async with mcp.Client(params, mode=mode) as c:
            names = [t.name for t in (await c.list_tools()).tools]
            return names, await c.call_tool("echo", {"x": "ok"})

    for mode in ("auto", "legacy"):  # auto probes server/discover first, then falls back to the handshake
        names, r = anyio.run(go, mode)
        assert names == ["echo"] and r.content[0].text == "ok" and not r.is_error
