import json
from pathlib import Path

import pytest
from agentfix import agents, context, copy_template, director_plan, fake_engines, template, write_config
from media import SID, needs_ffmpeg
from typer.testing import CliRunner

import editz.cli_agents as cli_agents
from editz.agents.evals import run_evals
from editz.agents.runner import FakeStep, submit
from editz.cli import app

pytestmark = needs_ffmpeg
runner = CliRunner()


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Path:
    return template(tmp_path_factory.mktemp("template"))


def test_eval_harness_reports_the_spec_checks(tmp_path: Path, built: Path):
    project, cfg = copy_template(built, tmp_path)
    fake = agents(project, cfg)
    bad_then_good = [lambda c: [FakeStep("submit_result", {"plans": []})] + submit({"plans": [director_plan(project, cfg)]})]
    fake.scripts["director"] = [fake.scripts["director"][0], bad_then_good[0]]
    report = run_evals(context(project, cfg, fake), runs=2)
    s = report["summary"]
    assert (s["director_runs"], s["schema_ok"], s["first_try"], s["reels_ok"], s["reels"]) == (2, 2, 2, 2, 2)
    reel = report["director"][0]["reels"][0]
    assert reel["length_ok"] and reel["cuts_ok"] and reel["hook_ok"] and reel["hook_end_s"] == 1.5
    assert not (project.root / "scout.json").exists() and not (project.root / "reels").exists()
    saved = next((project.root / "runs").iterdir()) / "eval"
    assert json.loads((saved / "eval.json").read_text())["summary"] == s and (saved / "run-1" / "plan-1.json").is_file()


def test_run_needs_the_api_key(tmp_path: Path, built: Path, monkeypatch):
    project, cfg = copy_template(built, tmp_path)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    r = runner.invoke(app, ["run", str(project.root), "--auto"])
    assert r.exit_code == 1 and "ANTHROPIC_API_KEY" in r.output


def test_run_flags_are_checked(tmp_path: Path, built: Path):
    project, _ = copy_template(built, tmp_path)
    r = runner.invoke(app, ["run", str(project.root), "--from", "polish"])
    assert r.exit_code == 2 and "--from must be one of" in r.output
    r = runner.invoke(app, ["run", str(project.root), "--must", "OTHER.insv"])
    assert r.exit_code == 1 and "no source 'OTHER.insv'" in r.output


def test_budget_stops_the_run(tmp_path: Path, built: Path, monkeypatch):
    project, cfg = copy_template(built, tmp_path)
    fake = agents(project, cfg)
    fake.cost_usd = 0.4
    monkeypatch.setenv("EDITZ_CONFIG", str(write_config(tmp_path)))
    monkeypatch.setattr(cli_agents, "SdkRunner", lambda **kw: fake)
    monkeypatch.setattr(cli_agents, "ENGINES", fake_engines(tmp_path))
    r = runner.invoke(app, ["run", str(project.root), "--auto", "--budget-usd", "0.5", "--length", "6",
                            "--platforms", "reels"])
    assert r.exit_code == 1 and "agent budget spent" in r.output
    assert [c.agent for c in fake.calls] == ["scout", "director"]
    assert "agents: $0.800 of $0.50" in r.output and "resume with: editz run trip --resume\n" in r.output and "--from" not in r.output.split("resume with")[1]


def test_run_end_to_end_through_the_cli(tmp_path: Path, built: Path, monkeypatch):
    project, cfg = copy_template(built, tmp_path)
    fake = agents(project, cfg)
    monkeypatch.setenv("EDITZ_CONFIG", str(write_config(tmp_path)))
    monkeypatch.setattr(cli_agents, "SdkRunner", lambda **kw: fake)
    monkeypatch.setattr(cli_agents, "ENGINES", fake_engines(tmp_path))
    r = runner.invoke(app, ["run", "trip", "--auto", "--length", "6", "--platforms", "reels", "--captions", "top"])
    assert r.exit_code == 0, r.output
    assert "done: reel(s) 1" in r.output and "reels: " in r.output
    assert f"agents: ${len(fake.calls) * fake.cost_usd:.3f} of $5.00" in r.output
    plan = json.loads((project.root / "reels/1/plan.json").read_text())
    assert plan["placement"] == "top" and plan["look"] == "warm-test"


