"""`editz run --resume` carries on with the latest run's saved options, budget and runner included (P4-M5, from
the independent review: printed resume commands used to drop --budget-usd)."""
import json
from pathlib import Path

import pytest
from agentfix import copy_template, fake_engines, template, write_config
from media import needs_ffmpeg
from typer.testing import CliRunner

import editz.cli_agents as cli_agents
from editz.cli import app

pytestmark = needs_ffmpeg
cli = CliRunner()


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Path:
    return template(tmp_path_factory.mktemp("template"))


def _usage(project) -> list[dict]:
    return [json.loads(p.read_text()) for p in sorted((project.root / "runs").glob("*/usage.json"))]


def test_budget_and_runner_survive_exit_and_resume_cycles(tmp_path: Path, built: Path, monkeypatch):
    project, _ = copy_template(built, tmp_path)
    monkeypatch.setenv("EDITZ_CONFIG", str(write_config(tmp_path)))
    monkeypatch.setattr(cli_agents, "ENGINES", fake_engines(tmp_path))
    r = cli.invoke(app, ["run", "trip", "--runner", "interactive", "--budget-usd", "0.25", "--length", "6",
                         "--platforms", "reels"])
    assert r.exit_code == 10 and "then: editz run trip --resume" in r.output, r.output
    for _ in range(2):  # every cycle keeps the same options
        r = cli.invoke(app, ["run", "trip", "--resume"])
        assert r.exit_code == 10 and "runner: interactive" in r.output, r.output
    assert [u["max_usd"] for u in _usage(project)] == [0.25, 0.25, 0.25]
    saved = json.loads(sorted((project.root / "runs").glob("*/options.json"))[-1].read_text())
    assert saved["budget_usd"] == 0.25 and saved["runner"] == "interactive" and saved["options"]["length_s"] == 6


def test_resume_refuses_silently_different_options(tmp_path: Path, built: Path, monkeypatch):
    project, _ = copy_template(built, tmp_path)
    monkeypatch.setenv("EDITZ_CONFIG", str(write_config(tmp_path)))
    monkeypatch.setattr(cli_agents, "ENGINES", fake_engines(tmp_path))
    r = cli.invoke(app, ["run", "trip", "--resume"])
    assert r.exit_code == 2 and "nothing to resume" in r.output
    cli.invoke(app, ["run", "trip", "--runner", "interactive", "--budget-usd", "0.25", "--length", "6",
                     "--platforms", "reels"])
    r = cli.invoke(app, ["run", "trip", "--resume", "--budget-usd", "1"])
    assert r.exit_code == 2 and "--budget-usd 1.0 differs from the run being resumed (0.25)" in r.output
    r = cli.invoke(app, ["run", "trip", "--resume", "--budget-usd", "0.25", "--length", "6"])  # same values: fine
    assert r.exit_code == 10
    r = cli.invoke(app, ["run", "trip", "--resume", "--budget-usd", "1", "--override-options"])
    assert r.exit_code == 10 and _usage(project)[-1]["max_usd"] == 1.0
    r = cli.invoke(app, ["run", "trip", "--resume", "--from", "qa"])
    assert r.exit_code == 2 and "can't be combined with --from" in r.output
