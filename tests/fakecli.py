"""Stand-ins for the `claude` and `codex` CLIs, installed on PATH by tests (install()).

They parse the flags the runners pass, start the editz MCP server from the config they were given (exactly as
the real CLIs do: a stdio subprocess), play a scripted list of tool calls through it, and print the real
CLIs' event formats, built from the samples recorded from Claude Code 2.1.302 and Codex 0.162.1 in
tests/fixtures/cli/ (scrubbed). Environment:
- FAKE_CLI_SCRIPT: a JSON file {stage: [[{"tool", "args"}, ...] per session, ...]} (the last session's list
  repeats);
- FAKE_CLI_LOG: a folder; each run appends {"argv", "stdin", "env"} to <cli>.jsonl there;
- FAKE_CLI_MODE: "" (play the script), "hang" (stop after the init message and sleep), "extra-tool" (claude:
  report a Bash tool in the init message), "big" (claude: the first model turn reports 2M input tokens, then
  the CLI waits without running the tool, so the supervisor must stop it), "late-big" (claude: the tool runs,
  then a turn reports 2M tokens),
  "shell" (codex: report a command_execution item), "fail" (exit 1 with a login error on stderr).
"""
import json
import os
import sys
import time
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures" / "cli"
SECRET_KEYS = ("ANTHROPIC_API_KEY",)


def install(bin_dir: Path) -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    for name in ("claude", "codex"):
        exe = bin_dir / name
        exe.write_text(f"#!{sys.executable}\nimport sys\nsys.path.insert(0, {str(Path(__file__).parent)!r})\n"
                       f"import fakecli\nfakecli.main_{name}(sys.argv[1:])\n")
        exe.chmod(0o755)
    return bin_dir


def _sample(name: str) -> list[dict]:
    return [json.loads(x) for x in (FIXTURES / name).read_text().splitlines() if x.strip()]


def _log(cli: str, argv: list[str], stdin: str) -> None:
    folder = os.environ.get("FAKE_CLI_LOG")
    if folder:
        env = {k: os.environ[k] for k in os.environ if k.startswith(("CLAUDE_CODE_", "ENABLE_TOOL_SEARCH"))}
        env.update({k: "<set>" for k in SECRET_KEYS if k in os.environ})
        with (Path(folder) / f"{cli}.jsonl").open("a") as f:
            f.write(json.dumps({"argv": argv, "stdin": stdin, "env": env}) + "\n")


def _steps(call_dir: Path) -> list[dict]:
    cf = json.loads((call_dir / "call.json").read_text())
    script = json.loads(Path(os.environ["FAKE_CLI_SCRIPT"]).read_text()).get(cf["stage"], [[]])
    return script[min(cf["session"], len(script)) - 1]


def _emit(msg: dict) -> None:
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()


async def _play(command: str, args: list[str], env: dict, steps: list[dict], on_step) -> list[str]:
    from mcp import Client, StdioServerParameters

    async with Client(StdioServerParameters(command=command, args=args, env=env)) as client:
        names = [t.name for t in (await client.list_tools()).tools]
        on_step("tools", names, None)
        for step in steps:
            on_step("pre", step, None)  # the model's turn (with its usage) comes before the tool runs
            r = await client.call_tool(step["tool"], step["args"])
            on_step("call", step, r)
    return names


def _blocks(result) -> list[dict]:
    out = []
    for b in result.content:
        out.append({"type": "text", "text": b.text} if b.type == "text" else
                   {"type": "image", "source": {"type": "base64", "media_type": b.mime_type, "data": b.data[:16]}})
    return out


# ---- claude -----------------------------------------------------------------------------------------------


def main_claude(argv: list[str]) -> None:
    import anyio

    stdin = sys.stdin.read()
    _log("claude", argv, stdin)
    mode = os.environ.get("FAKE_CLI_MODE", "")
    if mode == "fail":
        sys.stderr.write("Not logged in · Please run /login\n")
        sys.exit(1)
    opt = lambda flag: argv[argv.index(flag) + 1]  # noqa: E731
    server = json.loads(Path(opt("--mcp-config")).read_text())["mcpServers"]["editz"]
    call_dir = Path(server["args"][-1])
    sample = _sample("claude-stream.jsonl")
    init = next(m for m in sample if m.get("subtype") == "init")
    result = next(m for m in sample if m.get("type") == "result")
    turns = {"n": 1}

    def emit_init(names):
        tools = [f"mcp__editz__{n}" for n in names] + (["Bash"] if mode == "extra-tool" else [])
        _emit({**init, "tools": tools, "model": opt("--model"), "permissionMode": opt("--permission-mode")})

    if mode == "hang":  # a session that never answers
        emit_init(json.loads((call_dir / "call.json").read_text())["tools"])
        time.sleep(3600)

    def on_step(kind, step, r):
        if kind == "tools":
            emit_init(step)
            return
        def turn(tokens: int, content: list) -> None:
            turns["n"] += 1
            usage = {"input_tokens": tokens, "output_tokens": 30, "cache_read_input_tokens": 0,
                     "cache_creation_input_tokens": 0}
            _emit({"type": "assistant", "message": {"id": f"msg_{turns['n']}", "role": "assistant", "usage": usage,
                                                    "content": content}})

        if kind == "call":
            _emit({"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "toolu_x", "content": _blocks(r), "is_error": r.is_error}]}})
            if mode == "late-big":
                turn(2_000_000, [{"type": "text", "text": "thinking it over"}])
            return
        turn(2_000_000 if mode == "big" else 300,
             [{"type": "tool_use", "id": "toolu_x", "name": f"mcp__editz__{step['tool']}", "input": step["args"]}])
        if mode == "big":
            time.sleep(3600)  # the supervisor stops us at the token cap: this tool call never runs

    anyio.run(_play, server["command"], server["args"], server.get("env"), _steps(call_dir), on_step)
    _emit({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "done"}]}})
    _emit({**result, "num_turns": turns["n"], "total_cost_usd": 0.01, "result": "done",
           "usage": {**result["usage"], "input_tokens": 1000, "output_tokens": 100}})


