"""The tiny synthetic reel with real agents through your own Claude Code or Codex login (opt-in, no API key):
EDITZ_LIVE_CLAUDE_CODE=1 and/or EDITZ_LIVE_CODEX=1. Only the container (stitch) and
the vision extra (track) are stood in for. Each run is capped by time and tokens; on a subscription nothing is
billed per call (check your plan's usage limits and the provider's terms)."""
import json
import os
import shutil
from pathlib import Path

import pytest
from agentfix import context, copy_template, fake_engines, template

from editz.agents.checkpoints import ScriptedConsole
from editz.agents.orchestrator import Pipeline

ALLOWED = {"submit_result", "beats", "text_preview", "check_plan", "grade_preview", "look_preview", "stitched_view",
           "track_query"}


def _run(tmp_path: Path, runner) -> tuple[dict, Path]:
    built = template(tmp_path / "template")
    project, cfg = copy_template(built, tmp_path / "run")
    a = cfg.agents
    a.max_tokens_per_run, a.timeout_s, a.qa.max_images = 3_000_000, 600, 16
    ctx = context(project, cfg, runner)
    assert Pipeline(ctx, ScriptedConsole([]), fake_engines(tmp_path / "run")).run() == [1]
    return json.loads((ctx.run_dir / "usage.json").read_text()), project.root


@pytest.mark.live_claude_code
@pytest.mark.skipif(os.environ.get("EDITZ_LIVE_CLAUDE_CODE") != "1" or not shutil.which("claude"),
                    reason="set EDITZ_LIVE_CLAUDE_CODE=1 (and log in to Claude Code) to call it")
def test_live_pipeline_on_claude_code(tmp_path: Path):
    pytest.importorskip("mcp")
    from editz.agents.claudecode import ClaudeCodeRunner

    usage, root = _run(tmp_path, ClaudeCodeRunner())
    assert {c["runner"] for c in usage["calls"]} == {"claude-code"}
    assert {t for c in usage["calls"] for t in c["tool_calls"]} <= ALLOWED
    assert usage["total_usd"] <= 5.0  # Claude Code's estimate (not billed per call on a subscription)
    assert next((root / "reels/1/final").glob("gen-*/export.json")).is_file()
    for init in root.glob("runs/*/calls/*/init.json"):
        assert all(t.startswith("mcp__editz__") for t in json.loads(init.read_text())["tools"])


@pytest.mark.live_codex
@pytest.mark.skipif(os.environ.get("EDITZ_LIVE_CODEX") != "1" or not shutil.which("codex"),
                    reason="set EDITZ_LIVE_CODEX=1 (and log in to Codex) to call it")
def test_live_pipeline_on_codex(tmp_path: Path):
    pytest.importorskip("mcp")
    from editz.agents.codex import CodexRunner

    usage, root = _run(tmp_path, CodexRunner({}))
    assert {c["runner"] for c in usage["calls"]} == {"codex"} and usage["total_usd"] == 0
    assert {t for c in usage["calls"] for t in c["tool_calls"]} <= ALLOWED
    assert usage["total_tokens"] <= 3_000_000
    assert next((root / "reels/1/final").glob("gen-*/export.json")).is_file()
