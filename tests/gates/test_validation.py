"""Real reference renders and adversarial validation-gate fixtures."""
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil

import numpy as np
import pytest

from editz.assetlib.canonical import canonical_json, content_sha256
from editz.assetlib.models import Constraints, CostEstimate, Manifest, ParamSpec, Provenance
from editz.fx.reference import RenderError, checked, reference_frame, reference_pair
from editz.fx.render import ValidationConfig, decode_video, preview_asset, settings
from editz.fx.validation import (
    black_gate, flicker_gate, frame_gate, frame_stats, numeric_gate,
    parameter_samples, validate_asset,
)

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="real ffmpeg required")


@pytest.fixture
def tiny():
    return ValidationConfig(width=64, height=96, fps=6, duration=1, transition_frames=6,
                            cost={"effect_ms": 1e6, "filter_ms": 1e6, "transition_ms": 1e6})


def asset(filter_name="eq", node_params=None, *, kind="effect", constraints=None, params=None):
    graph = {"engine": "graph", "inputs": 1, "frames": "same", "nodes": [
        {"id": "n", "filter": filter_name, "params": node_params or {}, "in": ["in0"]}], "out": "n"}
    payload = {"graph.json": canonical_json(graph)}
    manifest = Manifest(schema_version=1, kind=kind, name="gate-fixture", version=1, tier=1,
                        engine="graph", title="Gate fixture", description="Synthetic gate fixture.",
                        params=params or {}, constraints=constraints or Constraints(),
                        cost=CostEstimate(cost_class=1, est_ms_per_frame_1080=1.),
                        content_sha256="0"*64, created=datetime(2026, 10, 20, tzinfo=timezone.utc),
                        provenance=Provenance(origin="user"))
    return rehash(manifest, payload), payload


def rehash(manifest, payload):
    return manifest.model_copy(update={"content_sha256": content_sha256(manifest, payload)})


def transition(expression="A*(1-p)+B*p"):
    manifest, _ = asset()
    payload = {"expr.json": canonical_json({"engine": "xfade-expr", "expr": expression})}
    manifest = manifest.model_copy(update={"kind": "transition", "engine": "xfade-expr"})
    return rehash(manifest, payload), payload


def technical_pass(report):
    failures = {key: value for key, value in report["gates"].items() if key != "G10" and not value["passed"]}
    assert not failures, failures


def test_reference_frames_are_deterministic_and_contain_motion():
    a = reference_frame(64, 96, 0, 6)
    assert a.shape == (96, 64, 3)
    assert a.dtype == np.uint8
    assert np.array_equal(a, reference_frame(64, 96, 0, 6))
    assert not np.array_equal(a, reference_frame(64, 96, 5, 6))
    assert not np.array_equal(a, reference_frame(64, 96, 0, 6, 1))
    assert a.min() > 0 and a.max() < 255


def test_reference_cache_is_checked_and_repeatable(tmp_path, tiny):
    first = reference_pair(tmp_path, width=64, height=96, fps=6, duration=1)
    second = reference_pair(tmp_path, width=64, height=96, fps=6, duration=1)
    assert first == second
    pixels, probe, digest = decode_video(first.a, tiny)
    assert len(pixels) == 6 and probe["width"] == 64
    first.a.write_bytes(b"corrupt")
    repaired = reference_pair(tmp_path, width=64, height=96, fps=6, duration=1)
    assert repaired.data_sha256 == first.data_sha256


def test_process_deadlines_and_output_caps_fail_closed():
    with pytest.raises(RenderError, match="124"):
        checked(["ffmpeg"], run=lambda *args: (124, b"", "timed out"))
    with pytest.raises(RenderError, match="output"):
        checked(["ffprobe"], max_output=1, run=lambda *args: (0, b"xx", ""))


def test_graph_actual_gates_pass_and_g10_stays_pending(tmp_path, tiny):
    manifest, payload = asset()
    report = validate_asset(manifest, payload, tmp_path, config=tiny)
    technical_pass(report)
    assert report["passed"] is False
    assert report["gates"]["G10"]["status"] == "pending"
    assert report["flags"] == []
    assert report["gates"]["G8"]["skipped"] == "not-applicable"
    assert Path(report["preview"]["sheet"]).read_bytes().startswith(b"\x89PNG")
    assert json.loads((tmp_path/"validation.json").read_text())["content_sha256"] == manifest.content_sha256


