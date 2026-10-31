"""The files that let a Claude Code or Codex session run editz's agents: .mcp.json, .claude/agents/editz-*.md,
the editz-reel skill, AGENTS.md and `editz agents codex`'s command line agree with the interactive servers."""
import json
import sys
import tomllib
from pathlib import Path

import pytest

pytest.importorskip("mcp")

import anyio  # noqa: E402
from mcp import Client, StdioServerParameters  # noqa: E402

from editz.agents.mcpserve import InteractiveTools  # noqa: E402
from editz.agents.select import AGENTS  # noqa: E402
from editz.cli_agents import codex_session_argv  # noqa: E402

REPO = Path(__file__).resolve().parent.parent


def frontmatter(path: Path) -> dict:
    head = path.read_text().split("---\n")[1]
    return dict(line.split(": ", 1) for line in head.strip().splitlines())


def test_mcp_json_starts_one_interactive_server_per_agent():
    servers = json.loads((REPO / ".mcp.json").read_text())["mcpServers"]
    assert sorted(servers) == sorted(f"editz_{a}" for a in AGENTS)
    for a in AGENTS:
        s = servers[f"editz_{a}"]
        assert s["command"] == "uv" and s["args"] == ["run", "--quiet", "editz", "mcp-serve",
                                                      "--interactive", "--agent", a]


def test_the_agent_definitions_are_generated_and_current():
    from editz.agents.defs import export, stale

    assert stale(REPO) == []  # else: uv run editz agents export-defs
    assert sorted(p.relative_to(REPO).as_posix() for p in export(REPO)) == sorted(
        [".mcp.json", "AGENTS.md", ".claude/skills/editz-reel/SKILL.md"]
        + [f".claude/agents/editz-{a}.md" for a in AGENTS]
        + [f".codex/agents/editz-{a}.toml" for a in AGENTS])


@pytest.mark.parametrize("agent", AGENTS)
def test_each_subagent_gets_exactly_its_servers_tools(agent, tmp_path: Path):
    from editz.agents.defs import instructions

    fm = frontmatter(REPO / ".claude" / "agents" / f"editz-{agent}.md")
    assert fm["name"] == f"editz-{agent}" and fm["model"] in ("opus", "sonnet")
    tools = [t.strip() for t in fm["tools"].split(",")]
    served = [t.name for t in InteractiveTools(agent, tmp_path).specs()]
    assert tools == [f"mcp__editz_{agent}__{n}" for n in served]
    body = (REPO / ".claude" / "agents" / f"editz-{agent}.md").read_text()
    assert body.endswith(instructions(agent)) and "<untrusted_data>" in body


@pytest.mark.parametrize("agent", AGENTS)
def test_each_codex_role_file(agent):
    from editz.agents.defs import instructions

    role = tomllib.loads((REPO / ".codex" / "agents" / f"editz-{agent}.toml").read_text())
    assert set(role) == {"name", "description", "developer_instructions"} and role["name"] == f"editz-{agent}"
    assert role["developer_instructions"].endswith(instructions(agent))
    assert f"`editz_{agent}`" in role["developer_instructions"]


def test_the_skill_and_agents_md():
    fm = frontmatter(REPO / "editz" / "agents" / "session" / "SKILL.md")
    assert fm["name"] == "editz-reel" and "--runner interactive" in fm["description"]
    skill = (REPO / "editz" / "agents" / "session" / "SKILL.md").read_text()
    for a in AGENTS:
        assert f"editz-{a}" in skill
    assert "**10**" in skill and "**11**" in skill and "editz checkpoint" in skill
    agents_md = (REPO / "editz" / "agents" / "session" / "AGENTS.md").read_text()
    assert "uv run editz agents codex" in agents_md and "include_instructions" in agents_md
    assert "agent type `editz-<agent>`" in agents_md and ".codex/agents/editz-<agent>.toml" in agents_md


def test_the_codex_session_command_line_is_valid_toml(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    a = codex_session_argv("codex")
    values = {a[i + 1].split("=", 1)[0]: tomllib.loads("v = " + a[i + 1].split("=", 1)[1])["v"]
              for i in range(len(a)) if a[i] == "-c"}
    assert values["mcp_servers.editz_director.args"] == ["-m", "editz", "mcp-serve", "--interactive", "--agent",
                                                         "director"]
    assert values["mcp_servers.editz_qa.default_tools_approval_mode"] == "approve"
    assert len([k for k in values if k.endswith(".command")]) == len(AGENTS)
    role = Path(values["agents.editz-director.config_file"])
    assert role == tmp_path / "cache/editz/codex-agents/editz-director.toml"  # materialized, not in the package
    assert role.read_text() == (REPO / ".codex/agents/editz-director.toml").read_text()
    assert values["agents.editz-qa.description"].startswith("editz qa: ")


def test_the_interactive_server_over_stdio(tmp_path: Path):
    async def go():
        params = StdioServerParameters(command=sys.executable, args=[
            "-m", "editz", "mcp-serve", "--interactive", "--agent", "cameraman", "--projects", str(tmp_path)])
        async with Client(params) as c:
            names = [t.name for t in (await c.list_tools()).tools]
            return names, await c.call_tool("get_task", {})

    names, r = anyio.run(go)
    assert names == ["get_task", "stitched_view", "track_query", "check_camera", "submit_result"]
    assert r.is_error and "no editz task is waiting for the cameraman" in r.content[0].text
