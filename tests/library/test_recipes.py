"""Recipe macro engine and format checks (spec §8.1; issues #83, #84)."""
from datetime import UTC, datetime
import json
from types import SimpleNamespace

import pytest

from editz.assetlib.builtins import BUILTIN_NAMES, builtin_asset
from editz.assetlib.canonical import canonical_json, content_sha256
from editz.assetlib.expand import expand_plan
from editz.assetlib.macro_validation import (format_fixture, preview_recipe, reference_env, reference_plan,
                                             validate_format, validate_recipe)
from editz.assetlib.models import CostEstimate, Manifest, ParamSpec, Provenance
from editz.assetlib.plan import SectionMark
from editz.assetlib.recipes import (ExpansionError, Macro, check_format, check_macro, evaluate, load_format)
from editz.assetlib.seeds import FORMATS
from editz.edit import ReelPlan

RAMP = {"slots": ["a"], "ops": [
    {"op": "set_speed", "slot": "a", "segments": [
        {"from": "in", "to": "in + ramp_beats*beat_period", "speed": "slow"},
        {"from": "in + ramp_beats*beat_period", "to": "out", "speed": 1.6}]},
    {"op": "add_effect", "slot": "a", "use": {"ref": "flash@1"}}]}
WHIP = {"slots": ["a", "b"], "ops": [
    {"op": "set_transition", "into_slot": "b", "use": {"ref": "whip@1", "params": {"direction": "$dir"}},
     "beats": 0.25},
    {"op": "duck", "from": "start_b - beat_period", "to": "start_b", "gain_db": -6}]}


def pinned(name):
    return f"{name}@1#{builtin_asset(name)[0].content_sha256}"


def recipe(name, macro, params=None, requires=(), kind="recipe"):
    payload = {"macro.json" if kind == "recipe" else "format.json": canonical_json(macro)}
    manifest = Manifest(
        schema_version=1, kind=kind, name=name, version=1, tier=1, engine="macro" if kind == "recipe" else "format",
        title=name, description=name, params=params or {}, requires=[pinned(r) for r in requires],
        cost=CostEstimate(cost_class=1, est_ms_per_frame_1080=0.), content_sha256="0" * 64,
        created=datetime(2026, 10, 31, tzinfo=UTC), provenance=Provenance(origin="user"))
    return manifest.model_copy(update={"content_sha256": content_sha256(manifest, payload)}), payload


RAMP_ASSET = recipe("ramp", RAMP, {"ramp_beats": ParamSpec(type="number", default=.5, min=.25, max=1.),
                                   "slow": ParamSpec(type="number", default=.4, min=.3, max=.8)}, ["flash"])
WHIP_ASSET = recipe("whip-pair", WHIP, {"dir": ParamSpec(type="enum", default="right", choices=["left", "right"])},
                    ["whip"])


class Library:
    """expand_plan's resolver: recipes from the table, built-ins from the package."""

    def __init__(self, *assets):
        self.assets = {f"{m.name}@{m.version}": (m, p) for m, p in assets}
        for name in BUILTIN_NAMES:
            self.assets.setdefault(f"{name}@1", builtin_asset(name))

    def get(self, ref, *, kind=None, allow_deleted=False, locked_dependencies=None):
        base, _, hashed = ref.partition("#")
        manifest, payload = self.assets[base]
        if hashed and not manifest.content_sha256.startswith(hashed):
            raise ValueError("hash mismatch")
        return SimpleNamespace(manifest=manifest, ref=f"{base}#{manifest.content_sha256}", payload=lambda: payload)


def plan(**extra):
    base = reference_plan().model_dump(mode="json")
    base.update(extra)
    return ReelPlan.model_validate_json(json.dumps(base))


def use(rid, ref, bind, params=None):
    return {"id": rid, "recipe": {"ref": ref, "params": params or {}}, "bind": bind}


def test_expression_evaluation_is_closed_and_numeric():
    assert evaluate("in + 2*beat_period", {"in": 1.0, "beat_period": .5}) == 2.0
    assert evaluate("clip(x, 0, 1) + if(gt(x, 2), 10, 20)", {"x": 3.0}) == 11.0
    for bad in ("time(0)", "st(0, 1)", "random(1)", "unknown + 1", "__import__"):
        with pytest.raises(ValueError):
            evaluate(bad, {"x": 1.0})


def test_speed_ramp_keeps_frame_count_and_cut_times_deterministically():
    env = reference_env()
    lib = Library(RAMP_ASSET)
    p = plan(recipes=[use("r1", "ramp@1", {"a": "c03"})])
    first = expand_plan(p, lib, env=env)
    again = expand_plan(p, lib, env=env)
    assert first.plan == again.plan and first.record() == again.record()
    clip = first.plan.clips[2]
    assert [s.speed for s in clip.speed] == [.4, 1.6]
    assert clip.out_s != p.clips[2].out_s  # re-solved, so the clip keeps its length
    before = [(t.start_frame, t.out_frames) for t in env.timings(p)]
    assert [(t.start_frame, t.out_frames) for t in env.timings(first.plan)] == before
    assert first.plan.clips[2].effects.stack[0].ref == pinned("flash")
    assert first.plan.recipes == [] and first.plan.format is None
    record = first.record()
    assert [op["op"] for op in record["ops"]] == ["set_speed", "add_effect"]
    assert record["ops"][0]["targets"] == ["clip:c03:speed", "clip:c03:range"]
    assert record["ops"][0]["source"] == "recipe r1"
    assert any(u["location"] == "recipe:r1" for u in record["uses"])