@pytest.mark.parametrize("filter_name", ["eq", "movie"])
def test_validation_report_records_tool_versions_on_success_and_static_failure(tmp_path, tiny, filter_name):
    from editz import __version__
    from editz.fx.cost import _ffmpeg_version
    from editz.fx.render import RENDER_VERSION
    report = validate_asset(*asset(filter_name), tmp_path, config=tiny)
    assert report["gates"]["G0"]["passed"] is (filter_name == "eq")
    saved = json.loads((tmp_path / "validation.json").read_text())
    for value in (report, saved):
        assert value["editz_version"] == __version__
        assert value["ffmpeg_version"] == _ffmpeg_version()
        assert value["render_version"] == RENDER_VERSION


def test_effect_cannot_hide_flicker_with_a_transition_flash_window(tmp_path, tiny):
    manifest, payload = asset(node_params={"brightness": {"expr": ".2*cos(t*18.8495559215)"}},
                              constraints=Constraints(flash_window=(0., 1.)))
    report = validate_asset(manifest, payload, tmp_path, config=tiny)
    assert not report["gates"]["G5"]["passed"]


def test_xfade_endpoints_and_real_qa(tmp_path, tiny):
    manifest, payload = transition()
    seen = []
    def qa(item, preview, report):
        seen.append(preview.sheet)
        return {"passed": True, "reason": "injected reviewer checked the sheet"}
    report = validate_asset(manifest, payload, tmp_path, config=tiny, qa=qa)
    technical_pass(report)
    assert report["passed"] and seen
    assert min(report["gates"]["G6"]["samples"][0]["psnr_db"]) >= 30


@pytest.mark.parametrize("name", ["cut", "dissolve", "slide", "zoom", "blur", "glow", "grain", "flash", "vignette-pulse"])
def test_package_native_assets_render_and_measure_all_gates(name, tmp_path, tiny):
    from editz.assetlib.builtins import builtin_asset
    manifest, payload = builtin_asset(name)
    report = validate_asset(manifest, payload, tmp_path/name, config=tiny)
    assert report["gates"]["G0"]["passed"]
    assert report["gates"]["G1"]["passed"], report
    assert report["gates"]["G2"]["passed"], report
    assert report["gates"]["G7"]["passed"], report
    assert report["gates"]["G9"]["samples"]
    assert report["gates"]["G10"]["status"] == "package-baseline"


def test_g0_rejects_unsafe_and_unsupported_payloads(tmp_path, tiny):
    manifest, payload = asset("movie", {"filename": "/etc/passwd"})
    report = validate_asset(manifest, payload, tmp_path/"unsafe", config=tiny)
    assert report["gates"]["G0"]["passed"] is False
    assert report["gates"]["G1"]["status"] == "not-run"
    manifest = manifest.model_copy(update={"kind": "sound", "engine": "synth"})
    manifest = rehash(manifest, payload)
    assert not validate_asset(manifest, payload, tmp_path/"sound", config=tiny)["gates"]["G0"]["passed"]


def test_g1_records_a_real_renderer_failure(tmp_path, tiny, monkeypatch):
    import editz.fx.validation as module
    def failed(*args, **kwargs):
        raise RenderError("process failed (124): timeout")
    monkeypatch.setattr(module, "render_asset", failed)
    report = module.validate_asset(*asset(), tmp_path, config=tiny)
    assert not report["gates"]["G1"]["passed"]
    assert "124" in report["gates"]["G1"]["samples"][0]["reason"]
    assert not report["passed"]


def test_g2_detects_real_frame_count_change(tmp_path, tiny, monkeypatch):
    import editz.fx.render as module
    original = module._lines
    def shortened(*args):
        lines = original(*args)
        return [line.replace("[out]", "[beforetrim]") for line in lines] + ["[beforetrim]trim=end_frame=3[out]"]
    monkeypatch.setattr(module, "_lines", shortened)
    report = validate_asset(*asset(), tmp_path, config=tiny)
    assert report["gates"]["G1"]["passed"]
    assert not report["gates"]["G2"]["passed"]


