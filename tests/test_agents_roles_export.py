"""Dynamic roles exported to Claude Code and Codex (#109): definitions, MCP servers, --check drift, removal on
reject, the interactive MCP listing, and the headless `claude -p` fallback through the real `editz mcp-serve`."""
import json
import os
import tomllib
from pathlib import Path

import pytest

from editz.agents import defs, roles
from editz.agents.binding import Binding
from editz.agents.interactive import AwaitingAgent, InteractiveRunner
from editz.agents.runner import AgentCall
from editz.assetlib.models import Provenance
from editz.assetlib.roles import RoleSpec
from editz.assetlib.store import Library

PROMPT = "Write one note about night shots.\n"
SPEC = {"slug": "night-critic", "title": 'Night "Critic": v2', "what": "notes: what reads 'poorly' at night",
        "hook": "after-cameraman", "inputs": ["plan"], "tools": ["check_plan", "library_search"], "output": "notes",
        "model": "haiku"}


@pytest.fixture
def lib(tmp_path, monkeypatch) -> Library:
    monkeypatch.setenv("EDITZ_LIBRARY", str(tmp_path / "lib"))
    return Library(tmp_path / "lib")


def publish(lib, **kw):
    asset, report = roles.publish(lib, RoleSpec.model_validate({**SPEC, **kw}), PROMPT, Provenance(origin="user"))
    assert asset is not None, report
    return asset


def frontmatter(text: str) -> dict:
    head = text.split("---\n")[1]
    out = {}
    for line in head.strip().splitlines():
        k, _, v = line.partition(": ")
        out[k] = json.loads(v) if v.startswith('"') else v
    return out


def test_export_writes_the_role_with_exactly_its_tools(tmp_path, lib):
    publish(lib)
    files = defs.export(tmp_path / "ws")
    md = files[tmp_path / "ws/.claude/agents/editz-x-night-critic.md"]
    fm = frontmatter(md)
    assert fm["name"] == "editz-x-night-critic" and fm["model"] == "haiku"
    assert fm["tools"] == ", ".join(f"mcp__editz_x-night-critic__{n}" for n in
                                    ("get_task", "library_search", "check_plan", "submit_result"))
    assert fm["description"].startswith('editz\'s Night "Critic": v2: notes: what reads \'poorly\' at night.')
    assert PROMPT.strip() in md and "## Output contract (fixed by editz)" in md
    role = tomllib.loads(files[tmp_path / "ws/.codex/agents/editz-x-night-critic.toml"])
    assert role["name"] == "editz-x-night-critic" and PROMPT.strip() in role["developer_instructions"]
    server = json.loads(files[tmp_path / "ws/.mcp.json"])["mcpServers"]["editz_x-night-critic"]
    assert server["args"][-2:] == ["--agent", "x-night-critic"]
    assert len([p for p in files if p.parent.name == "agents"]) == 2 * (len(defs.AGENTS) + 1 + len(roles.SEEDS))


def test_check_reports_library_drift_and_reject_removes_the_role(tmp_path, lib, monkeypatch):
    from typer.testing import CliRunner

    from editz.cli import app

    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.chdir(ws)
    (ws / ".mcp.json").write_text(json.dumps({"mcpServers": {"mine": {"command": "x"},
                                                             "editz_x-old-role": {"command": "y"}}}))
    run = lambda *a: CliRunner().invoke(app, ["agents", "export-defs", *a])  # noqa: E731
    assert run().exit_code == 0 and run("--check").exit_code == 0
    asset = publish(lib)
    r = run("--check")
    assert r.exit_code == 1 and "editz-x-night-critic.md" in r.output  # a library change is drift
    assert run().exit_code == 0 and run("--check").exit_code == 0
    servers = json.loads((ws / ".mcp.json").read_text())["mcpServers"]
    assert "mine" in servers and "editz_x-night-critic" in servers and "editz_x-old-role" not in servers
    lib.review(asset.ref, "reject")
    r = run("--check")
    assert r.exit_code == 1 and "editz-x-night-critic.md" in r.output
    r = run()
    assert r.exit_code == 0 and "removed" in r.output
    assert not (ws / ".claude/agents/editz-x-night-critic.md").exists()
    assert not (ws / ".codex/agents/editz-x-night-critic.toml").exists()
    assert "editz_x-night-critic" not in json.loads((ws / ".mcp.json").read_text())["mcpServers"]
    assert run("--check").exit_code == 0


def test_the_interactive_server_lists_the_roles_own_tools(tmp_path, lib):
    from editz.agents.mcpserve import InteractiveTools

    publish(lib)
    specs = InteractiveTools("x-night-critic", tmp_path).specs()
    assert [s.name for s in specs] == ["get_task", "library_search", "check_plan", "submit_result"]
    assert set(specs[-1].input_schema["properties"]) == {"notes", "by_clip", "task_token"}
    with pytest.raises(SystemExit, match="not an offered library role"):
        InteractiveTools("x-nobody", tmp_path)


def test_the_codex_session_declares_offered_roles(tmp_path, lib, monkeypatch):
    from editz.cli_agents import codex_session_argv

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    publish(lib)
    a = codex_session_argv("codex")
    values = {a[i + 1].split("=", 1)[0]: tomllib.loads("v = " + a[i + 1].split("=", 1)[1])["v"]
              for i in range(len(a)) if a[i] == "-c"}
    assert values["mcp_servers.editz_x-night-critic.args"][-1] == "x-night-critic"
    role = Path(values["agents.editz-x-night-critic.config_file"])
    assert tomllib.loads(role.read_text())["name"] == "editz-x-night-critic"
    lib.review(next(a for a in lib.list(kind="role") if a.manifest.name == "night-critic").ref, "reject")
    codex_session_argv("codex")
    assert not role.exists()  # a rejected role's cached file is removed too


