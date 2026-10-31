"""Text-style kind (#88): whitelisted ASS override programs, refs in CueStyle.animation, built-in seeds."""
import json
from types import SimpleNamespace

import pytest

from editz.ass import Event, Laid, document, style_for
from editz.assetlib.builtins import TEXT_STYLES, builtin_asset
from editz.assetlib.canonical import canonical_json, content_sha256
from editz.assetlib.expand import expand_plan
from editz.assetlib.models import CostEstimate, Manifest, Provenance
from editz.assetlib.textstyle import Program, TextStyleSpec, compile_event, text_programs, validate_text_style
from editz.edit import ReelPlan

LAID = Laid(["HELLO WORLD"], 5, 540.0, 960.0, (240.0, 900.0, 840.0, 1020.0), True, False, 100)
RISE = {"animation": {"keyframes": [
    {"t_ms": 0, "tags": {"alpha": 255, "fscx": 80, "fscy": 80, "move": [0, 40], "clip": {"y0": 1.0}}},
    {"t_ms": 300, "tags": {"alpha": 0, "fscx": 100, "fscy": 100, "move": [0, 0], "clip": {"y0": 0.0}},
     "accel": 0.5}]}, "preset": "shadow"}


def style_asset(name="rise", spec=RISE):
    raw = json.dumps(spec).encode() if "NaN" in json.dumps(spec) else canonical_json(spec)
    payload = {"style.json": raw}
    manifest = Manifest(schema_version=1, kind="text-style", name=name, version=1, tier=1, engine="ass", title=name,
                        description=name, cost=CostEstimate(cost_class=1, est_ms_per_frame_1080=0.),
                        content_sha256="0" * 64, created=__import__("datetime").datetime(2026, 10, 31),
                        provenance=Provenance(origin="user"))
    return manifest.model_copy(update={"content_sha256": content_sha256(manifest, payload)}), payload


def test_program_compiles_to_bounded_override_tags():
    spec = TextStyleSpec.model_validate_json(json.dumps(RISE))
    tags, text = compile_event(spec.animation, LAID, 1.0)
    assert tags == (r"\move(540,1000,540,960,0,300)\fscx80\fscy80\alpha&HFF&\clip(240,1020,840,1020)"
                    r"\t(0,300,0.5,\fscx100\fscy100\alpha&H00&\clip(240,900,840,1020))")
    assert text == "HELLO WORLD"


def test_per_word_programs_are_staggered():
    program = Program.model_validate({"per": "word", "stagger_ms": 100, "keyframes": [
        {"t_ms": 0, "tags": {"alpha": 255}}, {"t_ms": 120, "tags": {"alpha": 0}}]})
    tags, text = compile_event(program, LAID, 1.0)
    assert tags == r"\pos(540,960)"
    assert text == r"{\alpha&HFF&\t(0,120,\alpha&H00&)}HELLO {\alpha&HFF&\t(100,220,\alpha&H00&)}WORLD"


def test_document_uses_the_program():
    program = TextStyleSpec.model_validate_json(json.dumps(RISE)).animation
    doc = document((1080, 1920), {"hook0": ("Font", 100, True, style_for("outline", 100, "#FFFFFF", "#000000"))},
                   [Event("hook0", LAID, 0.0, 2.0, "none", (), program, 1.0)])
    assert r"{\an5\move(540,1000,540,960,0,300)" in doc


@pytest.mark.parametrize("hostile", [
    {"keyframes": [{"t_ms": 0, "tags": {"p": 1}}]},  # drawing mode is not a tag here
    {"keyframes": [{"t_ms": 0, "tags": {"fn": "Comic"}}]},  # fonts come from the reel's pair
    {"keyframes": [{"t_ms": 0, "tags": {"r": True}}]},
    {"keyframes": [{"t_ms": 0, "tags": {"fscx": "100}\\p1{"}}]},  # no strings anywhere
    {"keyframes": [{"t_ms": 0, "tags": {"fscx": 1e9}}]},
    {"keyframes": [{"t_ms": 0, "tags": {"alpha": -1}}]},
    {"keyframes": [{"t_ms": 0, "tags": {"blur": float("nan")}}]},
    {"keyframes": [{"t_ms": 100, "tags": {}}, {"t_ms": 50, "tags": {}}]},
    {"keyframes": [{"t_ms": i, "tags": {}} for i in range(13)]},
    {"keyframes": [{"t_ms": 0, "tags": {}}], "raw": "{\\p1}m 0 0 l 100 0"},
    {"per": "word", "keyframes": [{"t_ms": 0, "tags": {"move": [0, 10]}}]},
    {"keyframes": [{"t_ms": 0, "tags": {"clip": {"x0": 0.8, "x1": 0.2}}}]},
])
def test_security_corpus_fails_at_g0(hostile):
    manifest, payload = style_asset(spec={"animation": hostile})
    report = validate_text_style(manifest, payload)
    assert not report["passed"] and not report["gates"]["G0"]["passed"]


def test_builtins_validate_and_lower_to_native_presets():
    assert len(TEXT_STYLES) == 7
    for name in TEXT_STYLES:
        assert validate_text_style(*builtin_asset(name))["passed"]


class Library:
    def __init__(self, *assets):
        self.assets = {f"{m.name}@{m.version}": (m, p) for m, p in assets}
        for name in TEXT_STYLES:
            self.assets[f"{name}@1"] = builtin_asset(name)

    def get(self, ref, **_):
        base = ref.partition("#")[0]
        manifest, payload = self.assets[base]
        return SimpleNamespace(manifest=manifest, ref=f"{base}#{manifest.content_sha256}", payload=lambda: payload)


def plan(styles):
    return ReelPlan.model_validate_json(json.dumps({
        "version": 1, "clips": [{"id": "a", "source": "s", "in_s": 0, "out_s": 2}], "music": {"track": "t"},
        "styles": styles, "fonts": {"display": "D", "body": "B"},
        "cues": [{"role": "hook", "text": "HI", "start_s": 0, "end_s": 1, "style": "big"}]}))


def test_style_refs_resolve_lower_and_fill_defaults():
    lib = Library(style_asset())
    out = expand_plan(plan({"big": {"font": "display", "animation": "text-bounce@1"}}), lib)
    assert out.plan.styles["big"].animation == "bounce"
    out = expand_plan(plan({"big": {"font": "display", "animation": "rise@1", "size": 150}}), lib)
    style = out.plan.styles["big"]
    assert style.animation.startswith("rise@1#") and style.preset == "shadow" and style.size == 150
    from editz.assetlib.rendering import assets_by_ref
    assert list(text_programs(assets_by_ref(out))) == [style.animation]
    with pytest.raises(ValueError, match="kind"):
        expand_plan(plan({"big": {"font": "display", "animation": "rise@1"}}),
                    Library((builtin_asset("glow")[0].model_copy(update={"name": "rise"}), {})))
