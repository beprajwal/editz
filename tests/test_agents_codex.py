"""The codex runner against a fake `codex` that speaks Codex 0.162.1's `exec --json` events and runs the real
`editz mcp-serve` from the -c mcp_servers.editz.* values it is given (no network, no login)."""
import json
import tomllib
from pathlib import Path

import pytest

pytest.importorskip("mcp")

from agentfix import context, copy_template, scout_script, template  # noqa: E402
from fakecli import FIXTURES, install  # noqa: E402
from media import needs_ffmpeg  # noqa: E402

from editz.agents import codex, scout  # noqa: E402
from editz.agents.runner import AgentCall, AgentFailed, ImageBlock, ToolResult, ToolSpec  # noqa: E402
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

    def script(stages: dict, mode: str = "") -> Path:
        p = tmp_path / "script.json"
        p.write_text(json.dumps({k: [[{"tool": s.tool, "args": s.args} for s in steps] for steps in v]
                                 for k, v in stages.items()}))
        monkeypatch.setenv("FAKE_CLI_SCRIPT", str(p))
        monkeypatch.setenv("FAKE_CLI_MODE", mode)
        return log / "codex.jsonl"

    return str(bin_dir / "codex"), script


def _call(tmp_path: Path) -> AgentCall:
    img = tmp_path / "k.png"
    img.write_bytes(b"png")
    tools = [ToolSpec(n, n, {"type": "object"}, lambda a: ToolResult()) for n in ("beats", "submit_result")]
    return AgentCall("director", "director", "claude-opus-5-5", "high", 16, 2.0, 900, 'Rules: "quoted" × ✓',
                     ["<task>t</task>", ImageBlock(img, "c1")], tools)


def test_the_command_line(tmp_path: Path):
    a = codex.argv(_call(tmp_path), tmp_path, "gpt-6.1-sol", "codex")
    conf = {}
    for i, x in enumerate(a):
        if x == "-c":
            key, _, value = a[i + 1].partition("=")
            conf[key] = tomllib.loads(f"v = {value}")["v"]
    assert a[:2] == ["codex", "exec"] and a[a.index("-m") + 1] == "gpt-6.1-sol"
    assert {"--json", "--ignore-user-config", "--ignore-rules", "--ephemeral", "--strict-config",
            "--skip-git-repo-check"} <= set(a)
    assert a[a.index("-s") + 1] == "read-only" and a[a.index("-C") + 1] == str(tmp_path / "sandbox")
    assert conf["approval_policy"] == "never" and conf["web_search"] == "disabled"
    assert conf["project_doc_max_bytes"] == 0 and conf["model_reasoning_effort"] == "high"
    assert conf["developer_instructions"] == 'Rules: "quoted" × ✓'
    assert conf["mcp_servers.editz.enabled_tools"] == ["beats", "submit_result"]
    assert conf["mcp_servers.editz.default_tools_approval_mode"] == "approve"
    assert conf["mcp_servers.editz.required"] is True and conf["mcp_servers.editz.args"][-2:] == ["--call", str(tmp_path)]
    assert "--disable=shell_tool" in a and "--disable=unified_exec" in a and "--disable=view_image" in a
    assert f"--image={tmp_path / 'k.png'}" in a and a[-2] == "-o"
    assert "-m" not in codex.argv(_call(tmp_path), tmp_path, None, "codex")  # Codex's own default model


def test_the_prompt_numbers_the_images(tmp_path: Path):
    text = codex.prompt(_call(tmp_path))
    assert "<task>t</task>\n[attached image 1: c1]" in text and "mcp__editz__submit_result" in text


def test_the_events_of_a_recorded_session():
    ev = codex.Events()
    for line in (FIXTURES / "codex-exec.jsonl").read_text().splitlines():
        assert ev.feed(line) is None
    assert ev.completed and ev.usage.turns == 2  # two MCP tool calls
    assert (ev.usage.input_tokens, ev.usage.cache_read_tokens, ev.usage.output_tokens) == (14406, 39680, 250)
    assert "shell" not in json.dumps(ev.texts)
    assert "command_execution" in codex.Events().feed(json.dumps(
        {"type": "item.started", "item": {"type": "command_execution", "command": "ls"}}))
    assert "'github'" in codex.Events().feed(json.dumps(
        {"type": "item.started", "item": {"type": "mcp_tool_call", "server": "github", "tool": "x"}}))


