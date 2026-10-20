"""Native camera motion stays fixed while graph work occupies exactly its whip span."""
import json
import subprocess
from types import SimpleNamespace

import numpy as np
import pytest

from editz import transitions
from editz.assetlib.builtins import builtin_asset
from editz.assetlib.canonical import canonical_json, content_sha256
from editz.assetlib.expand import expand_plan
from editz.assetlib.models import Constraints, Provenance
from editz.assetlib.plan import AssetUse
from editz.assetlib.rendering import check_plan_cost, transition_program
from editz.camera import Pose
from editz.edit import ReelPlan, Transition
from editz.fx.graph import RenderContext


def stored(base="whip"):
    graph = {"engine": "graph", "inputs": 2, "frames": "same",
             "nodes": [{"id": "mix", "filter": "blend", "in": ["in0", "in1"],
                        "params": {"all_expr": {"expr": "if(lt(clip_p,.5),A,B)"}}},
                       {"id": "light", "filter": "eq", "in": ["mix"], "params": {"brightness": .1}}],
             "out": "light"}
    if base:
        graph["base"] = base
    payload = {"graph.json": canonical_json(graph)}
    manifest, _ = builtin_asset("whip")
    manifest = manifest.model_copy(update={"name": "streak-whip", "engine": "graph", "params": {},
                                          "constraints": Constraints(), "provenance": Provenance(origin="user")})
    manifest.content_sha256 = content_sha256(manifest, payload)
    ref = f"{manifest.name}@1#{manifest.content_sha256}"
    return SimpleNamespace(manifest=manifest, ref=ref, payload=lambda: payload)


class Resolver:
    def __init__(self, asset):
        self.asset = asset

    def get(self, ref, **kwargs):
        assert ref.startswith("streak-whip@1")
        return self.asset


def plan(**transition):
    return ReelPlan.model_validate_json(json.dumps({
        "version": 1, "clips": [
            {"id": "c1", "source": "s", "in_s": 0., "out_s": 3.},
            {"id": "c2", "source": "s", "in_s": 3., "out_s": 6.,
             "transition": {"type": "asset", "asset": {"ref": "streak-whip@1"}, **transition}}],
        "music": {"track": "test"},
    }))


def context(frames=8):
    return RenderContext(width=64, height=96, fps=30., frames=frames, kind="transition", pixel_format="yuv420p")


def test_verified_marker_uses_native_length_and_exact_sweeps_without_mutating_plan():
    authored = plan(direction="right")
    before = authored.model_dump_json()
    expanded = expand_plan(authored, Resolver(stored()))
    assert authored.model_dump_json() == before
    assert expanded.plan.clips[1].transition.base == "whip"
    assert expanded.plan.clips[1].transition.type == "asset"
    native = authored.model_copy(deep=True)
    native.clips[1].transition = Transition(type="whip", direction="right")
    native_trs = transitions.resolve(native, [90, 90], 120., 30.)
    asset_trs = transitions.resolve(expanded.plan, [90, 90], 120., 30.)
    assert [tr.frames for tr in native_trs] == [tr.frames for tr in asset_trs]
    assert asset_trs[0].base == "whip"
    assert asset_trs[0].as_dict()["base"] == "whip"
    assert "base" not in native_trs[0].as_dict()
    poses = {"c1": (Pose(0., 0., 62.), Pose(0., 0., 62.)),
             "c2": (Pose(70., 0., 62.), Pose(70., 0., 62.))}
    rates = {"c1": 30., "c2": 30.}
    assert transitions.sweeps(expanded.plan, poses, rates, asset_trs, 30.) == \
        transitions.sweeps(native, poses, rates, native_trs, 30.)


def test_expansion_rejects_unverified_base_direction_and_cross_source():
    with pytest.raises(ValueError, match="base"):
        expand_plan(plan(base="whip"), Resolver(stored(base=None)))
    with pytest.raises(ValueError, match="left or right"):
        expand_plan(plan(direction="up"), Resolver(stored()))
    other = plan()
    other.clips[1].source = "different"
    with pytest.raises(ValueError, match="same source"):
        expand_plan(other, Resolver(stored()))
    with pytest.raises(ValueError, match="base"):
        Transition(type="whip", base="whip")


@pytest.mark.parametrize("before,after", [(None, None), ("dissolve", "dissolve"),
                                         ("asset", "asset"), ("whip", "whip")])