def test_g3_detects_new_black_output(tmp_path, tiny):
    report = validate_asset(*asset("geq", {"lum": {"expr": "0"}, "cb": {"expr": "128"},
                                                  "cr": {"expr": "128"}}), tmp_path, config=tiny)
    assert report["gates"]["G1"]["passed"]
    assert not report["gates"]["G3"]["passed"]


def test_g4_detects_full_white_clipping(tmp_path, tiny):
    report = validate_asset(*asset("geq", {"r": {"expr": "255"}, "g": {"expr": "255"},
                                                  "b": {"expr": "255"}}), tmp_path, config=tiny)
    assert report["gates"]["G1"]["passed"]
    assert not report["gates"]["G4"]["passed"]
    assert not numeric_gate({"finite": False}, [])["passed"]


@pytest.mark.parametrize("value", [0, 1, 2, 253, 254, 255])
def test_g4_counts_clipping_after_eight_bit_conversion_rounding(value):
    output = frame_stats([np.full((4, 4, 3), value, dtype=np.uint8)])
    reference = frame_stats([np.full((4, 4, 3), 128, dtype=np.uint8)])
    assert not numeric_gate(output, [reference])["passed"]
    assert numeric_gate(output, [output])["passed"]


@pytest.mark.parametrize("value", [3, 16, 128, 235, 252])
def test_g4_preserves_values_outside_endpoint_rounding_tolerance(value):
    output = frame_stats([np.full((4, 4, 3), value, dtype=np.uint8)])
    reference = frame_stats([np.full((4, 4, 3), 128, dtype=np.uint8)])
    assert numeric_gate(output, [reference])["passed"]


def test_g5_detects_midtone_flicker(tmp_path, tiny):
    report = validate_asset(*asset("eq", {"brightness": {"expr": ".2*cos(t*18.8495559215)"}}),
                            tmp_path, config=tiny)
    assert report["gates"]["G1"]["passed"]
    assert not report["gates"]["G5"]["passed"]


def test_g6_detects_wrong_transition_endpoint(tmp_path, tiny):
    report = validate_asset(*transition("A"), tmp_path, config=tiny)
    assert report["gates"]["G1"]["passed"]
    assert not report["gates"]["G6"]["passed"]


def test_g7_compares_actual_second_decode(tmp_path, tiny, monkeypatch):
    import editz.fx.validation as module
    original = module.render_asset
    def changing(manifest, payload, directory, **kwargs):
        if Path(directory).name == "repeat":
            kwargs["config"] = kwargs["config"].model_copy(update={"seed": 1})
        return original(manifest, payload, directory, **kwargs)
    monkeypatch.setattr(module, "render_asset", changing)
    report = module.validate_asset(*asset("noise", {"strength": 10}), tmp_path, config=tiny)
    assert report["gates"]["G1"]["passed"]
    assert not report["gates"]["G7"]["passed"]


def test_g9_rejects_estimated_cost(tmp_path, tiny):
    tiny.cost = tiny.cost.model_copy(update={"effect_ms": .1})
    report = validate_asset(*asset(), tmp_path, config=tiny)
    assert report["gates"]["G1"]["passed"]
    assert not report["gates"]["G9"]["passed"]
    assert report["gates"]["G9"]["samples"][0]["measured_ms_per_frame_1080"] >= 0


def test_identity_parameters_are_actually_rendered(tmp_path, tiny):
    manifest, payload = asset("eq", {"brightness": {"param": "gain"}},
                             params={"gain": ParamSpec(type="number", default=.05, min=0., max=.1)},
                             constraints=Constraints(identity_at={"gain": 0.}))
    report = validate_asset(manifest, payload, tmp_path, config=tiny)
    technical_pass(report)
    assert len(report["gates"]["G6"]["samples"]) == 3
    assert report["gates"]["G6"]["samples"][0]["minimum_psnr_db"] >= 30


def test_parameter_corners_are_bounded_deterministic_and_cover_extrema():
    manifest, _ = asset(params={f"p{i}": ParamSpec(type="number", default=.5, min=0., max=1.) for i in range(12)})
    samples = parameter_samples(manifest)
    assert samples == parameter_samples(manifest)
    assert len(samples) <= 9
    for name in manifest.params:
        assert {0., .5, 1.} <= {sample[name] for sample in samples}