def test_recipe_param_samples_all_keep_cuts():
    manifest, payload = RAMP_ASSET
    report = validate_recipe(manifest, payload)
    assert report["passed"], report["gates"]["G8"]
    assert len(report["gates"]["G8"]["samples"]) >= 3


def test_conflicts_between_recipes_on_one_clip_field():
    env = reference_env()
    lib = Library(RAMP_ASSET, WHIP_ASSET)
    with pytest.raises(ValueError, match="at most one recipe"):
        expand_plan(plan(recipes=[use("r1", "ramp@1", {"a": "c03"}), use("r2", "ramp@1", {"a": "c03"})]), lib,
                    env=env)
    # different fields of the same clip are fine: speed + effects (ramp) and transition (whip into c03)
    out = expand_plan(plan(recipes=[use("r1", "ramp@1", {"a": "c03"}),
                                    use("r2", "whip-pair@1", {"a": "c02", "b": "c03"})]), lib, env=env)
    assert out.plan.clips[2].transition.type == "whip" and out.plan.clips[2].transition.direction == "right"
    assert out.plan.music.duck[0].gain_db == -6


def test_whip_recipe_honours_passed_params_and_same_source():
    out = expand_plan(plan(recipes=[use("w", "whip-pair@1", {"a": "c04", "b": "c05"}, {"dir": "left"})]),
                      Library(WHIP_ASSET), env=reference_env())
    assert out.plan.clips[4].transition.direction == "left"
    with pytest.raises(ValueError, match="first clip"):
        expand_plan(plan(recipes=[use("w", "whip-pair@1", {"a": "c02", "b": "c01"})]), Library(WHIP_ASSET),
                    env=reference_env())


def test_set_speed_needs_timing_and_unknown_bindings_fail():
    with pytest.raises(ValueError, match="TimingEnv"):
        expand_plan(plan(recipes=[use("r1", "ramp@1", {"a": "c03"})]), Library(RAMP_ASSET))
    with pytest.raises(ValueError, match="unknown clip"):
        plan(recipes=[use("r1", "ramp@1", {"a": "zz"})])
    with pytest.raises(ValueError, match="bind exactly"):
        expand_plan(plan(recipes=[use("r1", "ramp@1", {"b": "c03"})]), Library(RAMP_ASSET), env=reference_env())


def test_length_changing_trim_is_refused():
    slip = recipe("slip", {"slots": ["a"], "ops": [{"op": "trim", "slot": "a", "in_delta_beats": 1,
                                                    "out_delta_beats": 1}]})
    stretch = recipe("stretch", {"slots": ["a"], "ops": [{"op": "trim", "slot": "a", "out_delta_beats": 1}]})
    out = expand_plan(plan(recipes=[use("s", "slip@1", {"a": "c02"})]), Library(slip), env=reference_env())
    assert out.plan.clips[1].in_s == pytest.approx(12.5)
    with pytest.raises(ExpansionError, match="keep every cut"):
        expand_plan(plan(recipes=[use("s", "stretch@1", {"a": "c02"})]), Library(stretch), env=reference_env())


def test_static_checks_reject_unpinned_uses_and_unknown_names():
    manifest, _ = RAMP_ASSET
    with pytest.raises(ValueError, match="requires"):
        check_macro(Macro.model_validate({"slots": ["a"], "ops": [{"op": "add_effect", "slot": "a",
                                                                   "use": {"ref": "glow@1"}}]}), manifest)
    with pytest.raises(ValueError, match="not allowed"):
        check_macro(Macro.model_validate({"slots": ["a"], "ops": [{"op": "set_camera_hint", "slot": "a",
                                                                   "push_in": "nope * 2"}]}), manifest)
    with pytest.raises(ValueError, match="undeclared slot"):
        Macro.model_validate({"slots": ["a"], "ops": [{"op": "trim", "slot": "b"}]})
    with pytest.raises(ValueError):
        Macro.model_validate({"slots": ["a"], "ops": [{"op": "rm_clip", "slot": "a"}]})


def test_preview_returns_diff_and_span():
    manifest, payload = RAMP_ASSET
    from editz.assetlib.recipes import load_macro
    result = preview_recipe(reference_plan(), load_macro(payload), manifest, {"a": "c03"}, {}, reference_env())
    assert result["ok"] and result["span"] == {"start_s": 4.0, "end_s": 6.0}
    assert {d["path"] for d in result["diff"]} >= {"clips.c03.speed", "clips.c03.out_s", "clips.c03.effects"}


