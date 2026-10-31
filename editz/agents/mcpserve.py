"""`editz mcp-serve`: a stdio MCP server (editz/agents/stdio_mcp.py, no extra needed) with one agent call's
tools.

Two modes:
- `--call <dir>`: one session of one call (the claude-code and codex runners start it through their MCP
  config). Lists exactly the call's tools, submit_result included, with their strict input schemas.
- `--interactive --agent <name>` (registered in the repo's .mcp.json): serves whatever task the interactive
  runner left waiting for that agent (editz/agents/interactive.py). It lists `get_task`, every tool the agent
  can have and submit_result up front; a call is checked against the waiting task's own tool list.

Every result goes through wire.tool_blocks (text inside an escaped <untrusted_data> block, labelled images).
Calls are handled one at a time, in order (ServedCall also holds a file lock per call folder).
"""
import argparse
import sys
from pathlib import Path

from editz.agents.runner import SUBMIT, ImageBlock, ToolResult, ToolSpec, tool_schema
from editz.agents.stdio_mcp import Server
from editz.agents.stdio_mcp import serve as serve_stdio
from editz.agents.wire import b64, tool_blocks

SERVER = "editz"
PAGE_IMAGES = 6  # get_task returns the task's images in pages of this many


class Tools:
    """What a server offers: a fixed tool list and a dispatcher."""

    def specs(self) -> list[ToolSpec]:
        raise NotImplementedError

    def call(self, name: str, args: dict) -> tuple[list[dict], bool]:
        raise NotImplementedError


class CallTools(Tools):
    """--call <dir>: one session of one call."""

    def __init__(self, workdir: Path):
        from editz.agents.served import ServedCall

        self.served = ServedCall(workdir)

    def specs(self) -> list[ToolSpec]:
        return self.served.specs()

    def call(self, name: str, args: dict) -> tuple[list[dict], bool]:
        result = self.served.call(name, args)
        return tool_blocks(result), result.is_error


def build_server(tools: Tools, name: str = SERVER) -> Server:
    listed = [{"name": t.name, "description": t.description, "inputSchema": t.input_schema} for t in tools.specs()]
    return Server(name, lambda: listed, tools.call)


def serve(tools: Tools, name: str = SERVER) -> None:
    serve_stdio(build_server(tools, name))


# ---- interactive ------------------------------------------------------------------------------------------


def submit_spec(agent: str) -> ToolSpec:
    """submit_result for an agent, before any task exists: the output model of its one kind, or (Colorist: base
    and look passes) an object with both models' fields; the task's own model validates it either way."""
    from editz.agents.binding import kinds_of

    outputs = [k.output for k in kinds_of(agent)]
    if len(outputs) == 1:
        schema = tool_schema(outputs[0])
    else:
        props: dict = {}
        for m in outputs:
            props.update(tool_schema(m)["properties"])
        schema = {"type": "object", "properties": props, "additionalProperties": False}
    return ToolSpec(SUBMIT, "Submit your whole result for the current task (its shape is given by get_task).",
                    schema, lambda _a: ToolResult("no task", is_error=True))


def role_listing(agent: str) -> tuple[list[str], ToolSpec]:
    """A library role's tool names and submit_result (its contract's schema), from the configured library."""
    from editz.agents.defs import library_roles
    from editz.agents.roles import CONTRACTS, tool_names
    from editz.cli import _load_config

    role = library_roles(_load_config()[0]).get(agent)
    if role is None:
        raise SystemExit(f"editz mcp-serve: {agent!r} is not an offered library role")
    return tool_names(role.spec), ToolSpec(
        SUBMIT, "Submit your whole result for the current task (its shape is given by get_task).",
        tool_schema(CONTRACTS[role.spec.output]), lambda _a: ToolResult("no task", is_error=True))


GET_TASK = ToolSpec(
    "get_task", "The editz task waiting for you: its task_token, what to decide, its data, and its images (in "
    "pages). Call it first; call it again with page=1, 2, ... until it says there are no more images. Give "
    "`project` when tasks wait in several projects.",
    {"type": "object", "properties": {"page": {"type": "integer", "minimum": 0, "maximum": 50},
                                      "include_instructions": {"type": "boolean"},
                                      "project": {"type": "string", "maxLength": 200}},
     "additionalProperties": False}, lambda _a: ToolResult("no task", is_error=True))
TOKEN = {"type": "string", "maxLength": 400, "description": "the task_token get_task returned"}


