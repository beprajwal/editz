"""The claude-code runner against a fake `claude` that speaks Claude Code 2.1.302's stream-json and runs the real
`editz mcp-serve` from the MCP config it is given (no network, no login)."""
import json
from pathlib import Path

import pytest

pytest.importorskip("mcp")

from agentfix import context, copy_template, scout_script, template  # noqa: E402
from fakecli import FIXTURES, install  # noqa: E402
from media import needs_ffmpeg  # noqa: E402

from editz.agents import claudecode, scout  # noqa: E402
from editz.agents.runner import AgentCall, AgentFailed, ToolResult, ToolSpec  # noqa: E402
from editz.candidates import load_candidates  # noqa: E402

pytestmark = needs_ffmpeg


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Path:
    return template(tmp_path_factory.mktemp("template"))


@pytest.fixture
def fake(tmp_path: Path, monkeypatch):
    bin_dir = install(tmp_path / "bin")
    log = tmp_path / "log"
    log.mkdir()
    monkeypatch.setenv("FAKE_CLI_LOG", str(log))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-reach-claude")

    def script(stages: dict, mode: str = "") -> Path:
        p = tmp_path / "script.json"
        p.write_text(json.dumps({k: [[{"tool": s.tool, "args": s.args} for s in steps] for steps in v]
                                 for k, v in stages.items()}))
        monkeypatch.setenv("FAKE_CLI_SCRIPT", str(p))
        monkeypatch.setenv("FAKE_CLI_MODE", mode)
        return log / "claude.jsonl"

    return str(bin_dir / "claude"), script


def _call(names: list[str]) -> AgentCall:
    tools = [ToolSpec(n, n, {"type": "object"}, lambda a: ToolResult()) for n in names]
    return AgentCall("scout", "scout", "claude-sonnet-5-5", "low", 3, 0.5, 60, "SYS", ["<task>t</task>"], tools)


