import json
import subprocess
from fractions import Fraction
from types import SimpleNamespace

import numpy as np
import pytest

from editz import effects, transitions
from editz.assetlib.builtins import builtin_asset
from editz.assetlib.canonical import content_sha256
from editz.assetlib.models import ParamSpec
from editz.assetlib.plan import AssetUse
from editz.assetlib.rendering import check_plan_cost, compile_program, effect_stack, transition_program
from editz.edit import Effects
from editz.fx.graph import RenderContext
from editz.mediainfo import count_frames


def stored(name="warm", kind="effect", graph=None, params=None):
    base, _ = builtin_asset("glow")
    graph = graph or {"engine": "graph", "inputs": 1, "frames": "same",
                      "nodes": [{"id": "tone", "filter": "eq", "in": ["in0"],
                                 "params": {"brightness": {"param": "amount"}}}], "out": "tone"}
    payload = {"graph.json": json.dumps(graph).encode()}
    manifest = base.model_copy(update={
        "name": name, "kind": kind, "engine": "graph", "constraints": {},
        "params": params or {"amount": ParamSpec(type="number", default=.1, min=0., max=.3, animatable=True)},
    })
    # Keep the actual Constraints instance; model_copy deliberately does not validate.
    from editz.assetlib.models import Constraints
    manifest.constraints = Constraints()
    manifest.content_sha256 = content_sha256(manifest, payload)
    ref = f"{name}@1#{manifest.content_sha256}"
    return SimpleNamespace(manifest=manifest, ref=ref, payload=lambda: payload)


def context(**kw):
    return RenderContext(width=64, height=96, fps=30., frames=12, pixel_format="yuv420p", **kw)


def test_no_assets_keeps_existing_effect_strings():
    fx = Effects(glow=.2, grain=5)
    assert effect_stack(fx, {}, 0, context(), 0., [], 120., "salt") == effects.chain(
        fx, 0, 0., [], 120., 64, "salt")


def test_native_stack_preserves_seed_and_scopes_labels():
    manifest, payload = builtin_asset("grain")
    asset = SimpleNamespace(manifest=manifest, ref=f"grain@1#{manifest.content_sha256}", payload=lambda: payload)
    use = AssetUse(ref=asset.ref, params={"strength": 8})
    lines = effect_stack(Effects(glow=.2, stack=[use]), {asset.ref: asset}, 0, context(), 0., [], 120., "salt")
    assert "[r0]" in ";".join(lines) and lines[-1].endswith("[c0]")
    assert f"noise=c0s=8:c0f=t+u:all_seed={effects.seed_for('salt')}" in lines[-1]
    assert "[c0]" not in ";".join(lines[:-1])


def test_graph_stack_parameter_keyframes_are_compiled_not_ignored():
    asset = stored()
    use = AssetUse(ref=asset.ref, keyframes=[
        {"p": 0., "params": {"amount": 0.}}, {"p": 1., "params": {"amount": .2}}])
    lines = compile_program(asset, use, context(), ["source"], "target", "fx")
    graph = ";".join(lines)
    assert "brightness=" in graph and "n" in graph and "amount" not in graph
    assert "[source]" in graph and graph.endswith("[target]")


def test_static_parameter_cannot_silently_ignore_keyframes():
    asset = stored(graph={"engine": "graph", "inputs": 1, "frames": "same",
                          "nodes": [{"id": "blur", "filter": "gblur", "in": ["in0"],
                                     "params": {"sigma": {"param": "amount"}}}], "out": "blur"},
                   params={"amount": ParamSpec(type="number", default=.1, min=.1, max=.3, animatable=True)})
    use = AssetUse(ref=asset.ref, keyframes=[{"p": 1., "params": {"amount": .2}}])
    with pytest.raises(ValueError, match="animat"):
        compile_program(asset, use, context(), ["source"], "target", "fx")


def test_native_camera_cost_is_reported_separately_but_authored_cost_stays_strict():
    from editz.assetlib.expand import expand_plan
    from editz.config import LibraryCost
    from test_expansion import Resolver, plan
    manifest, _ = builtin_asset("push-in")
    manifest.cost.measured_ms_per_frame_1080 = 173.
    authored = plan()
    authored.clips[0].effects = Effects(stack=[{"ref": "push-in@1"}])
    expanded = expand_plan(authored, Resolver(manifest))
    timings = [SimpleNamespace(clip_id=c.id, out_frames=90) for c in authored.clips]
    contexts = [RenderContext(width=1080, height=1920, fps=30., frames=90) for _ in timings]
    costs = check_plan_cost(expanded, timings, [], contexts, LibraryCost())
    assert costs["filter_extra_s"] == 0.
    assert costs["native_camera_extra_s"] == pytest.approx(15.57)
    assert costs["camera_exceptions"][0]["measured_ms_per_frame_1080"] == 173.
    manifest.content_sha256 = "f" * 64
    with pytest.raises(ValueError, match="cost"):
        check_plan_cost(expanded, timings, [], contexts, LibraryCost())


@pytest.mark.parametrize("types", [("asset", "asset"), ("asset", "dissolve"), ("dissolve", "asset")])
def test_custom_transition_keeps_frames_and_unaffected_spans(tmp_path, types):
    graph = {"engine": "graph", "inputs": 2, "frames": "same",
             "nodes": [{"id": "mix", "filter": "xfade", "in": ["in0", "in1"],
                        "params": {"transition": "custom", "expr": {"expr": "A*(1-p)+B*p"}}}], "out": "mix"}
    asset = stored(kind="transition", graph=graph)
    use = AssetUse(ref=asset.ref)
    resolved = []
    for i, name in enumerate(types, 1):
        r = transitions.Resolved(i, name, 6, "left")
        resolved.append(transition_program(r, asset, use, context(kind="transition")) if name == "asset" else r)
    joined = transitions.join_graph(3, [0, 24, 48], "30", resolved, 72, "", 64)
    inputs = []
    for color in ("red", "green", "blue"):
        inputs += ["-f", "lavfi", "-i", f"color={color}:s=64x96:r=30:d=0.8"]
    output = tmp_path / "mix.mp4"
    labels = ";".join(f"[{i}:v]null[c{i}]" for i in range(3))
    result = subprocess.run(["ffmpeg", "-v", "error", "-filter_complex_threads", "1", *inputs,
                             "-filter_complex", labels + ";" + joined, "-map", "[v]", "-c:v", "libx264",
                             "-crf", "0", "-pix_fmt", "yuv420p", str(output)], capture_output=True)
    assert result.returncode == 0, result.stderr.decode()
    assert count_frames(output) == 72
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(output), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True, check=True).stdout
    frames = np.frombuffer(raw, np.uint8).reshape(72, 96, 64, 3)
    assert frames[10, :, :, 0].mean() > 240
    assert frames[35, :, :, 1].mean() > 120
    assert frames[60, :, :, 2].mean() > 240
