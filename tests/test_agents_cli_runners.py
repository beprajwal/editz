"""`editz run --runner claude-code|codex` end to end: fake CLIs on PATH (tests/fakecli.py) run the real
`editz mcp-serve`, every stage of a one-reel run goes through them, and the export is written."""
import json
from pathlib import Path

import pytest

pytest.importorskip("mcp")

from agentfix import copy_template, template  # noqa: E402
from fakecli import install  # noqa: E402
from media import needs_ffmpeg  # noqa: E402

pytestmark = needs_ffmpeg


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Path:
    return template(tmp_path_factory.mktemp("template"))


@pytest.fixture
def fake(tmp_path: Path, monkeypatch):
    log = tmp_path / "log"
    log.mkdir()
    monkeypatch.setenv("FAKE_CLI_LOG", str(log))
    monkeypatch.setenv("FAKE_CLI_MODE", "")
    return str(install(tmp_path / "bin") / "claude"), None


def _libass() -> bool:
    from editz.textpreview import TextError, libass_ffmpeg

    try:
        libass_ffmpeg(None)
        return True
    except TextError:
        return False


STATUS = {("claude-code", "subscription"): '{"loggedIn": true, "authMethod": "claude.ai", "apiProvider": "firstParty"}',
          ("claude-code", "api_key"): '{"loggedIn": true, "authMethod": "console", "apiProvider": "firstParty"}',
          ("codex", "subscription"): "Logged in using ChatGPT",
          ("codex", "api_key"): "Logged in using an API key"}


@pytest.mark.libass
@pytest.mark.skipif(not _libass(), reason="needs an ffmpeg with libass (brew install ffmpeg-full)")
@pytest.mark.parametrize("cli,auth", list(STATUS))
def test_editz_run_end_to_end_through_a_fake_cli(cli, auth, tmp_path: Path, built: Path, fake, monkeypatch):
    import os

    from agentfix import fake_engines, write_config
    from fakecli import pipeline_script
    from typer.testing import CliRunner

    import editz.cli_agents as cli_agents
    from editz.cli import app

    exe, _ = fake
    project, cfg = copy_template(built, tmp_path / "w")
    p = tmp_path / "script.json"
    p.write_text(json.dumps(pipeline_script(project, cfg)))
    monkeypatch.setenv("FAKE_CLI_SCRIPT", str(p))
    monkeypatch.setenv("PATH", str(Path(exe).parent) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("EDITZ_CONFIG", str(write_config(tmp_path / "w")))
    monkeypatch.setattr(cli_agents, "ENGINES", fake_engines(tmp_path / "w"))
    import editz.agents.select as select

    status = STATUS[(cli, auth)]  # what `claude auth status --json` / `codex login status` print, detected per run
    monkeypatch.setattr(select, "SYSTEM_PROBE", lambda: select.Probe(
        which=lambda n: f"/bin/{n}", run=lambda argv: (0, status), environ={}))
    # the test config prices no model
    r = CliRunner().invoke(app, ["run", "trip", "--runner", cli, "--auto", "--length", "6", "--platforms", "reels",
                                 "--budget-usd", "20"])
    assert r.exit_code == 0, r.output
    assert f"runner: {cli}" in r.output and "done: reel(s) 1" in r.output
    usage = json.loads(next((project.root / "runs").glob("*/usage.json")).read_text())
    assert [c["agent"] for c in usage["calls"] if c["stage"] != "asset-review"] == [
        "scout", "director", "colorist", "cameraman", "colorist", "qa"]
    # A newly published proposal can make a later near-copy fail locally,
    # before another paid visual call.
    reviews = [c for c in usage["calls"] if c["stage"] == "asset-review"]
    assert 1 <= len(reviews) <= 3 and all(c["agent"] == "qa" for c in reviews)
    assert {c["runner"] for c in usage["calls"]} == {cli} and all(c["accepted"] for c in usage["calls"])
    assert {c["auth"] for c in usage["calls"]} == {auth} and usage["total_tokens"] > 0
    if auth == "subscription":  # confirmed: $0 billed, tokens are the limit
        assert {c["cost_source"] for c in usage["calls"]} == {"subscription"} and usage["total_usd"] == 0.0
    else:  # an API-key login is billed: never $0
        assert "subscription" not in {c["cost_source"] for c in usage["calls"]} and usage["total_usd"] > 0
    assert usage["calls"][1]["tool_calls"] == ["beats", "check_plan", "submit_result"]
    assert next((project.root / "reels/1/final").glob("gen-*/export.json")).is_file()