def test_a_scout_batch_through_codex(tmp_path: Path, built: Path, fake):
    exe, script = fake
    project, cfg = copy_template(built, tmp_path / "w")
    log = script({"scout": [scout_script(project)(None)]})
    ctx = context(project, cfg, codex.CodexRunner({"scout": "gpt-6-luna"}, exe, auth="subscription"))
    items = scout.scout_batch(ctx, load_candidates(project).candidates, 1, 1)
    assert len(items) == len(load_candidates(project).candidates)
    run = json.loads(log.read_text().splitlines()[0])
    assert run["argv"][run["argv"].index("-m") + 1] == "gpt-6-luna"
    assert sum(x.startswith("--image=") for x in run["argv"]) == ctx.cfg.agents.scout_keyframes * len(items)
    assert "[attached image 1:" in run["stdin"]
    rec = ctx.ledger.data.calls[0]
    assert rec.runner == "codex" and rec.accepted and rec.input_tokens == 1000 and rec.model == "gpt-6-luna"
    assert ctx.ledger.data.total_tokens == 1000 + 200
    # no price configured for gpt-6-luna: a ChatGPT login is not billed per call; tokens are the limit
    assert (rec.cost_usd, rec.cost_source) == (0.0, "subscription") and "not billed" in rec.note
    assert ctx.ledger.data.total_usd == 0.0


def test_a_priced_codex_model_is_charged_its_tokens(tmp_path: Path, built: Path, fake):
    from editz.config import ModelPrice

    exe, script = fake
    project, cfg = copy_template(built, tmp_path / "w")
    script({"scout": [scout_script(project)(None)]})
    prices = {"gpt-6-luna": ModelPrice(input=1.0, output=4.0, cache_read=0.1, cache_write=0.0)}
    ctx = context(project, cfg, codex.CodexRunner({"scout": "gpt-6-luna"}, exe, prices=prices, auth="subscription"))
    scout.scout_batch(ctx, load_candidates(project).candidates, 1, 1)
    rec = ctx.ledger.data.calls[0]
    assert rec.cost_source == "estimated" and rec.cost_usd == pytest.approx((1000 * 1 + 200 * 4 + 4000 * 0.1) / 1e6)


def test_the_per_call_token_cap(tmp_path: Path, built: Path, fake):
    exe, script = fake
    project, cfg = copy_template(built, tmp_path / "w")
    cfg.agents.scout.max_tokens = 1000  # the fake session reports 1000 input + 200 output
    script({"scout": [[]]})
    ctx = context(project, cfg, codex.CodexRunner({}, exe))
    with pytest.raises(AgentFailed, match=r"token cap \(1000 tokens\)"):
        scout.scout_batch(ctx, load_candidates(project).candidates, 1, 1)
    assert [r.subtype for r in ctx.ledger.data.calls] == ["error_max_tokens"]  # not retried


def test_a_shell_item_refuses_the_session(tmp_path: Path, built: Path, fake):
    exe, script = fake
    project, cfg = copy_template(built, tmp_path / "w")
    script({"scout": [scout_script(project)(None)]}, mode="shell")
    ctx = context(project, cfg, codex.CodexRunner({}, exe))
    with pytest.raises(AgentFailed, match="Codex ran a command_execution item"):
        scout.scout_batch(ctx, load_candidates(project).candidates, 1, 1)


def test_a_hung_codex_is_killed(tmp_path: Path, built: Path, fake):
    exe, script = fake
    project, cfg = copy_template(built, tmp_path / "w")
    cfg.agents.timeout_s = 3
    script({"scout": [[]]}, mode="hang")
    ctx = context(project, cfg, codex.CodexRunner({}, exe))
    with pytest.raises(AgentFailed, match="no result within 3s"):
        scout.scout_batch(ctx, load_candidates(project).candidates, 1, 1)


def test_a_codex_failure_is_reported(tmp_path: Path, built: Path, fake):
    exe, script = fake
    project, cfg = copy_template(built, tmp_path / "w")
    script({"scout": [[]]}, mode="fail")
    ctx = context(project, cfg, codex.CodexRunner({}, exe))
    with pytest.raises(AgentFailed, match="codex exited 1: Error: not logged in"):
        scout.scout_batch(ctx, load_candidates(project).candidates, 1, 1)


def test_an_api_key_login_is_charged_dollars_never_free(tmp_path: Path, built: Path, fake):
    """P4-B1 (the reviewer's repro): a Codex API-key login, or one that can't be identified, must not be $0."""
    exe, script = fake
    for auth in ("api_key", "unknown"):
        project, cfg = copy_template(built, tmp_path / auth)
        script({"scout": [scout_script(project)(None)]})
        ctx = context(project, cfg, codex.CodexRunner({"scout": "gpt-6-luna"}, exe, auth=auth))
        scout.scout_batch(ctx, load_candidates(project).candidates, 1, 1)
        rec = ctx.ledger.data.calls[0]
        assert rec.input_tokens == 1000 and rec.auth == auth
        assert (rec.cost_source, rec.cost_usd) == ("cap", cfg.agents.scout.max_usd)  # no price: the call's cap
        assert ctx.ledger.data.total_usd == cfg.agents.scout.max_usd