def test_the_command_line_locks_the_session_down(tmp_path: Path):
    call = _call(["beats", "submit_result"])
    a = claudecode.argv(call, tmp_path, "claude")
    value = lambda flag: a[a.index(flag) + 1]  # noqa: E731
    assert value("--tools") == "" and value("--setting-sources") == "" and value("--permission-mode") == "dontAsk"
    assert value("--allowedTools") == "mcp__editz__beats,mcp__editz__submit_result"
    assert value("--input-format") == value("--output-format") == "stream-json" and "--verbose" in a
    assert {"--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence"} <= set(a)
    assert (value("--model"), value("--effort"), value("--max-turns"), value("--max-budget-usd")) == \
        ("claude-sonnet-5-5", "low", "3", "0.5000")
    assert "--bare" not in a  # it would force API-key auth
    # a subscription has no dollar budget: the flag is passed only when the model is priced
    assert "--max-budget-usd" not in claudecode.argv(call, tmp_path, "claude", dollars=False)
    assert claudecode.ClaudeCodeRunner("claude").auth == "unknown"  # nothing is assumed to be a subscription
    env = claudecode.environment({"ANTHROPIC_API_KEY": "sk", "PATH": "/bin"})
    assert "ANTHROPIC_API_KEY" not in env and env["PATH"] == "/bin"
    assert env["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] == env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"


def test_the_init_check_on_a_recorded_session():
    lines = (FIXTURES / "claude-stream.jsonl").read_text().splitlines()
    init = json.loads(lines[0])
    assert init["subtype"] == "init" and init["claude_code_version"] == "2.1.302"
    ok = _call(["echo", "red_square", "submit_result"])
    assert claudecode.check_init(init, ok) is None
    assert "extra ['mcp__editz__echo']" in claudecode.check_init(init, _call(["red_square", "submit_result"]))
    assert "user plugins" in claudecode.check_init(
        {**init, "plugins": [*init["plugins"], {"name": "caveman", "path": "/x"}]}, ok)
    assert "API key" in claudecode.check_init({**init, "apiKeySource": "ANTHROPIC_API_KEY"}, ok)
    assert "other than editz" in claudecode.check_init(
        {**init, "mcp_servers": [*init["mcp_servers"], {"name": "github", "status": "connected"}]}, ok)


def test_the_stream_of_a_recorded_session():
    stream = claudecode.Stream(_call(["echo", "red_square", "submit_result"]))
    for line in (FIXTURES / "claude-stream.jsonl").read_text().splitlines():
        assert stream.feed(line) is None
    u = claudecode.usage_of(stream.result)
    assert stream.result["subtype"] == "success" and u.turns == 3 and u.output_tokens == 262
    assert u.cache_read_tokens == 2782 and 0 < u.cost_usd < 0.01
    budget = [json.loads(x) for x in (FIXTURES / "claude-budget.jsonl").read_text().splitlines()][-1]
    assert budget["subtype"] == "error_max_budget_usd" and budget["is_error"]  # --max-budget-usd on a login


def test_a_scout_batch_through_claude_code(tmp_path: Path, built: Path, fake):
    exe, script = fake
    project, cfg = copy_template(built, tmp_path / "w")
    log = script({"scout": [scout_script(project)(None)]})
    ctx = context(project, cfg, claudecode.ClaudeCodeRunner(exe, auth="subscription"))
    items = scout.scout_batch(ctx, load_candidates(project).candidates, 1, 1)
    assert {i.candidate for i in items} == {c.id for c in load_candidates(project).candidates}
    run = json.loads(log.read_text().splitlines()[0])
    assert "--max-budget-usd" not in run["argv"]  # no price configured: a subscription, not a dollar budget
    msg = json.loads(run["stdin"])
    assert msg["type"] == "user" and any(b["type"] == "image" for b in msg["message"]["content"])
    assert "ANTHROPIC_API_KEY" not in run["env"] and run["env"]["ENABLE_TOOL_SEARCH"] == "false"
    rec = ctx.ledger.data.calls[0]
    assert rec.runner == "claude-code" and rec.accepted and rec.tool_calls == ["submit_result"]
    # a subscription call is $0 billed (Claude Code's list-price figure is only in the note); tokens still count
    assert rec.cost_usd == 0.0 and rec.cost_source == "subscription" and "not billed" in rec.note
    assert "$0.0100" in rec.note and ctx.ledger.data.total_usd == 0.0 and ctx.ledger.data.total_tokens > 0


def test_a_priced_model_is_estimated_and_gets_a_dollar_cap(tmp_path: Path, built: Path, fake):
    exe, script = fake
    project, cfg = copy_template(built, tmp_path / "w")
    log = script({"scout": [scout_script(project)(None)]})
    ctx = context(project, cfg, claudecode.ClaudeCodeRunner(exe, prices=cfg.agents.prices, auth="subscription"))
    scout.scout_batch(ctx, load_candidates(project).candidates, 1, 1)
    run = json.loads(log.read_text().splitlines()[0])
    assert "--max-budget-usd" in run["argv"]
    rec = ctx.ledger.data.calls[0]
    p = cfg.agents.prices[rec.model]
    assert rec.cost_source == "estimated" and rec.cost_usd == pytest.approx(
        (rec.input_tokens * p.input + rec.output_tokens * p.output + rec.cache_read_tokens * p.cache_read
         + rec.cache_write_tokens * p.cache_write) / 1e6, abs=1e-6)
    assert ctx.ledger.data.total_usd == rec.cost_usd
    workdir = next((ctx.run_dir / "calls").iterdir())
    assert json.loads((workdir / "init.json").read_text())["tools"] == ["mcp__editz__submit_result"]
    assert (workdir / "result.json").is_file()


def test_an_unexpected_tool_refuses_the_session(tmp_path: Path, built: Path, fake):
    exe, script = fake
    project, cfg = copy_template(built, tmp_path / "w")
    script({"scout": [scout_script(project)(None)]}, mode="extra-tool")
    ctx = context(project, cfg, claudecode.ClaudeCodeRunner(exe))
    with pytest.raises(AgentFailed, match=r"refused: the session's tools are not the call's: extra \['Bash'\]"):
        scout.scout_batch(ctx, load_candidates(project).candidates, 1, 1)


def test_a_hung_session_is_killed_at_the_timeout(tmp_path: Path, built: Path, fake):
    exe, script = fake
    project, cfg = copy_template(built, tmp_path / "w")
    cfg.agents.timeout_s = 3
    script({"scout": [[]]}, mode="hang")
    ctx = context(project, cfg, claudecode.ClaudeCodeRunner(exe, auth="subscription"))
    with pytest.raises(AgentFailed, match="no result within 3s"):
        scout.scout_batch(ctx, load_candidates(project).candidates, 1, 1)
    recs = ctx.ledger.data.calls
    # no price configured: a subscription call that produced no result costs nothing (time is its limit)
    assert [r.subtype for r in recs] == ["error_timeout"] * 2 and recs[0].cost_usd == 0.0
    assert recs[0].cost_source == "subscription"
    workdir = next((ctx.run_dir / "calls").iterdir())
    sessions = json.loads((workdir / "state.json").read_text())["sessions"]
    assert sessions["1"]["closed"] == sessions["2"]["closed"] == "timeout"  # nothing in flight can land later


def test_the_per_call_token_cap_kills_the_session(tmp_path: Path, built: Path, fake):
    """The model's turn passes the cap before its tool call runs: the session is stopped, nothing is accepted."""
    exe, script = fake
    project, cfg = copy_template(built, tmp_path / "w")
    script({"scout": [scout_script(project)(None)]}, mode="big")
    ctx = context(project, cfg, claudecode.ClaudeCodeRunner(exe, prices=cfg.agents.prices))
    with pytest.raises(AgentFailed, match=r"token cap \(1000000 tokens\)"):
        scout.scout_batch(ctx, load_candidates(project).candidates, 1, 1)
    rec = ctx.ledger.data.calls[0]
    assert rec.subtype == "error_max_tokens" and rec.cost_source == "estimated" and rec.cost_usd >= 4.0
    assert len(ctx.ledger.data.calls) == 1 and not rec.accepted  # a budget stop is never retried


def test_a_submission_accepted_before_the_cap_stands(tmp_path: Path, built: Path, fake):
    """The rule: whatever the MCP server accepted before the session was stopped stands (the work was done and
    checked); the cap still ends the session and the call is recorded as error_max_tokens, charged."""
    exe, script = fake
    project, cfg = copy_template(built, tmp_path / "w")
    script({"scout": [scout_script(project)(None)]}, mode="late-big")
    ctx = context(project, cfg, claudecode.ClaudeCodeRunner(exe, prices=cfg.agents.prices))
    items = scout.scout_batch(ctx, load_candidates(project).candidates, 1, 1)
    rec = ctx.ledger.data.calls[0]
    assert items and rec.accepted and rec.subtype == "error_max_tokens" and rec.cost_usd > 0


def test_a_session_without_a_submission_gets_a_second_one(tmp_path: Path, built: Path, fake):
    exe, script = fake
    project, cfg = copy_template(built, tmp_path / "w")
    log = script({"scout": [[], scout_script(project)(None)]})
    ctx = context(project, cfg, claudecode.ClaudeCodeRunner(exe))
    scout.scout_batch(ctx, load_candidates(project).candidates, 1, 1)
    assert [r.accepted for r in ctx.ledger.data.calls] == [False, True]
    second = json.loads(json.loads(log.read_text().splitlines()[1])["stdin"])["message"]["content"]
    assert "ended without an accepted submit_result" in second[-1]["text"]


def test_a_cli_failure_is_reported(tmp_path: Path, built: Path, fake):
    exe, script = fake
    project, cfg = copy_template(built, tmp_path / "w")
    script({"scout": [[]]}, mode="fail")
    ctx = context(project, cfg, claudecode.ClaudeCodeRunner(exe))
    with pytest.raises(AgentFailed, match="claude exited 1: Not logged in"):
        scout.scout_batch(ctx, load_candidates(project).candidates, 1, 1)



def test_a_priced_session_that_produced_nothing_is_charged_its_cap(tmp_path: Path, built: Path, fake):
    exe, script = fake
    project, cfg = copy_template(built, tmp_path / "w")
    cfg.agents.timeout_s = 3
    script({"scout": [[]]}, mode="hang")
    ctx = context(project, cfg, claudecode.ClaudeCodeRunner(exe, prices=cfg.agents.prices, auth="subscription"))
    with pytest.raises(AgentFailed, match="no result within 3s"):
        scout.scout_batch(ctx, load_candidates(project).candidates, 1, 1)
    rec = ctx.ledger.data.calls[0]
    assert rec.cost_source == "cap" and rec.cost_usd == cfg.agents.scout.max_usd


def test_the_token_cap_on_a_subscription_costs_no_dollars(tmp_path: Path, built: Path, fake):
    exe, script = fake
    project, cfg = copy_template(built, tmp_path / "w")
    script({"scout": [scout_script(project)(None)]}, mode="big")
    ctx = context(project, cfg, claudecode.ClaudeCodeRunner(exe, auth="subscription"))
    with pytest.raises(AgentFailed, match=r"token cap \(1000000 tokens\)"):
        scout.scout_batch(ctx, load_candidates(project).candidates, 1, 1)
    rec = ctx.ledger.data.calls[0]
    assert rec.subtype == "error_max_tokens" and rec.cost_source == "subscription" and rec.cost_usd == 0.0
    assert ctx.ledger.data.total_tokens > 1_000_000  # the run's token budget still advanced


@pytest.mark.parametrize("auth", ["api_key", "unknown"])
def test_an_api_key_or_unknown_login_is_billed_in_dollars_never_free(tmp_path: Path, built: Path, fake, auth):
    """P4-B1: only a confirmed subscription is $0. Any other login pays dollars: the dollar cap flag is on, the
    reported figure counts, the cost source is never "subscription", and the auth mode is recorded."""
    exe, script = fake
    project, cfg = copy_template(built, tmp_path / "w")
    log = script({"scout": [scout_script(project)(None)]})
    ctx = context(project, cfg, claudecode.ClaudeCodeRunner(exe, auth=auth))  # no [agents.prices] at all
    scout.scout_batch(ctx, load_candidates(project).candidates, 1, 1)
    assert "--max-budget-usd" in json.loads(log.read_text().splitlines()[0])["argv"]
    rec = ctx.ledger.data.calls[0]
    assert rec.auth == auth and rec.cost_source == "estimated" and rec.cost_usd == 0.01
    assert ctx.ledger.data.total_usd == 0.01


@pytest.mark.parametrize("auth", ["api_key", "unknown"])
def test_a_billed_login_that_produced_nothing_is_charged_its_cap(tmp_path: Path, built: Path, fake, auth):
    exe, script = fake
    project, cfg = copy_template(built, tmp_path / "w")
    cfg.agents.timeout_s = 3
    script({"scout": [[]]}, mode="hang")
    ctx = context(project, cfg, claudecode.ClaudeCodeRunner(exe, auth=auth))
    with pytest.raises(AgentFailed, match="no result within 3s"):
        scout.scout_batch(ctx, load_candidates(project).candidates, 1, 1)
    rec = ctx.ledger.data.calls[0]
    assert (rec.cost_source, rec.cost_usd, rec.auth) == ("cap", cfg.agents.scout.max_usd, auth)