def test_authored_whip_exact_frames_and_color_outside_span(tmp_path, before, after):
    asset = stored()
    use = AssetUse(ref=asset.ref)
    base = transitions.Resolved(2, "asset", 8, "left", base="whip")
    compiled = transition_program(base, asset, use, context())
    assert compiled.base == "whip"
    trs = [compiled]
    for i, kind in ((1, before), (3, after)):
        if kind:
            r = transitions.Resolved(i, kind, 8, "left")
            if kind == "asset":
                ordinary = stored(base=None)
                r = transition_program(r, ordinary, AssetUse(ref=ordinary.ref), context())
            trs.append(r)
    native_trs = [transitions.Resolved(2, "whip", 8, "left"), *[r for r in trs if r.clip != 2]]
    inputs = []
    for color in ("red", "green", "blue", "yellow"):
        inputs += ["-f", "lavfi", "-i", f"color={color}:s=64x96:r=30:d=0.8"]

    def render(transitions_):
        joined = transitions.join_graph(4, [0, 24, 48, 72], "30", transitions_, 96, "", 64)
        labels = ";".join(f"[{i}:v]null[c{i}]" for i in range(4))
        proc = subprocess.run(["ffmpeg", "-v", "error", "-filter_complex_threads", "1", *inputs,
                               "-filter_complex", labels + ";" + joined, "-map", "[v]",
                               "-threads", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"], capture_output=True)
        assert proc.returncode == 0, proc.stderr.decode()
        return np.frombuffer(proc.stdout, np.uint8).reshape(-1, 96, 64, 3)

    authored, native = render(trs), render(native_trs)
    assert len(authored) == len(native) == 96
    assert np.array_equal(authored[:44], native[:44])
    assert np.array_equal(authored[52:], native[52:])
    assert not np.array_equal(authored[44:52], native[44:52])


def test_authored_extra_cost_is_strict_and_native_baseline_reported_separately():
    from editz.fx.cost import CostCaps
    asset = stored()
    expanded = expand_plan(plan(frames=8), Resolver(asset))
    trs = transitions.resolve(expanded.plan, [90, 90], 120., 30.)
    timings = [SimpleNamespace(clip_id=c.id, out_frames=90) for c in expanded.plan.clips]
    contexts = [context(frames=90) for _ in timings]
    costs = check_plan_cost(expanded, timings, trs, contexts, CostCaps())
    assert costs["filter_extra_s"] > 0
    assert costs["native_camera_extra_s"] > 0
    assert costs["camera_exceptions"][0]["base"] == "whip"
    assert costs["camera_exceptions"][0]["measurement"] == "estimated"
    assert costs["camera_exceptions"][0]["ref"] == builtin_asset("whip")[0].name + "@1#" + builtin_asset("whip")[0].content_sha256
    asset.validation = {"gates": {"G9": {"samples": [{"passed": True, "native_base": "whip",
        "native_ms_per_frame_1080": 190.}]}}}
    measured = check_plan_cost(expanded, timings, trs, contexts, CostCaps())
    assert measured["camera_exceptions"][0]["measured_ms_per_frame_1080"] == 190.
    assert measured["camera_exceptions"][0]["measurement"] == "validated"
    assert measured["native_camera_extra_s"] == pytest.approx(costs["native_camera_extra_s"] * 95)
    assert measured["filter_extra_s"] == costs["filter_extra_s"]
    asset.manifest.cost.measured_ms_per_frame_1080 = 121.
    with pytest.raises(ValueError, match="cost"):
        check_plan_cost(expanded, timings, trs, contexts, CostCaps())
    with pytest.raises(ValueError, match="base"):
        transition_program(transitions.Resolved(1, "asset", 8, "left"), asset,
                           AssetUse(ref=asset.ref), context())


def test_native_and_extended_whip_reframe_identical_pose_scripts_and_compose(tmp_path):
    from media import SID
    from test_compose import cfg_for, reel
    from editz.assetlib.store import Library
    from editz.compose import run_compose
    from editz.fx.render import ValidationConfig
    from editz.fx.validation import validate_asset

    # Real validation freezes the authored bytes; only the human visual decision
    # is supplied by this test. The end-to-end render uses those same bytes.
    item = stored()
    graph = json.loads(item.payload()["graph.json"])
    graph["nodes"][0]["params"]["all_expr"]["expr"] = "if(lte(N,4),A,B)"
    graph["nodes"][1]["params"]["brightness"] = {"expr": ".04*sin(n*3.141592653589793/7)"}
    payload = {"graph.json": canonical_json(graph)}
    manifest = item.manifest.model_copy(update={"content_sha256": content_sha256(item.manifest, payload)})
    cfg = ValidationConfig(width=54, height=96, fps=10., duration=.8, transition_frames=8,
                           cost={"transition_ms": 1e6})
    validation = validate_asset(manifest, payload, tmp_path / "gates", config=cfg,
                                qa=lambda *args: {"passed": True, "reason": "test reviewer"})
    assert validation["passed"], validation
    library_dir = tmp_path / "library"
    saved = Library(library_dir).publish(manifest, payload, validation)
    clips = [{"id": "a", "source": SID, "frames": [0, 20]},
             {"id": "b", "source": SID, "frames": [40, 60]}]
    scripts, reports = [], []
    for name, transition in (
        ("native", {"type": "whip", "frames": 8, "direction": "right"}),
        ("asset", {"type": "asset", "frames": 8, "direction": "right", "asset": {"ref": saved.ref}}),
    ):
        folder = tmp_path / name
        folder.mkdir()
        config = cfg_for(folder)
        config.paths.library_dir = library_dir
        project, _ = reel(folder, [clips[0], clips[1] | {"transition": transition}], config)
        scripts.append({cid: next((project.root / "reels/1/reframe").glob(f"gen-*/{cid}.cmd")).read_bytes()
                        for cid in ("a", "b")})
        reports.append(run_compose(project, 1, config))
    assert scripts[0] == scripts[1]
    assert reports[0]["frames"] == reports[1]["frames"] == 120
    assert [clip["start_s"] for clip in reports[0]["clips"]] == \
        [clip["start_s"] for clip in reports[1]["clips"]]
    assert reports[1]["transitions"][0]["base"] == "whip"