def test_default_size_preview_smoke(tmp_path):
    preview = preview_asset(*asset(), tmp_path)
    assert preview.video.is_file()
    assert preview.still.read_bytes().startswith(b"\x89PNG")
    assert preview.sheet.read_bytes().startswith(b"\x89PNG")
    frames, probe, _ = decode_video(preview.video, settings())
    assert frames.shape == (120, 960, 540, 3)
    assert probe["pix_fmt"] == "yuv420p"


def test_g0_rejects_duplicate_json_keys(tmp_path, tiny):
    manifest, payload = asset()
    original = payload["graph.json"]
    payload["graph.json"] = original.replace(b'"inputs":1', b'"inputs":2,"inputs":1')
    report = validate_asset(rehash(manifest, payload), payload, tmp_path, config=tiny)
    assert not report["gates"]["G0"]["passed"]
    assert "duplicate" in report["gates"]["G0"]["reason"]


def test_g0_rejects_animatable_metadata_on_static_options(tmp_path, tiny):
    manifest, payload = asset("gblur", {"sigma": {"param": "sigma"}},
                             params={"sigma": ParamSpec(type="number", default=1., min=.1, max=2., animatable=True)})
    report = validate_asset(manifest, payload, tmp_path, config=tiny)
    assert not report["gates"]["G0"]["passed"]
    assert "animat" in report["gates"]["G0"]["reason"]


def look_asset(*, migrated=False):
    from editz.library import Entry
    from editz.looks import Look
    from editz.lut import cube_text, identity_grid, sha256_text
    manifest, _ = asset()
    look = Look(name="legacy-look")
    payload = {"look.json": look.model_dump_json().encode()}
    manifest = manifest.model_copy(update={"kind": "look", "engine": "look"})
    if migrated:
        table = identity_grid(3).reshape(3, 3, 3, 3) * .9 + .05
        text = cube_text(table, "Legacy")
        entry = Entry(look=look, lut_size=3, cube="legacy-look.cube",
                      cube_sha256=sha256_text(text), filter="legacy metadata is never executed")
        payload |= {"look.cube": text.replace("\n", "\r\n").encode(),
                    "legacy-entry.json": entry.model_dump_json().encode()}
        manifest = manifest.model_copy(update={"provenance": Provenance(origin="migrated")})
    return rehash(manifest, payload), payload


def test_new_look_is_generated_and_rendered_locally(tmp_path, tiny):
    report = validate_asset(*look_asset(), tmp_path, config=tiny)
    technical_pass(report)
    assert list(tmp_path.rglob("generated.cube"))


def test_migrated_look_renders_verified_original_cube(tmp_path, tiny):
    manifest, payload = look_asset(migrated=True)
    report = validate_asset(manifest, payload, tmp_path/"valid", config=tiny)
    technical_pass(report)
    payload["look.cube"] += b"# changed bytes\r\n"
    report = validate_asset(rehash(manifest, payload), payload, tmp_path/"bad", config=tiny)
    assert not report["gates"]["G0"]["passed"]
    assert "sha" in report["gates"]["G0"]["reason"].lower()


@pytest.mark.parametrize("budget,passed", [(False, False), (True, True)])
def test_qa_budget_skip_requires_explicit_exhaustion(tmp_path, tiny, budget, passed):
    report = validate_asset(*asset(), tmp_path, config=tiny,
                            qa=lambda *args: {"passed": True, "skipped": "budget", "budget_exhausted": budget})
    assert report["passed"] is passed
    assert ("qa-skipped" in report["flags"]) is passed


def test_measured_cost_overrun_is_rejected(tmp_path, tiny, monkeypatch):
    import editz.fx.validation as module
    original = module.render_asset
    def slow(manifest, payload, directory, **kwargs):
        result = original(manifest, payload, directory, **kwargs)
        if not kwargs.get("baseline"):
            result.stats["processing_s"] = 1000.
        return result
    monkeypatch.setattr(module, "render_asset", slow)
    report = module.validate_asset(*asset(), tmp_path, config=tiny)
    assert not report["gates"]["G9"]["passed"]
    assert "measured" in report["gates"]["G9"]["samples"][0]["reason"]


