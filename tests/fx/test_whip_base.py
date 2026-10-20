"""Authored graphs can extend, but cannot redefine, the native camera whip."""
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest

from editz.assetlib.canonical import canonical_json, content_sha256
from editz.assetlib.models import CostEstimate, Manifest, Provenance
from editz.fx.graph import validate_graph
from editz.fx.render import ValidationConfig, decode_video, prepare_asset, render_asset


def whip_graph(brightness=True):
    graph = {
        "engine": "graph", "base": "whip", "inputs": 2, "frames": "same",
        "nodes": [{"id": "cut", "filter": "blend", "in": ["in0", "in1"],
                   "params": {"all_expr": {"expr": "if(lte(N,4),A,B)"}}}], "out": "cut",
    }
    if brightness:
        graph["nodes"].append({"id": "light", "filter": "eq", "in": ["cut"],
                               "params": {"brightness": {"expr": ".04*sin(n*3.141592653589793/7)"}}})
        graph["out"] = "light"
    return graph


def asset(graph=None):
    payload = {"graph.json": canonical_json(graph or whip_graph())}
    manifest = Manifest(schema_version=1, kind="transition", name="streak-whip", version=1,
                        tier=1, engine="graph", title="Streak whip", description="A native sweep plus light.",
                        cost=CostEstimate(cost_class=1, est_ms_per_frame_1080=1.),
                        content_sha256="0" * 64, created=datetime(2026, 10, 20, tzinfo=UTC),
                        provenance=Provenance(origin="user"))
    return manifest.model_copy(update={"content_sha256": content_sha256(manifest, payload)}), payload


def tiny(**changes):
    return ValidationConfig(width=54, height=96, fps=10., duration=.8, transition_frames=8,
                            cost={"transition_ms": 1e6}, **changes)


def test_base_whip_schema_is_transition_only_and_has_no_camera_controls():
    assert validate_graph(whip_graph(), "transition").base == "whip"
    for changed in ({"base": "zoom"}, {"base": False}, {"yaw": 30}, {"base": {"yaw": 30}}):
        with pytest.raises(ValueError):
            validate_graph(whip_graph() | changed, "transition")
    graph = whip_graph() | {"inputs": 1, "nodes": [
        {"id": "tone", "filter": "eq", "in": ["in0"], "params": {}}], "out": "tone"}
    for kind in ("effect", "filter", "look"):
        with pytest.raises(ValueError, match="base|transition"):
            validate_graph(graph, kind)


def test_xfade_expression_cannot_request_native_base():
    manifest, _ = asset()
    payload = {"expr.json": canonical_json({"expr": "A*(1-p)+B*p", "base": "whip"})}
    manifest = manifest.model_copy(update={"engine": "xfade-expr"})
    manifest.content_sha256 = content_sha256(manifest, payload)
    with pytest.raises(ValueError, match="payload"):
        prepare_asset(manifest, payload, tiny())


def test_whip_base_preview_rejects_odd_length_and_flat_reel_surrogate(tmp_path):
    from editz.fx.render import preview_asset
    manifest, payload = asset()
    with pytest.raises(ValueError, match="even"):
        prepare_asset(manifest, payload, tiny().model_copy(update={"transition_frames": 7}))
    with pytest.raises(ValueError, match="spherical"):
        preview_asset(manifest, payload, tmp_path, config=tiny(), on=(tmp_path / "a.mp4", tmp_path / "b.mp4"))


def test_whip_graph_preview_uses_exact_native_poses_and_swept_baseline(tmp_path):
    from editz.assetlib.builtins import builtin_asset
    manifest, payload = asset()
    authored = render_asset(manifest, payload, tmp_path / "authored", config=tiny())
    baseline = render_asset(manifest, payload, tmp_path / "baseline", config=tiny(), baseline=True)
    native = render_asset(*builtin_asset("whip"), tmp_path / "native", config=tiny())
    actual, _, digest = decode_video(authored.video, tiny())
    native_frames, _, native_digest = decode_video(native.video, tiny())
    base_frames, _, baseline_digest = decode_video(baseline.video, tiny())
    assert len(actual) == 8 and digest != baseline_digest
    assert np.array_equal(base_frames, native_frames)
    assert baseline_digest == native_digest
    assert decode_video(authored.reference.a, tiny())[2] == native_digest
    assert decode_video(authored.reference.b, tiny())[2] == native_digest
    for filename in ("outgoing.cmd", "incoming.cmd"):
        actual_script = list(Path(tmp_path / "authored").rglob(filename))
        native_script = list(Path(tmp_path / "native").rglob(filename))
        assert len(actual_script) == len(native_script) == 1
        assert actual_script[0].read_bytes() == native_script[0].read_bytes()
    assert authored.stats["native_camera_processing_s"] >= 0
    assert authored.stats["trusted_builtin"] is False


def test_whip_extension_real_gates_and_authored_cost_are_not_exempt(tmp_path):
    from editz.fx.validation import validate_asset
    manifest, payload = asset()
    report = validate_asset(manifest, payload, tmp_path / "valid", config=tiny())
    failures = {key: gate for key, gate in report["gates"].items() if key != "G10" and not gate["passed"]}
    assert not failures, failures
    assert report["gates"]["G10"]["status"] == "pending"
    cost = report["gates"]["G9"]["samples"][0]
    assert cost["native_base"] == "whip"
    assert cost["native_camera_processing_s"] >= 0
    assert cost["native_baseline_processing_s"] >= 0
    assert cost["native_ms_per_frame_1080"] == pytest.approx(
        max(cost["native_camera_processing_s"], cost["native_baseline_processing_s"]) *
        1000 / 8 * (1080 * 1920 / (54 * 96)))
    expected = max(0., cost["graph_processing_s"] - cost["baseline_graph_processing_s"]) * \
        1000 / 8 * (1080 * 1920 / (54 * 96))
    assert cost["measured_ms_per_frame_1080"] == pytest.approx(expected)
    costly = manifest.model_copy(update={"cost": CostEstimate(cost_class=4, est_ms_per_frame_1080=2e6),
                                        "provenance": Provenance(origin="builtin")})
    report = validate_asset(costly, payload, tmp_path / "costly", config=tiny())
    assert report["gates"]["G0"]["passed"]
    assert not report["gates"]["G9"]["passed"]
    assert report["gates"]["G9"]["samples"][0].get("status") != "native-camera-baseline"
    assert report["gates"]["G10"]["status"] == "pending"