@pytest.mark.parametrize("name", sorted(FORMATS))
def test_seeded_formats_validate(name):
    manifest, payload = builtin_asset(name)
    report = validate_format(manifest, payload)
    assert report["passed"], report["gates"]["G8"]


def test_format_checks_report_each_section_problem():
    manifest, payload = builtin_asset("before-after")
    spec = load_format(payload)
    reel, marks = format_fixture(spec)
    problems, report = check_format(reel, spec, reference_env(), {}, marks)
    assert problems == ["section switch: needs one of the transitions whip, zoom, slide, asset"]
    assert [r["name"] for r in report] == ["before", "switch", "after"]
    swapped = [marks[1], marks[0], marks[2]]
    assert "in this order" in check_format(reel, spec, reference_env(), {}, swapped)[0][0]
    # a section that takes most of the reel misses its share; a gap is reported too
    skewed = [SectionMark(name="before", first="c01", last="c01"), SectionMark(name="switch", first="c02",
                                                                                 last="c02"),
              SectionMark(name="after", first="c03", last="c03")]
    problems, _ = check_format(reference_plan([2.0] * 4), spec, reference_env(), {}, skewed)
    assert any("last section must end" in p for p in problems)
    problems, _ = check_format(reference_plan([8.0, 1.0, 1.0]), spec, reference_env(), {}, skewed)
    assert any(p.startswith("section before: 80% of the reel") for p in problems)


def test_plan_format_is_checked_during_expansion():
    manifest, payload = builtin_asset("before-after")
    spec = load_format(payload)
    reel, marks = format_fixture(spec)
    data = reel.model_dump(mode="json")
    data["format"] = {"ref": "before-after@1"}
    data["sections"] = [m.model_dump(mode="json") for m in marks]
    data["clips"][1]["transition"] = {"type": "dissolve"}
    p = ReelPlan.model_validate_json(json.dumps(data))
    with pytest.raises(ExpansionError) as err:
        expand_plan(p, Library(), env=reference_env())
    assert err.value.problems == ["section switch: needs one of the transitions whip, zoom, slide, asset"]
    data["clips"][1]["transition"] = {"type": "zoom"}
    out = expand_plan(ReelPlan.model_validate_json(json.dumps(data)), Library(), env=reference_env())
    assert out.format["ref"].startswith("before-after@1#") and out.plan.sections == []
    assert out.record()["format"]["sections"][1]["clips"] == ["c02"]


def test_text_free_reel_waives_cue_requirements():
    manifest, payload = builtin_asset("hook-build-peak-outro")
    spec = load_format(payload)
    reel, marks = format_fixture(spec)
    problems, _ = check_format(reel, spec, reference_env(), {}, marks)
    assert not any("cue" in p for p in problems)


def test_recipes_and_formats_are_never_placeholders():
    with pytest.raises(ValueError, match="inline"):
        plan(format={"ref": "new:f1"})


def test_off_grid_in_points_at_ntsc_rates():
    from editz.agents.cuts import SourceInfo
    from editz.assetlib.recipes import TimingEnv
    env = TimingEnv({"ref": SourceInfo(30000 / 1001, 200 * 30)}, 101.0)
    data = reference_plan().model_dump(mode="json")
    data["fps"] = "source"
    data["clips"][2].update(in_s=150.0, out_s=150.0 + 4 * 60 / 101)
    p = ReelPlan.model_validate_json(json.dumps({**data, "recipes": [use("r1", "ramp@1", {"a": "c03"})]}))
    out = expand_plan(p, Library(RAMP_ASSET), env=env)
    assert out.plan.clips[2].speed[0].from_s == 150.0
    assert [t.out_frames for t in env.timings(out.plan)] == [t.out_frames for t in env.timings(p)]


def test_add_sfx_places_a_sound_cue():
    sound = builtin_asset("glow")[0].model_copy(update={"name": "whoosh", "kind": "sound", "engine": "synth"})
    sfx = recipe("swoosh", {"slots": ["a"], "ops": [
        {"op": "add_sfx", "use": {"ref": "whoosh@1"}, "at": "start_a", "align": "peak", "gain_db": -3},
        {"op": "trim", "slot": "a"}]})
    manifest, payload = sfx
    manifest = manifest.model_copy(update={"requires": [f"whoosh@1#{sound.content_sha256}"]})
    from editz.assetlib.canonical import content_sha256 as digest
    manifest = manifest.model_copy(update={"content_sha256": digest(manifest, payload)})
    lib = Library((manifest, payload), (sound, {}))
    out = expand_plan(plan(recipes=[use("s", "swoosh@1", {"a": "c03"})]), lib, env=reference_env())
    cue = out.plan.sfx[0]
    assert cue.at == 4.0 and cue.align == "peak" and cue.gain_db == -3
    assert cue.sound.ref == f"whoosh@1#{sound.content_sha256}"