def svg_asset(*, text=False):
    manifest, _ = asset()
    spec = {"version": 1, "name": "shape", "width": 320., "height": 120.}
    body = ('<text x="10" y="80" font-family="{{font_display}}" font-size="60">Hello</text>'
            if text else '<rect x="5" y="5" width="300" height="100" fill="#bb5522"/>')
    svg = '<svg xmlns="http://www.w3.org/2000/svg" width="320" height="120">' + body + "</svg>"
    payload = {"template.json": canonical_json(spec), "template.svg": svg.encode()}
    manifest = manifest.model_copy(update={"kind": "graphic", "engine": "svg"})
    return rehash(manifest, payload), payload


def test_svg_static_template_uses_sanitized_overlay(tmp_path, tiny):
    report = validate_asset(*svg_asset(), tmp_path, config=tiny)
    technical_pass(report)
    assert list(tmp_path.rglob("graphic.png"))


def test_svg_text_requires_explicit_font_files(tmp_path, tiny):
    from tests.fontfix import make_font
    font = make_font(tmp_path/"preview.ttf")
    missing = validate_asset(*svg_asset(text=True), tmp_path/"missing", config=tiny)
    assert not missing["gates"]["G0"]["passed"]
    cfg = tiny.model_copy(update={"font_display": font, "font_body": font})
    report = validate_asset(*svg_asset(text=True), tmp_path/"fonts", config=cfg)
    technical_pass(report)


def test_svg_scripts_fail_g0(tmp_path, tiny):
    manifest, payload = svg_asset()
    payload["template.svg"] = payload["template.svg"].replace(b"</svg>", b"<script>alert(1)</script></svg>")
    report = validate_asset(rehash(manifest, payload), payload, tmp_path, config=tiny)
    assert not report["gates"]["G0"]["passed"]


def test_graph_look_is_baked_through_hald(tmp_path, tiny):
    report = validate_asset(*asset("eq", {"brightness": .05}, kind="look"), tmp_path, config=tiny)
    technical_pass(report)
    assert list(tmp_path.rglob("generated.cube"))


def test_preview_on_actual_video_is_separate_from_validation(tmp_path, tiny):
    refs = reference_pair(tmp_path/"source", width=64, height=96, fps=6, duration=1)
    result = preview_asset(*asset(), tmp_path/"preview", config=tiny, on=refs.b)
    pixels, _, _ = decode_video(result.video, tiny)
    original, _, _ = decode_video(refs.b, tiny)
    assert np.mean(np.abs(pixels.astype(float) - original.astype(float))) < 3
    with pytest.raises(RenderError, match="two"):
        preview_asset(*transition(), tmp_path/"single-transition", config=tiny, on=refs.a)


def test_cut_discontinuity_is_compared_with_original_input_timeline(tmp_path, tiny):
    from editz.assetlib.builtins import builtin_asset
    report = validate_asset(*builtin_asset("cut"), tmp_path, config=tiny)
    assert report["gates"]["G5"]["passed"], report["gates"]["G5"]


def test_declared_flash_window_covers_deltas_crossing_its_boundary():
    output = {"luma": [170., 120., 120., 120.], "temporal_ssim": [.5, 1., 1.]}
    source = {"luma": [120.] * 4, "temporal_ssim": [1.] * 3}
    assert not flicker_gate(output, [source])["passed"]
    assert flicker_gate(output, [source], (0., .03))["passed"]


@pytest.mark.parametrize("name", ["push-in", "whip"])
def test_camera_primitives_execute_native_renderer(name, tmp_path, tiny):
    from editz.assetlib.builtins import builtin_asset
    report = validate_asset(*builtin_asset(name), tmp_path, config=tiny)
    for gate in ("G0", "G1", "G2", "G7"):
        assert report["gates"][gate]["passed"], (gate, report)


@pytest.mark.parametrize("name", ["flash", "vignette-pulse"])
def test_native_intent_masks_are_narrow_and_report_measured_spikes(name, tmp_path, tiny):
    from editz.assetlib.builtins import builtin_asset
    cfg = tiny.model_copy(update={"fps": 30., "duration": 1.})
    report = validate_asset(*builtin_asset(name), tmp_path, config=cfg)
    gate = report["gates"]["G5"]
    assert gate["passed"], gate
    sample = gate["samples"][0]
    assert sample["waived_luma_frames"]
    assert len(sample["intentional_frames"]) < 6
    assert sample["exception"] == f"package-native-{name}"


