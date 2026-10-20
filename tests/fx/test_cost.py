import shutil
import pytest

from editz.assetlib.models import CostEstimate
from editz.fx.cost import CostCaps, estimate_graph, estimate_xfade, check_cost, plan_cost, calibrate, load_calibration
from editz.fx.graph import RenderContext


def graph(name='eq', params=None):
    return {'engine': 'graph', 'inputs': 1, 'frames': 'same', 'nodes': [
        {'id': 'a', 'filter': name, 'params': params or {}, 'in': ['in0']}], 'out': 'a'}


def ctx():
    return RenderContext(width=1080, height=1920, fps=30, frames=30)


def test_cost_adds_nodes_and_tracks_temporal_memory():
    single = estimate_graph(graph(), context=ctx())
    payload = graph()
    payload['nodes'].append({'id': 'b', 'filter': 'eq', 'params': {}, 'in': ['a']})
    payload['out'] = 'b'
    assert estimate_graph(payload, context=ctx()).est_ms_per_frame_1080 == 2 * single.est_ms_per_frame_1080
    temporal = estimate_graph(graph('tmix', {'frames': 7}), context=ctx())
    assert temporal.cost_class == 3 and temporal.temporal_frames == 7
    assert estimate_graph(graph('lagfun', {'decay': .99}), context=ctx()).temporal_frames > 8


def test_pixel_expressions_raise_cost_and_xfade_is_class_four():
    simple = estimate_graph(graph('geq', {'lum': {'expr': 'lum'}}), context=ctx())
    heavy = estimate_graph(graph('geq', {'lum': {'expr': 'lum+sin(X)+cos(Y)+pow(N,2)'}}), context=ctx())
    assert heavy.est_ms_per_frame_1080 > simple.est_ms_per_frame_1080
    assert simple.cost_class == 4
    assert estimate_xfade('A*(1-p)+B*p', context=ctx()).cost_class == 4


def test_estimated_and_measured_costs_are_both_capped():
    for estimated, measured in ((41, 1), (1, 41)):
        with pytest.raises(ValueError, match='cost'):
            check_cost(CostEstimate(cost_class=1, est_ms_per_frame_1080=estimated,
                                    measured_ms_per_frame_1080=measured), 'effect')
    estimate = CostEstimate(cost_class=1, est_ms_per_frame_1080=30)
    check_cost(estimate, 'filter')
    with pytest.raises(ValueError):
        check_cost(estimate, 'filter', whole_reel=True)
    check_cost(estimate, 'filter', CostCaps(reel_filter_ms=35), whole_reel=True)


def test_plan_cost_uses_occupied_frames_and_resolution():
    estimate = CostEstimate(cost_class=1, est_ms_per_frame_1080=10)
    assert plan_cost([(estimate, 30)], reel_duration=1) == pytest.approx(.3)
    assert plan_cost([(estimate, 30)], reel_duration=1, width=540, height=960) == pytest.approx(.075)
    with pytest.raises(ValueError, match='reel'):
        plan_cost([(estimate, 300)], reel_duration=1)
    assert plan_cost([(estimate, 300)], reel_duration=1, caps=CostCaps(reel_duration_multiplier=4)) == 3


@pytest.mark.parametrize('args', [{'effect_ms': float('nan')}, {'effect_ms': -1}, {'unknown': 1}])
def test_caps_validate(args):
    with pytest.raises(ValueError):
        CostCaps(**args)


@pytest.mark.skipif(shutil.which('ffmpeg') is None, reason='ffmpeg unavailable')
def test_calibration_uses_actual_render_and_explicit_cache(tmp_path):
    path = tmp_path / 'coefficients.json'
    result = calibrate(path, filters=['eq', 'gblur'], width=64, height=64, frames=4, fps=10)
    assert result.coefficients.keys() == {'eq', 'gblur'}
    assert all(value > 0 for value in result.coefficients.values())
    assert result.ffmpeg_version.startswith('ffmpeg version')
    assert len(result.references_sha256) == 64
    assert load_calibration(path) == result
    cost = estimate_graph(graph('gblur', {'sigma': 1}), context=ctx(), coefficients=result.coefficients)
    assert cost.est_ms_per_frame_1080 == result.coefficients['gblur']


def test_temporal_cost_resolves_scaled_parameter_before_counting():
    estimate = estimate_graph(graph('tmix', {'frames': {'param': 'f', 'scale': 'fps'}}),
                              params={'f': .2}, context=ctx())
    assert estimate.temporal_frames == 6


