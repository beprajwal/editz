"""Eval (#86): with fitting formats and recipes in the library, the Director reuses them (opt-in, real calls).

EDITZ_LIVE_AGENTS=1 and ANTHROPIC_API_KEY. Each brief names a structure the seeded library already has; the
Director runs at invent=normal (it may author), and the share of recipe/format uses that are reuses must reach
REUSE_TARGET across the briefs. Capped at about $0.40 per brief.
"""
import os
from pathlib import Path

import pytest
from agentfix import context, copy_template, template

from editz.agents import director
from editz.agents.asset_plan import reuse_rate
from editz.agents.library_tools import library_for
from editz.agents.schemas import ScoutFile, ScoutItem
from editz.assetlib.builtins import seed_macros
from editz.candidates import load_candidates

pytestmark = [pytest.mark.live_agents, pytest.mark.skipif(
    os.environ.get("EDITZ_LIVE_AGENTS") != "1" or not os.environ.get("ANTHROPIC_API_KEY"),
    reason="set EDITZ_LIVE_AGENTS=1 and ANTHROPIC_API_KEY to call the real API")]
REUSE_TARGET = 0.75
BRIEFS = ["A before/after reel: a quiet setup, one strong switch, then the payoff.",
          "A first-person journey: set off, ride through changing views, arrive.",
          "Count down three moments to the best one, landing on the drop."]


def test_director_reuses_fitting_library_structures(tmp_path: Path):
    pytest.importorskip("claude_agent_sdk")
    from editz.agents.sdk import SdkRunner

    built = template(tmp_path / "template")
    rates = []
    for i, brief in enumerate(BRIEFS):
        project, cfg = copy_template(built, tmp_path / f"run{i}")
        cfg.agents.director.max_usd = 0.40
        ctx = context(project, cfg, SdkRunner(), brief=brief, invent="normal")
        seed_macros(library_for(ctx))
        c = load_candidates(project).candidates[0]
        scout = ScoutFile(candidates_fingerprint="x", model="m", items=[ScoutItem(
            candidate=c.id, score=8, tags=["ride"], yaw=0, pitch=0, description="a ride")])
        plans = list(director.run_director(ctx, scout, [1], {}).values())
        rate = reuse_rate(ctx, plans, library_for(ctx))
        print(f"brief {i}: reuse rate {rate}")
        if rate is not None:
            rates.append(rate)
    assert rates and sum(rates) / len(rates) >= REUSE_TARGET