# ---- codex ------------------------------------------------------------------------------------------------


def _toml_value(text: str):
    import tomllib

    return tomllib.loads(f"v = {text}")["v"]


def main_codex(argv: list[str]) -> None:
    import anyio

    assert argv[0] == "exec", argv
    stdin = sys.stdin.read()
    _log("codex", argv, stdin)
    mode = os.environ.get("FAKE_CLI_MODE", "")
    if mode == "fail":
        sys.stderr.write("Error: not logged in. Run `codex login`.\n")
        sys.exit(1)
    cfg = {}
    for i, a in enumerate(argv):
        if a == "-c":
            key, _, value = argv[i + 1].partition("=")
            cfg[key] = _toml_value(value)
    assert cfg["approval_policy"] == "never" and cfg["mcp_servers.editz.default_tools_approval_mode"] == "approve"
    command, args = cfg["mcp_servers.editz.command"], cfg["mcp_servers.editz.args"]
    call_dir = Path(args[-1])
    sample = _sample("codex-exec.jsonl")
    _emit(sample[0])  # thread.started
    _emit({"type": "turn.started"})
    n = {"i": 0}

    if mode == "hang":
        time.sleep(3600)

    def on_step(kind, step, r):
        if kind == "tools":
            if mode == "shell":
                _emit({"type": "item.completed", "item": {"id": "item_x", "type": "command_execution",
                                                          "command": "ls", "status": "completed"}})
            return
        item = {"id": f"item_{n['i']}", "type": "mcp_tool_call", "server": "editz", "tool": step["tool"],
                "arguments": step["args"], "result": None, "error": None, "status": "in_progress"}
        if kind == "pre":
            n["i"] += 1
            item["id"] = f"item_{n['i']}"
            _emit({"type": "item.started", "item": item})
            return
        done = {**item, "status": "failed" if r.is_error else "completed",
                "result": {"content": _blocks(r), "structured_content": None}}
        _emit({"type": "item.completed", "item": done})

    anyio.run(_play, command, args, cfg.get("mcp_servers.editz.env"), _steps(call_dir), on_step)
    _emit({"type": "item.completed", "item": {"id": "item_z", "type": "agent_message", "text": "done"}})
    _emit({"type": "turn.completed", "usage": {"input_tokens": 5000, "cached_input_tokens": 4000,
                                               "cache_write_input_tokens": 0, "output_tokens": 200,
                                               "reasoning_output_tokens": 50}})
    last = argv[argv.index("-o") + 1]
    Path(last).write_text("done")


def pipeline_script(project, cfg) -> dict:
    """agentfix's scripted agents as static FAKE_CLI_SCRIPT steps for a one-reel run."""
    from types import SimpleNamespace

    from agentfix import TRACK_ID, colorist_script, director_plan, qa_pass, scout_script

    def steps(xs):
        return [{"tool": s.tool, "args": s.args} for s in xs]

    plan = director_plan(project, cfg, 1, "WATCH THIS 1")
    camera = [{"tool": "stitched_view", "args": {"clip": "a", "t": 4.0, "yaw": 0.0, "pitch": 0.0, "fov": 80.0}},
              {"tool": "submit_result", "args": {"clips": [
                  {"clip": c, "keyframes": [{"t": t, "yaw": 0.0, "pitch": 0.0, "fov": 80.0}], "smoothing_s": 0.0,
                   "subjects": [1], "reason": "hold"} for c, t in zip("abc", (4.0, 6.5, 9.0))]}}]
    return {"scout": [steps(scout_script(project)(None))],
            "director": [[{"tool": "beats", "args": {"track": TRACK_ID, "from_s": 0.0, "to_s": 20.0}},
                          {"tool": "check_plan", "args": plan}, {"tool": "submit_result", "args": {"plans": [plan]}}]],
            "colorist-base": [steps(colorist_script()(SimpleNamespace(stage="colorist-base")))],
            "colorist-look": [steps(colorist_script()(SimpleNamespace(stage="colorist-look")))],
            "asset-review": [[{"tool": "submit_result", "args": {
                "passed": True, "reason": "The look matches its description.", "near_copy": None}}]],
            "cameraman": [camera], "qa": [steps(qa_pass())]}
