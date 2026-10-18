"""Real Claude calls on a tiny synthetic project (opt-in: EDITZ_LIVE_AGENTS=1 and ANTHROPIC_API_KEY).

The whole pipeline runs with --auto and every real agent; only the container (stitch) and the vision extra
(track) are stood in for. The run is capped at $1.00 ([agents] max_usd_per_run); per-call caps are lowered too.
"""
import json
import os
from pathlib import Path

import pytest
from agentfix import context, copy_template, fake_engines, template

from editz.agents.checkpoints import ScriptedConsole
from editz.agents.orchestrator import Pipeline

pytestmark = [pytest.mark.live_agents, pytest.mark.skipif(
    os.environ.get("EDITZ_LIVE_AGENTS") != "1" or not os.environ.get("ANTHROPIC_API_KEY"),
    reason="set EDITZ_LIVE_AGENTS=1 and ANTHROPIC_API_KEY to call the real API")]
BUDGET = 1.00


def test_live_pipeline_within_budget(tmp_path: Path):
    pytest.importorskip("claude_agent_sdk")
    from editz.agents.sdk import SdkRunner

    built = template(tmp_path / "template")
    project, cfg = copy_template(built, tmp_path / "run")
    a = cfg.agents
    for name, cap in (("scout", 0.15), ("director", 0.40), ("colorist", 0.15), ("cameraman", 0.15), ("qa", 0.1)):
        getattr(a, name).max_usd = cap
    a.max_usd_per_run = BUDGET
    a.qa.max_images = 16
    ctx = context(project, cfg, SdkRunner())
    assert Pipeline(ctx, ScriptedConsole([]), fake_engines(tmp_path / "run")).run() == [1]
    usage = json.loads((ctx.run_dir / "usage.json").read_text())
    assert usage["total_usd"] <= BUDGET + 0.25  # one response may overshoot a cap before the SDK stops it
    allowed = {"submit_result", "beats", "text_preview", "check_plan", "grade_preview", "look_preview",
               "stitched_view", "track_query"}
    assert {t for c in usage["calls"] for t in c["tool_calls"]} <= allowed
    assert next((project.root / "reels/1/final").glob("gen-*/export.json")).is_file()