def cache(path, coefficients, *, machine="test-machine", version="test-ffmpeg"):
    from editz.fx.cost import Calibration
    value = Calibration(coefficients=coefficients, ffmpeg_version=version, machine=machine,
                        created_at="2026-10-20T00:00:00+00:00", width=64, height=64, frames=4, fps=10.,
                        references_sha256="a" * 64, baseline_ms_per_frame=1.)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value.model_dump_json())


def test_runtime_calibration_resolves_overlay_and_ignores_stale_identity(tmp_path, monkeypatch):
    import editz.fx.cost as cost
    monkeypatch.setattr(cost, "_machine_id", lambda: "test-machine", raising=False)
    monkeypatch.setattr(cost, "_ffmpeg_version", lambda: "test-ffmpeg", raising=False)
    root, overlay = tmp_path / "library", tmp_path / "overlay"
    cache(root / "calibration.json", {"eq": 7.})
    cache(overlay / "calibration.json", {"eq": 11.})
    assert cost.coefficients_for(root, overlay)["eq"] == 11.
    cache(overlay / "calibration.json", {"eq": 99.}, machine="other-machine")
    assert cost.coefficients_for(root, overlay)["eq"] == 7.
    cache(root / "calibration.json", {"eq": 99.}, version="old-ffmpeg")
    assert cost.coefficients_for(root, overlay) == {}
    (root / "calibration.json").unlink()
    (root / "calibration.json").symlink_to(overlay / "calibration.json")
    with pytest.raises(ValueError, match="symlink|regular|unsafe"):
        cost.coefficients_for(root)


def test_calibration_identity_distinguishes_hosts_without_exposing_hostname(tmp_path, monkeypatch):
    import editz.fx.cost as cost
    monkeypatch.setattr(cost.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(cost.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(cost.platform, "processor", lambda: "arm")
    monkeypatch.setattr(cost.platform, "node", lambda: "first-private-host.local")
    monkeypatch.setattr(cost, "_ffmpeg_version", lambda: "test-ffmpeg")
    machine = cost._machine_id()
    assert "first-private-host" not in machine
    cache(tmp_path / "calibration.json", {"eq": 7.}, machine=machine)
    assert cost.coefficients_for(tmp_path) == {"eq": 7.}
    monkeypatch.setattr(cost.platform, "node", lambda: "second-private-host.local")
    assert cost.coefficients_for(tmp_path) == {}


def test_calibrated_coefficients_reach_g0_and_runtime_plan_caps(tmp_path, monkeypatch):
    import editz.fx.cost as cost
    from editz.config import Config
    from editz.fx.render import settings, prepare_asset
    from editz.assetlib.authoring import AuthoringSession
    from editz.assetlib.store import Library
    from editz.assetlib.rendering import compile_program
    from editz.assetlib.plan import AssetUse
    from types import SimpleNamespace
    monkeypatch.setattr(cost, "_machine_id", lambda: "test-machine", raising=False)
    monkeypatch.setattr(cost, "_ffmpeg_version", lambda: "test-ffmpeg", raising=False)
    cfg = Config()
    cfg.paths.library_dir = tmp_path / "library"
    cache(cfg.paths.library_dir / "calibration.json", {"eq": 41.})
    lib = Library(cfg.paths.library_dir, overlay=tmp_path / "overlay")
    session = AuthoringSession(tmp_path / "authoring", lib, cfg, scope_id="scope", allowed_kinds={"effect"})
    draft = session.draft(kind="effect", engine="graph", name="calibrated", payload=graph())
    info = session.draft_info(draft["draft_id"])
    assert info["manifest"].cost.est_ms_per_frame_1080 == 41.
    result = prepare_asset(info["manifest"], info["payload"], settings(cfg))
    assert result[4].est_ms_per_frame_1080 == 41.
    stored = SimpleNamespace(manifest=info["manifest"], payload=lambda: info["payload"])
    with pytest.raises(ValueError, match="estimated cost"):
        compile_program(stored, AssetUse(ref="calibrated@1"), ctx(), ["source"], "target", "example",
                        coefficients=cost.coefficients_for(lib.root, lib.overlay))
    cache(lib.overlay / "calibration.json", {"eq": 13.})
    assert session._cfg().coefficients["eq"] == 13.
