"""Seeded recipes (#85): each validates on the reference reel and expands to a stored golden plan diff.

After an intended change: EDITZ_UPDATE_GOLDEN=1 uv run pytest tests/library/test_seed_recipes.py
"""
import json
import os
from pathlib import Path

import pytest

from editz.assetlib.builtins import builtin_asset
from editz.assetlib.macro_validation import preview_recipe, reference_env, reference_plan, validate_recipe
from editz.assetlib.recipes import load_macro
from editz.assetlib.seeds import RECIPES

GOLDEN = Path(__file__).parent.parent / "golden" / "recipes"


@pytest.mark.parametrize("name", sorted(RECIPES))
def test_seed_recipe_validates_and_matches_its_golden_expansion(name):
    manifest, payload = builtin_asset(name)
    report = validate_recipe(manifest, payload)
    assert report["passed"], report["gates"]["G8"]
    macro = load_macro(payload)
    bind = {slot: f"c{k + 2:02d}" for k, slot in enumerate(macro.slots)}
    result = preview_recipe(reference_plan(), macro, manifest, bind, {}, reference_env())
    assert result["ok"]
    got = json.loads(json.dumps({"bind": bind, "diff": result["diff"], "ops": result["ops"], "span": result["span"]}))
    path = GOLDEN / f"{name}.json"
    if os.environ.get("EDITZ_UPDATE_GOLDEN") == "1" or not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(got, indent=1, sort_keys=True) + "\n")
    assert got == json.loads(path.read_text())


def test_tiny_planet_and_lean_recipes_set_their_primitives():
    m, p = builtin_asset("tiny-planet-intro")
    r = preview_recipe(reference_plan(), load_macro(p), m, {"a": "c01"}, {}, reference_env())
    assert {"path": "clips.c01.planet", "before": None, "after": {"hold_s": 0.4, "unroll_s": 1.2}} in r["diff"]
    m, p = builtin_asset("match-cut-on-lean")
    r = preview_recipe(reference_plan(), load_macro(p), m, {"a": "c03", "b": "c04"}, {"lean": 12}, reference_env())
    intents = {d["path"]: d["after"] for d in r["diff"] if d["path"].endswith("intent")}
    assert intents == {"clips.c03.intent": "Lean the horizon +12 deg (roll).",
                       "clips.c04.intent": "Lean the horizon -6 deg (roll)."}