def test_agents_check_reports_without_calling(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-printed")
    r = runner.invoke(app, ["agents", "check"])
    assert "director: sdk runner, claude-opus-5-5 effort high" in r.output and "sk-test" not in r.output
    assert "claude-code: `claude` is not on PATH" in r.output and "codex: `codex` is not on PATH" in r.output
    pytest.importorskip("claude_agent_sdk")
    assert r.exit_code == 0 and "claude-agent-sdk 0.2.163" in r.output
    assert "budget semantics per runner:" in r.output and "$0 billed per call" in " ".join(r.output.split())
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    assert runner.invoke(app, ["agents", "check"]).exit_code == 1


def test_options_are_validated_before_any_agent_runs(tmp_path: Path, built: Path, monkeypatch):
    project, cfg = copy_template(built, tmp_path)
    monkeypatch.setenv("EDITZ_CONFIG", str(write_config(tmp_path)))
    boom = lambda **kw: (_ for _ in ()).throw(AssertionError("no agent may start"))  # noqa: E731
    monkeypatch.setattr(cli_agents, "SdkRunner", boom)
    r = runner.invoke(app, ["run", "trip", "--look", "no-such-look"])
    assert r.exit_code == 1 and "no look 'no-such-look'" in r.output
    r = runner.invoke(app, ["run", "trip", "--music", "no-such-track"])
    assert r.exit_code == 1 and "no-such-track" in r.output
    monkeypatch.setattr(cli_agents, "select_sources", lambda p, u, *a: ["OTHER"])
    r = runner.invoke(app, ["run", "trip", "--must", f"{SID}@1-2", "--use", "X*"])
    assert r.exit_code == 1 and "not among the sources --use selects" in r.output


def test_cli_hands_the_configured_prices_to_the_runner(tmp_path: Path, built: Path, monkeypatch):
    project, cfg = copy_template(built, tmp_path)
    cfg_file = write_config(tmp_path)
    cfg_file.write_text(cfg_file.read_text() + "\n[agents.prices.claude-sonnet-5-5]\ninput = 9.0\noutput = 9.0\n"
                        "cache_read = 9.0\ncache_write = 9.0\n")
    monkeypatch.setenv("EDITZ_CONFIG", str(cfg_file))
    seen = []

    def make(**kw):
        seen.append(kw)
        raise cli_agents.AgentFailed("stop here")

    monkeypatch.setattr(cli_agents, "SdkRunner", make)
    runner.invoke(app, ["run", "trip", "--auto"])
    runner.invoke(app, ["agents", "eval", "trip"])
    assert len(seen) == 2 and all(kw["prices"]["claude-sonnet-5-5"].input == 9.0 for kw in seen)


def test_agents_check_without_the_sdk_is_a_clean_failure(monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "claude_agent_sdk", None)  # as in a core-only or standalone install
    result = runner.invoke(app, ["agents", "check"])
    assert "claude-agent-sdk" in result.output and "Traceback" not in result.output
    assert result.exit_code == 1


def test_agents_check_shows_the_billing_of_each_login(monkeypatch):
    import editz.agents.select as select

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-printed")
    status = {"claude": (0, '{"loggedIn": true, "authMethod": "claude.ai", "apiProvider": "firstParty"}'),
              "codex": (0, "Logged in using an API key")}
    monkeypatch.setattr(select, "SYSTEM_PROBE", lambda: select.Probe(
        which=lambda n: f"/bin/{n}", run=lambda argv: status[argv[0].rsplit("/", 1)[-1]], environ={}))
    out = " ".join(runner.invoke(app, ["agents", "check"]).output.split())
    assert "claude-code: logged in (claude.ai); billing: subscription" in out
    assert "codex: Logged in using an API key; billing: api_key (not confirmed as a subscription" in out
    assert "claude-code runner" in out  # auto picked it: its agents are shown as a subscription login
    assert "subscription login" in out and "has no price in [agents.prices]: $0 billed per call" in out
    assert "ONLY when the login is confirmed as a subscription" in out
