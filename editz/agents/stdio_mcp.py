"""A minimal MCP server over stdio: JSON-RPC 2.0, one JSON message per line, standard library only.

Why not the `mcp` package: editz ships as a standalone (Nuitka) binary with the core dependencies only, and the
runners must work from it. editz needs a fraction of MCP (stdio, the initialize handshake, tools/list,
tools/call, ping), while `mcp` 2.3.0 brings an HTTP stack (starlette, uvicorn, sse-starlette, httpx2,
python-multipart), OpenTelemetry, pyjwt[crypto] (cryptography) and jsonschema: ~20 packages to bundle for
nothing editz uses. `mcp` stays a dev dependency: the tests talk to this server with its client.

Protocol: the initialize handshake of revisions 2024-11-05 ... 2025-11-25 (the server answers the client's
revision when it knows it, else its newest); `notifications/*` are ignored; `ping` answers {}; any other
method (e.g. a 2026-era `server/discover` probe) gets -32601, on which those clients fall back to the
handshake. Tool errors are results with isError (as the MCP SDKs do), never protocol errors. Requests are
handled one at a time, in order; anything a handler prints goes to stderr so stdout stays protocol-only.
"""
import json
import os
import sys
import traceback
from collections.abc import Callable
from typing import BinaryIO

VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS = -32700, -32600, -32601, -32602


class Server:
    """list_tools() -> [{"name", "description", "inputSchema"}]; call_tool(name, args) -> (content, is_error)."""

    def __init__(self, name: str, list_tools: Callable[[], list[dict]],
                 call_tool: Callable[[str, dict], tuple[list[dict], bool]], version: str = "1.0.0"):
        self.name, self.version = name, version
        self.list_tools, self.call_tool = list_tools, call_tool
        self.protocol: str | None = None  # what initialize agreed on

    def handle(self, msg) -> dict | None:
        """One incoming message -> the response to write (None for notifications)."""
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            return _error(msg.get("id") if isinstance(msg, dict) else None, INVALID_REQUEST, "invalid request")
        if "id" not in msg:
            return None  # notifications/initialized, notifications/cancelled, ...
        mid, method, params = msg["id"], msg["method"], msg.get("params") or {}
        if not isinstance(params, dict):
            return _error(mid, INVALID_PARAMS, "params must be an object")
        if method == "initialize":
            asked = params.get("protocolVersion")
            self.protocol = asked if asked in VERSIONS else VERSIONS[-1]
            return _result(mid, {"protocolVersion": self.protocol, "capabilities": {"tools": {"listChanged": False}},
                                 "serverInfo": {"name": self.name, "version": self.version}})
        if method == "ping":
            return _result(mid, {})
        if method == "tools/list":
            return _result(mid, {"tools": self.list_tools()})
        if method == "tools/call":
            name, args = params.get("name"), params.get("arguments")
            args = {} if args is None else args
            if not isinstance(name, str) or not isinstance(args, dict):
                return _error(mid, INVALID_PARAMS, "tools/call needs a name and object arguments")
            try:
                content, is_error = self.call_tool(name, args)
            except Exception as e:  # a bug in editz: an error result, details on stderr
                traceback.print_exc(file=sys.stderr)
                content, is_error = [{"type": "text", "text": f"{name} failed ({type(e).__name__})"}], True
            return _result(mid, {"content": content, "isError": is_error})
        return _error(mid, METHOD_NOT_FOUND, f"method not found: {method}")


def _result(mid, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def _error(mid, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def serve(server: Server, stdin: BinaryIO | None = None, stdout: BinaryIO | None = None) -> None:
    """Read requests until stdin closes. stdout is taken over: Python's sys.stdout is pointed at stderr."""
    if stdout is None:
        stdout = os.fdopen(os.dup(sys.stdout.fileno()), "wb", buffering=0)
        sys.stdout = sys.stderr
    stdin = stdin if stdin is not None else sys.stdin.buffer
    for raw in stdin:
        if not raw.strip():
            continue
        try:
            msg = json.loads(raw)
        except ValueError:
            reply = _error(None, PARSE_ERROR, "parse error")
        else:
            reply = server.handle(msg)
        if reply is not None:
            stdout.write(json.dumps(reply, ensure_ascii=False).encode("utf-8") + b"\n")
            stdout.flush()