def test_authored_native_flash_equivalent_gets_no_intent_waiver(tmp_path, tiny):
    cfg = tiny.model_copy(update={"fps": 30., "duration": 1.})
    report = validate_asset(*asset("eq", {"brightness": {"expr": ".16*max(0,1-t/.12)"}}),
                            tmp_path, config=cfg)
    assert not report["gates"]["G5"]["passed"]
    assert "exception" not in report["gates"]["G5"]["samples"][0]


def test_off_beat_spikes_are_not_waived():
    source = {"luma": [120.] * 30, "temporal_ssim": [1.] * 29}
    output = {"luma": [120.] * 30, "temporal_ssim": [1.] * 29}
    output["luma"][8] = 180.
    gate = flicker_gate(output, [source], intentional_frames={1, 15, 16})
    assert not gate["passed"]
    assert gate["luma_frames"] == [8, 9]


def test_graph_look_materializes_verified_cube_without_trusting_manifest_hash(tmp_path, tiny):
    from editz.fx.render import bake_graph_look
    manifest, payload = asset("eq", {"brightness": .05}, kind="look")
    cube = bake_graph_look(manifest.model_copy(update={"content_sha256": "0"*64}), payload, config=tiny)
    assert cube == bake_graph_look(manifest, payload, config=tiny)
    assert b"LUT_3D_SIZE 33" in cube
    frozen = payload | {"look.cube": cube}
    report = validate_asset(rehash(manifest, frozen), frozen, tmp_path/"valid", config=tiny)
    technical_pass(report)
    corrupted_cube = cube.replace(b"1.000000", b"0.900000", 1)
    assert corrupted_cube != cube
    corrupt = payload | {"look.cube": corrupted_cube}
    report = validate_asset(rehash(manifest, corrupt), corrupt, tmp_path/"invalid", config=tiny)
    assert not report["gates"]["G0"]["passed"]
    assert "cube" in report["gates"]["G0"]["reason"]


def test_graph_looks_reject_tunable_parameters(tmp_path, tiny):
    manifest, payload = asset("eq", {"brightness": {"param": "gain"}}, kind="look",
                             params={"gain": ParamSpec(type="number", default=.05, min=0., max=.1)})
    report = validate_asset(manifest, payload, tmp_path, config=tiny)
    assert not report["gates"]["G0"]["passed"]
    assert "tunabl" in report["gates"]["G0"]["reason"]


@pytest.mark.parametrize("control", ["agent", "checkpoint", "budget"])
def test_qa_scheduling_exceptions_propagate_with_technical_report_saved(control, tmp_path, tiny):
    from editz.agents.interactive import AwaitingAgent, AwaitingCheckpoint
    from editz.agents.usage import BudgetExceeded
    error = {"agent": AwaitingAgent({"agent": "qa", "stage": "asset"}),
             "checkpoint": AwaitingCheckpoint({"checkpoint": "asset"}),
             "budget": BudgetExceeded("budget exhausted")}[control]
    def qa(*args):
        raise error
    with pytest.raises(type(error)):
        validate_asset(*asset(), tmp_path, config=tiny, qa=qa)
    saved = json.loads((tmp_path/"validation.json").read_text())
    technical_pass(saved)
    assert not saved["gates"]["G10"]["passed"]


def test_nonfinite_qa_output_fails_closed(tmp_path, tiny):
    report = validate_asset(*asset(), tmp_path, config=tiny,
                            qa=lambda *args: {"passed": True, "score": float("nan")})
    assert not report["gates"]["G10"]["passed"]
    assert not report["passed"]


def test_decoded_scratch_is_removed_while_pixels_remain_readable(tmp_path, tiny):
    refs = reference_pair(tmp_path, width=64, height=96, fps=6, duration=1)
    pixels, _, _ = decode_video(refs.a, tiny)
    assert not refs.a.with_suffix(".rgb").exists()
    assert pixels.shape == (6, 96, 64, 3)
    assert 0 < pixels.mean() < 255


def test_namespaced_svg_text_still_requires_fonts(tmp_path, tiny):
    manifest, payload = svg_asset(text=True)
    payload["template.svg"] = payload["template.svg"].replace(b"<text", b'<s:text xmlns:s="http://www.w3.org/2000/svg"').replace(b"</text>", b"</s:text>").replace(b'font-family="{{font_display}}" ', b"")
    report = validate_asset(rehash(manifest, payload), payload, tmp_path, config=tiny)
    assert not report["gates"]["G0"]["passed"]
    assert "font" in report["gates"]["G0"]["reason"]


