"""Runner selection: --runner, [agents.<name>] runner, [agents] runner, and auto (claude-code, codex, sdk)."""
import json

import pytest

from editz.agents.runner import AgentFailed
from editz.agents.select import Probe, RoutedRunner, resolve
from editz.config import Config, load_config

LOGGED_IN = json.dumps({"loggedIn": True, "authMethod": "claude.ai", "email": "someone@example.com"})


def probe(claude=None, codex=None, key=False):
    """claude/codex: None (not installed), or the (exit code, output) of their status command."""
    outputs = {"claude": claude, "codex": codex}

    def run(argv):
        return outputs[argv[0].rsplit("/", 1)[-1]]

    return Probe(which=lambda n: f"/bin/{n}" if outputs.get(n) is not None else None, run=run,
                 environ={"ANTHROPIC_API_KEY": "sk"} if key else {})


def test_auto_prefers_claude_code_then_codex_then_the_sdk():
    cfg = Config()
    assert set(resolve(cfg, None, probe(claude=(0, LOGGED_IN), codex=(0, "Logged in using ChatGPT"))).values()) \
        == {"claude-code"}
    assert set(resolve(cfg, None, probe(claude=(1, '{"loggedIn": false}'), codex=(0, "Logged in using ChatGPT"),
                                        key=True)).values()) == {"codex"}
    assert set(resolve(cfg, None, probe(codex=(1, "Not logged in"), key=True)).values()) == {"sdk"}
    with pytest.raises(AgentFailed, match="claude-code: `claude` is not on PATH; codex: not logged in.*"
                                          "sdk: ANTHROPIC_API_KEY is not set"):
        resolve(cfg, None, probe(codex=(1, "Not logged in")))


def test_the_login_check_reads_status_without_printing_who():
    ok, why = probe(claude=(0, LOGGED_IN)).claude()
    assert ok and why == "logged in (claude.ai)" and "example.com" not in why


def test_per_agent_and_cli_overrides(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text('[agents]\nrunner = "codex"\n[agents.director]\nmodel = "claude-opus-5-5"\nrunner = "claude-code"\n'
                 '[agents.scout]\nmodel = "claude-sonnet-5-5"\ncodex_model = "gpt-6-luna"\n')
    cfg = load_config(p)
    names = resolve(cfg, None, probe())
    assert names["director"] == "claude-code" and names["scout"] == names["qa"] == "codex"
    assert cfg.agents.scout.codex_model == "gpt-6-luna" and cfg.agents.qa.codex_model is None
    assert set(resolve(cfg, "interactive", probe()).values()) == {"interactive"}  # the flag wins
    with pytest.raises(AgentFailed, match="--runner must be one of"):
        resolve(cfg, "gpt", probe())


def test_auto_is_never_interactive_and_routing_builds_each_runner_once():
    made = []
    routed = RoutedRunner({"scout": "codex", "qa": "codex", "director": "sdk"}, lambda n: made.append(n) or n)
    assert routed.runner_for("scout") == routed.runner_for("qa") == "codex" and made == ["codex"]
    assert routed.runner_for("director") == "sdk" and made == ["codex", "sdk"]
    with pytest.raises(Exception):
        Config.model_validate({"agents": {"runner": "manual"}})


def test_the_clis_are_found_on_path_or_in_the_usual_folders(tmp_path, monkeypatch):
    import os

    from editz.agents import external

    monkeypatch.setenv("HOME", str(tmp_path))
    assert external.find_cli("claude", which=lambda n: "/opt/x/claude") == "/opt/x/claude"  # PATH wins
    assert external.find_cli("claude", which=lambda n: None) is None
    exe = tmp_path / ".local" / "bin" / "claude"
    exe.parent.mkdir(parents=True)
    exe.write_text("#!/bin/sh\n")
    assert external.find_cli("claude", which=lambda n: None) is None  # not executable
    os.chmod(exe, 0o755)
    assert external.find_cli("claude", which=lambda n: None) == str(exe)


def test_the_mcp_server_starts_like_this_install(tmp_path, monkeypatch):
    import sys

    from editz.agents import external

    from editz import selfexe

    assert external.server_command(tmp_path) == (sys.executable, ["-m", "editz", "mcp-serve", "--call",
                                                                  str(tmp_path)])
    binary = tmp_path / "editz"
    binary.write_text("")
    monkeypatch.setattr(selfexe, "FROZEN", True)  # the standalone (Nuitka) binary: its own subcommand
    monkeypatch.setattr(sys, "argv", [str(binary), "run", "trip"])
    assert external.server_command(tmp_path) == (str(binary.resolve()), ["mcp-serve", "--call", str(tmp_path)])
    assert external.mcp_server_argv("--interactive", "--agent", "qa")[1:] == ["mcp-serve", "--interactive",
                                                                              "--agent", "qa"]
