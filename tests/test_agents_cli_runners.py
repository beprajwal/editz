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


@pytest.mark.libass
@pytest.mark.skipif(not _libass(), reason="needs an ffmpeg with libass (brew install ffmpeg-full)")
@pytest.mark.parametrize("cli", ["claude-code", "codex"])
def test_editz_run_end_to_end_through_a_fake_cli(cli, tmp_path: Path, built: Path, fake, monkeypatch):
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
    # codex reports no cost and the test config prices no codex model: each call is charged its cap
    r = CliRunner().invoke(app, ["run", "trip", "--runner", cli, "--auto", "--length", "6", "--platforms", "reels",
                                 "--budget-usd", "20"])
    assert r.exit_code == 0, r.output
    assert f"runner: {cli}" in r.output and "done: reel(s) 1" in r.output
    usage = json.loads(next((project.root / "runs").glob("*/usage.json")).read_text())
    assert [c["agent"] for c in usage["calls"]] == ["scout", "director", "colorist", "cameraman", "colorist", "qa"]
    assert {c["runner"] for c in usage["calls"]} == {cli} and all(c["accepted"] for c in usage["calls"])
    assert {c["cost_source"] for c in usage["calls"]} == {"subscription" if cli == "claude-code" else "cap"}
    assert usage["total_usd"] > 0  # never free
    assert usage["calls"][1]["tool_calls"] == ["beats", "check_plan", "submit_result"]
    assert next((project.root / "reels/1/final").glob("gen-*/export.json")).is_file()