def test_frame_constraints_cannot_exceed_reference_duration(tmp_path, tiny):
    manifest, payload = asset(constraints=Constraints(min_frames=25))
    report = validate_asset(manifest, payload, tmp_path, config=tiny)
    assert not report["gates"]["G0"]["passed"]


@pytest.mark.parametrize("name", ["push-in", "whip"])
def test_native_camera_cost_compatibility_keeps_measurements(name, tmp_path, tiny, monkeypatch):
    from editz.assetlib.builtins import builtin_asset
    import editz.fx.validation as module
    original = module.render_asset
    def slow(manifest, payload, directory, **kwargs):
        result = original(manifest, payload, directory, **kwargs)
        if not kwargs.get("baseline"):
            result.stats["processing_s"] = 1000.
        return result
    monkeypatch.setattr(module, "render_asset", slow)
    manifest, payload = builtin_asset(name)
    report = validate_asset(manifest, payload, tmp_path, config=tiny)
    cost = report["gates"]["G9"]["samples"][0]
    assert cost["passed"]
    assert cost["budget_passed"] is False
    assert cost["status"] == "native-camera-baseline"
    assert cost["measured_ms_per_frame_1080"] > 1e6
    forged = manifest.model_copy(update={"description": "same hash, untrusted origin", "provenance": Provenance(origin="user")})
    report = validate_asset(forged, payload, tmp_path/"untrusted", config=tiny)
    assert not report["gates"]["G0"]["passed"]
    altered = manifest.model_copy(update={"constraints": Constraints(max_frames=29)})
    altered = rehash(altered, payload)
    assert altered.content_sha256 != manifest.content_sha256
    report = validate_asset(altered, payload, tmp_path/"altered", config=tiny)
    assert not report["gates"]["G0"]["passed"]


def test_many_parameter_samples_use_balanced_seeded_strata():
    from collections import Counter
    manifest, _ = asset(params={f"p{i}": ParamSpec(type="number", default=.5, min=0., max=1.) for i in range(5)})
    samples = parameter_samples(manifest)
    assert len(samples) == 9
    for name in manifest.params:
        assert Counter(sample[name] for sample in samples) == {0.: 3, .5: 3, 1.: 3}


@pytest.mark.parametrize("name", ["flash", "vignette-pulse"])
def test_native_intent_previews_match_legacy_decoded_pixels(name, tmp_path, tiny):
    from editz.assetlib.builtins import builtin_asset
    from editz.edit import Effects
    from editz.effects import chain as legacy_chain
    from editz.fx.render import render_asset
    from editz.raster import ffmpeg_argv
    cfg = tiny.model_copy(update={"fps": 30., "duration": 1.})
    rendered = render_asset(*builtin_asset(name), tmp_path/"asset", config=cfg)
    expected = tmp_path/"legacy.mp4"
    filters = legacy_chain(Effects(**{name.replace("-", "_"): True}), 0, 0,
                           [0., .5, 1., 1.5, 2., 2.5, 3., 3.5], 120., cfg.width, "0")
    graph = ["[0:v]settb=1/30,setpts=PTS-STARTPTS,format=yuv444p[r0]", *filters,
             "[c0]format=yuv420p[out]"]
    checked(ffmpeg_argv("-filter_complex_threads", "1", "-threads", "1", "-i", str(rendered.reference.a),
                       "-filter_complex", ";".join(graph), "-map", "[out]", "-an", "-c:v", "libx264",
                       "-preset", "ultrafast", "-qp", "0", "-threads", "1", "-pix_fmt", "yuv420p",
                       "-video_track_timescale", "90000", str(expected)))
    assert decode_video(rendered.video, cfg)[2] == decode_video(expected, cfg)[2]


def test_fractional_fps_respects_four_second_reference_bound(tmp_path, tiny):
    from editz.fx.render import context_for
    cfg = tiny.model_copy(update={"fps": 29.97, "duration": 4.})
    context = context_for(asset()[0], cfg)
    assert context.duration <= 4.
    refs = reference_pair(tmp_path, width=64, height=96, fps=29.97, duration=4.)
    assert refs.frames == context.frames == 119