def with_token(spec: ToolSpec) -> ToolSpec:
    """The tool's schema plus a required task_token (stripped before the tool's own strict validation)."""
    schema = dict(spec.input_schema)
    schema["properties"] = {**schema.get("properties", {}), "task_token": TOKEN}
    schema["required"] = [*schema.get("required", []), "task_token"]
    return ToolSpec(spec.name, spec.description + " Pass the task_token from get_task.", schema, spec.handler)


class InteractiveTools(Tools):
    """--interactive --agent <name>: the task the interactive runner is waiting on for this agent."""

    def __init__(self, agent: str, projects: Path):
        from editz.agents.binding import kinds_of
        from editz.agents.tools import static_spec

        kinds = kinds_of(agent)
        if not kinds:
            raise SystemExit(f"editz mcp-serve: no agent named {agent!r}")
        self.agent, self.projects = agent, projects
        if agent.startswith("x-"):  # a dynamic role: exactly its manifest's tools and its output contract
            names, submit = role_listing(agent)
        else:
            names, submit = list(dict.fromkeys(n for k in kinds for n in k.tools)), submit_spec(agent)
        self._specs = [GET_TASK, *[with_token(static_spec(n)) for n in names], with_token(submit)]
        self._served: dict[str, object] = {}

    def specs(self) -> list[ToolSpec]:
        return list(self._specs)

    def _served_for(self, pending: dict):
        from editz.agents.pending import task_token
        from editz.agents.served import ServedCall

        token = task_token(pending)
        if token not in self._served:
            self._served = {token: ServedCall(Path(pending["dir"]))}
        return self._served[token]

    def call(self, name: str, args: dict) -> tuple[list[dict], bool]:
        """get_task picks the waiting task (failing when it is ambiguous) and returns its task_token; every other
        call must carry that token and is bound to exactly that task: if the task changed, it fails closed."""
        from editz.agents.pending import find_pending, pending_for_token, task_token

        def fail(text: str):
            return tool_blocks(ToolResult(text, is_error=True)), True

        if name == "get_task":
            waiting = find_pending(self.projects, self.agent)
            if args.get("project"):
                waiting = [p for p in waiting if p.get("project") == args["project"]]
            if not waiting:
                return fail(f"no editz task is waiting for the {self.agent}: run `editz run <project> --runner "
                            "interactive` first")
            if len(waiting) > 1:
                return fail(f"tasks for the {self.agent} wait in several projects "
                            f"({', '.join(p['project'] for p in waiting)}): call get_task with project")
            pending = waiting[0]
            served = self._served_for(pending)
            return task_blocks(served.cf, pending, int(args.get("page", 0)), bool(args.get("include_instructions")),
                               task_token(pending)), False
        args = dict(args)
        token = args.pop("task_token", None)
        if not isinstance(token, str):
            return fail("call get_task first and pass its task_token to every other tool call")
        pending = pending_for_token(self.projects, self.agent, token)
        if pending is None:
            return fail("this task_token no longer names the waiting task (it changed or was finished): call "
                        "get_task again and start over")
        result = self._served_for(pending).call(name, args)
        return tool_blocks(result), result.is_error