def call(agent="x-night-critic") -> AgentCall:
    return AgentCall(agent=agent, stage=agent, model="m", effort="low", max_turns=2, max_usd=0.1, timeout_s=30,
                     system="s", content=["<task>\nt\n</task>"], tools=[], key="k1",
                     binding=Binding("role_notes", {}), scope={"project": "p"})


class Recorder:
    def __init__(self):
        self.calls = []

    def run(self, c, workdir):
        self.calls.append(c.agent)
        return "ran headless"


@pytest.mark.parametrize("mode, claude, headless", [("headless", False, True), ("session", True, False),
                                                    ("auto", True, True), ("auto", False, False)])
def test_interactive_roles_fall_back_to_claude_p(tmp_path, monkeypatch, mode, claude, headless):
    import editz.agents.external as external

    monkeypatch.setattr(external, "find_cli", lambda name, which=None: "/bin/claude" if claude else None)
    rec = Recorder()
    runner = InteractiveRunner(tmp_path / "p", role_runner=lambda: rec, role_mode=mode)
    if headless:
        assert runner.run(call(), tmp_path / "w") == "ran headless" and rec.calls == ["x-night-critic"]
    else:
        with pytest.raises(AwaitingAgent) as e:
            runner.run(call(), tmp_path / "w")
        assert e.value.pending["subagent"] == "editz-x-night-critic"
        assert e.value.pending["mcp_server"] == "editz_x-night-critic" and rec.calls == []
    with pytest.raises(AwaitingAgent):  # built-in agents always wait for the session
        runner.run(call("director"), tmp_path / "w2")


@pytest.mark.skipif(not __import__("importlib").util.find_spec("mcp"), reason="needs the mcp test client extra")
def test_an_interactive_run_exports_the_role_and_runs_it_headless(tmp_path, monkeypatch, tmp_path_factory):
    """The role created for an interactive run is exported into the workspace at once, then runs through the
    claude-code runner (a fake `claude` on PATH that starts the real `editz mcp-serve --call` and plays its
    script); the scripted built-in agents stand in for the session."""
    import sys

    sys.path.insert(0, str(Path(__file__).parent))
    from agentfix import agents, context, copy_template, director_script, fake_engines, template
    from fakecli import install

    from editz.agents.checkpoints import ScriptedConsole
    from editz.agents.claudecode import ClaudeCodeRunner
    from editz.agents.orchestrator import Pipeline
    from editz.agents.runner import submit
    from editz.agents.select import RoutedRunner
    from editz.config import library_root
    from editz.status import read_status

    built = template(tmp_path_factory.mktemp("template"))
    project, cfg = copy_template(built, tmp_path / "w")
    monkeypatch.delenv("EDITZ_LIBRARY", raising=False)
    asset = publish(Library(library_root(cfg)))
    ws = tmp_path / "ws"
    (ws / ".claude").mkdir(parents=True)
    monkeypatch.chdir(ws)
    exe = install(tmp_path / "bin") / "claude"
    script = tmp_path / "script.json"
    script.write_text(json.dumps({"x-night-critic": [[
        {"tool": "library_search", "args": {"kind": "effect"}},
        {"tool": "submit_result", "args": {"notes": "headless note", "by_clip": {"b": "dark"}}}]]}))
    monkeypatch.setenv("FAKE_CLI_SCRIPT", str(script))
    monkeypatch.setenv("FAKE_CLI_LOG", str(tmp_path))
    monkeypatch.setenv("FAKE_CLI_MODE", "")
    base = director_script(project, cfg)

    def director(c):
        steps = base(c)
        return [*steps[:-1], *submit({"plans": [{**p, "roles": [asset.ref]} for p in steps[-1].args["plans"]]})]
    fake = agents(project, cfg, director=director)
    interactive = InteractiveRunner(project.root, role_runner=lambda: ClaudeCodeRunner(exe=str(exe)),
                                    role_mode="headless")
    names = {a: "fake" for a in defs.AGENTS} | {"roles": "interactive"}
    routed = RoutedRunner(names, lambda n: fake if n == "fake" else interactive)
    routed.name = None
    ctx = context(project, cfg, routed)
    assert Pipeline(ctx, ScriptedConsole([]), fake_engines(tmp_path / "w")).run() == [1]
    assert read_status(project.root, "x-night-critic", 1).status == "ok"
    saved = json.loads((project.root / "reels/1/roles/night-critic.json").read_text())
    assert saved["result"] == {"notes": "headless note", "by_clip": {"b": "dark"}}
    assert (ws / ".claude/agents/editz-x-night-critic.md").is_file()
    assert (ws / ".codex/agents/editz-x-night-critic.toml").is_file()
    assert "editz_x-night-critic" in json.loads((ws / ".mcp.json").read_text())["mcpServers"]
    log = [json.loads(x) for x in (tmp_path / "claude.jsonl").read_text().splitlines()]
    argv = log[-1]["argv"]
    assert argv[argv.index("--allowedTools") + 1] == ",".join(
        f"mcp__editz__{n}" for n in ("library_search", "check_plan", "submit_result"))
    assert argv[argv.index("--model") + 1] == "claude-haiku-5-5"
    usage = json.loads((ctx.run_dir / "usage.json").read_text())
    assert [c["runner"] for c in usage["calls"] if c["agent"] == "x-night-critic"] == ["claude-code"]