def task_blocks(cf, pending: dict, page: int, instructions: bool, token: str = "") -> list[dict]:
    """The task as MCP content. Page 0: the header, (optionally) the system prompt, the prompt's text with a
    placeholder per image, then the first images; later pages: more images. The prompt's own data blocks are
    already escaped <untrusted_data>, so the text is passed as is."""
    blocks = cf.blocks()
    images = [b for b in blocks if isinstance(b, ImageBlock)]
    pages = max(1, -(-len(images) // PAGE_IMAGES))
    out: list[dict] = []
    if page == 0:
        head = (f"editz task for the {cf.agent}: project {Path(cf.scope['project']).name}, stage {cf.stage}"
                + (f", reel {cf.reel}" if cf.reel else "") + f", attempt {cf.session}.\n"
                f"task_token: {token} (pass it to every other tool call, submit_result included)\n"
                f"Tools for this task: {', '.join(cf.tools)}. Images: {len(images)} in {pages} page(s) of get_task. "
                "Finish by calling submit_result with your whole result.")
        out.append({"type": "text", "text": head})
        if instructions:
            out.append({"type": "text", "text": "<instructions>\n" + cf.system.strip() + "\n</instructions>"})
        text = []
        for b in blocks:
            text.append(f"[image: {b.label}]" if isinstance(b, ImageBlock) else b)
        out.append({"type": "text", "text": "\n".join(text)})
    for img in images[page * PAGE_IMAGES:(page + 1) * PAGE_IMAGES]:
        out.append({"type": "text", "text": f"Image: {img.label}"})
        out.append({"type": "image", "data": b64(img.path), "mimeType": img.media_type})
    more = page + 1 < pages
    out.append({"type": "text", "text": f"(images page {page + 1} of {pages}"
                + (f"; call get_task with page={page + 1} for more)" if more else "; no more images)")})
    return out


SELFTEST_TIMEOUT_S = 30


def selftest(prefix: list[str] | None = None) -> dict:
    """`editz mcp-serve --selftest` (CI runs it against the standalone binary; `editz agents check` runs it too).

    Contract: for each agent (scout, director, colorist, cameraman, qa) start `<editz> mcp-serve --interactive
    --agent <agent> --projects <empty temp dir>` as a subprocess (<editz> = selfexe.editz_argv(), or `prefix`)
    and send, one JSON-RPC message per line on its stdin: initialize (protocolVersion 2025-11-25),
    notifications/initialized, tools/list, tools/call get_task {}; then close stdin. Pass when, within
    SELFTEST_TIMEOUT_S per agent: the process exits 0, initialize answers a protocol version, tools/list is
    exactly get_task + the agent's tools + submit_result (each with an object inputSchema), and get_task is an
    isError result saying no task is waiting. Returns {"ok": true, "protocolVersion": ..., "agents": {agent:
    [tool names]}} or {"ok": false, "agent": ..., "error": ...}. No network, no model, no project."""
    import json
    import subprocess
    import tempfile

    from editz.agents.binding import AGENTS
    from editz.selfexe import editz_argv

    prefix = prefix or editz_argv()
    out: dict = {"ok": True, "agents": {}}
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "selftest"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "get_task", "arguments": {}}}]
    with tempfile.TemporaryDirectory() as empty:
        for agent in AGENTS:
            cmd = [*prefix, "mcp-serve", "--interactive", "--agent", agent, "--projects", empty]
            try:
                p = subprocess.run(cmd, input="".join(json.dumps(m) + "\n" for m in msgs), capture_output=True,
                                   text=True, timeout=SELFTEST_TIMEOUT_S)
                replies = {r.get("id"): r for r in map(json.loads, p.stdout.splitlines())}
                listed = replies[2]["result"]["tools"]
                names = [t["name"] for t in listed]
                problems = []
                if p.returncode != 0:
                    problems.append(f"exit {p.returncode}: {p.stderr.strip()[-300:]}")
                want = [t.name for t in InteractiveTools(agent, Path(empty)).specs()]
                if names != want or any(t["inputSchema"].get("type") != "object" for t in listed):
                    problems.append(f"tools {names}, want {want}")
                task = replies[3]["result"]
                if not task["isError"] or "no editz task is waiting" not in task["content"][0]["text"]:
                    problems.append(f"get_task answered {task}")
                out["protocolVersion"] = replies[1]["result"]["protocolVersion"]
            except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError) as e:
                problems = [f"{type(e).__name__}: {e}"]
            if problems:
                return {"ok": False, "agent": agent, "error": "; ".join(problems)}
            out["agents"][agent] = names
    return out


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="editz mcp-serve")
    ap.add_argument("--call", type=Path, help="a call folder written by the claude-code or codex runner")
    ap.add_argument("--interactive", action="store_true")
    ap.add_argument("--agent", help="with --interactive: scout, director, colorist, cameraman or qa")
    ap.add_argument("--projects", type=Path, help="with --interactive: the projects folder (default: config)")
    ap.add_argument("--selftest", action="store_true", help="start each agent's server and check it; exit 0/1")
    a = ap.parse_args(argv)
    if a.selftest:
        import json

        result = selftest()
        print(json.dumps(result))
        raise SystemExit(0 if result["ok"] else 1)
    if a.interactive:
        if not a.agent:
            ap.error("--interactive needs --agent")
        projects = a.projects
        if projects is None:
            from editz.config import load_config, projects_root

            projects = projects_root(load_config())
        serve(InteractiveTools(a.agent, projects), f"{SERVER}_{a.agent}")
    elif a.call:
        serve(CallTools(a.call))
    else:
        ap.error("give --call <dir> or --interactive --agent <name>")


if __name__ == "__main__":
    main(sys.argv[1:])
