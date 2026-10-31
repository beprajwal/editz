"""Tier 2 clip effects in a reel: the clip is pre-rendered (ffmpeg + sandbox stand-in) and compose takes it timed."""
import json
from types import SimpleNamespace

import pytest
from media import SID, needs_ffmpeg
from test_compose import cfg_for, reel
from test_tier2_runner import Fake

from editz.assetlib.builtins import builtin_asset
from editz.assetlib.canonical import content_sha256
from editz.assetlib.models import Constraints, CostEstimate, ParamSpec
from editz.assetlib.store import Library
from editz.compose import ComposeError, run_compose
from editz.edit import Effects
from editz.tier2 import sandbox
from editz.tier2.reel import split_stack


def stored(name="warm", kind="effect"):
    """A Tier 1 graph asset (as tests/library/test_rendering.py builds them)."""
    base, _ = builtin_asset("glow")
    graph = {"engine": "graph", "inputs": 1, "frames": "same", "out": "tone",
             "nodes": [{"id": "tone", "filter": "eq", "in": ["in0"], "params": {"brightness": {"param": "amount"}}}]}
    payload = {"graph.json": json.dumps(graph).encode()}
    manifest = base.model_copy(update={"name": name, "kind": kind, "engine": "graph", "params": {
        "amount": ParamSpec(type="number", default=.1, min=0., max=.3, animatable=True)}})
    manifest.constraints = Constraints()
    manifest.content_sha256 = content_sha256(manifest, payload)
    return SimpleNamespace(manifest=manifest, ref=f"{name}@1#{manifest.content_sha256}", payload=lambda: payload,
                           validation={})


def install(monkeypatch, *assets):
    entries = {f"{a.manifest.name}@1": a for a in assets}
    real = Library.get

    def get(self, ref, *, kind=None, allow_deleted=False, locked_dependencies=None):
        base, _, digest = ref.partition("#")
        if base not in entries:  # packaged assets (e.g. the automatic sfx) resolve as usual
            return real(self, ref, kind=kind, allow_deleted=allow_deleted, locked_dependencies=locked_dependencies)
        asset = entries[base]
        if digest and not asset.manifest.content_sha256.startswith(digest):
            raise ValueError("hash mismatch")
        return asset
    monkeypatch.setattr(Library, "get", get)

CODE = b"import numpy as np\nAPI = 1\ndef process(frames, ctx):\n    return 255 - frames\n"
TCODE = b"import numpy as np\nAPI = 1\ndef transition(a, b, ctx):\n    return b\n"


def tier2(name="invert", kind="effect"):
    base = stored(name, kind)
    code = TCODE if kind == "transition" else CODE
    payload = {"processor.py": code, "tier2.json": json.dumps({"api": 1, "reason": "test"}).encode()}
    manifest = base.manifest.model_copy(update={"engine": "python", "tier": 2, "params": {},
                                                "cost": CostEstimate(cost_class=4, est_ms_per_frame_1080=5.0)})
    manifest.constraints = Constraints()
    manifest.content_sha256 = content_sha256(manifest, payload)
    validation = {"gates": {"G9": {"samples": [{"measured_ms_per_frame_1080": 12.0}]}}}
    return SimpleNamespace(manifest=manifest, ref=f"{name}@1#{manifest.content_sha256}", payload=lambda: payload,
                           validation=validation)


def test_split_stack_orders_steps_around_tier2_entries():
    warm, inv = stored(), tier2()
    assets = {warm.ref: warm, inv.ref: inv}
    use = lambda a: {"ref": a.ref}
    assert split_stack(Effects(glow=.2, stack=[use(warm)]), assets) is None
    split = split_stack(Effects(glow=.2, stack=[use(warm), use(inv), use(warm), use(inv)]), assets)
    assert split.prefix.glow == .2 and [u.ref for u in split.prefix.stack] == [warm.ref]
    assert [kind for kind, _ in split.steps] == ["tier2", "tier1", "tier2"]
    assert split.steps[1][1].glow == 0 and [u.ref for u in split.steps[1][1].stack] == [warm.ref]
    assert split.suffix is None
    split = split_stack(Effects(stack=[use(inv), use(warm)]), assets)
    assert [u.ref for u in split.suffix.stack] == [warm.ref] and split.prefix.stack == []
    with pytest.raises(ValueError, match="keyframed"):
        split_stack(Effects(stack=[{"ref": inv.ref, "keyframes": [{"p": .5, "params": {"x": 1.0}}]}]), assets)


@pytest.fixture
def stub(monkeypatch):
    fake = Fake(ms=0.5)
    monkeypatch.setattr(sandbox, "tier2_status", lambda fx, **kw: sandbox.Tier2Status(True, "stub", "docker", "x"))
    monkeypatch.setattr(sandbox, "default_run", fake)
    return fake


@needs_ffmpeg
def test_reel_with_a_tier2_clip_effect_composes_and_caches(tmp_path, monkeypatch, stub):
    warm, inv = stored(), tier2()
    install(monkeypatch, warm, inv)
    cfg = cfg_for(tmp_path)
    cfg.paths.library_dir = tmp_path / "assets"
    clips = [{"id": "a", "source": SID, "frames": [0, 20],
              "effects": {"glow": .2, "stack": [{"ref": "warm@1"}, {"ref": "invert@1"}, {"ref": "warm@1"}]}},
             {"id": "b", "source": SID, "frames": [40, 60]}]
    project, _ = reel(tmp_path, clips, cfg)
    result = run_compose(project, 1, cfg)
    assert result["frames"] == 120
    assert len(stub.calls) == 1  # one clip, one sandbox run (reel renders are not double-run)
    job = stub.jobs[0]
    assert job["kind"] == "effect" and job["frames"] == 60 and job["clip_start_s"] == 0.0
    assert result["asset_cost"]["filter_extra_s"] > 0
    assert list((project.root / "cache" / "tier2").glob("*.mp4"))
    run_compose(project, 1, cfg, force=True)
    assert len(stub.calls) == 1  # the render cache: same asset, params and input stamp


@needs_ffmpeg
def test_reel_with_a_tier2_transition_renders_its_span_in_the_sandbox(tmp_path, monkeypatch, stub):
    cross, warm = tier2("cross", "transition"), stored()
    install(monkeypatch, cross, warm)
    cfg = cfg_for(tmp_path)
    cfg.paths.library_dir = tmp_path / "assets"
    clips = [{"id": "a", "source": SID, "frames": [0, 20], "effects": {"stack": [{"ref": "warm@1"}]}},
             {"id": "b", "source": SID, "frames": [40, 60],
              "transition": {"type": "asset", "frames": 8, "asset": {"ref": "cross@1"}}}]
    project, _ = reel(tmp_path, clips, cfg)
    result = run_compose(project, 1, cfg)
    assert result["frames"] == 120  # exact: the span replaces the d frames it was cut from
    assert result["transitions"][0]["asset"] == cross.ref
    [job] = stub.jobs
    assert job["kind"] == "transition" and job["frames"] == 8 and len(job["b_chunks"]) == len(job["chunks"])
    assert job["clip_start_s"] == pytest.approx(56 / 30)  # the span starts half a transition before the cut
    run_compose(project, 1, cfg, force=True)
    assert len(stub.jobs) == 1  # cached by asset hash, params and the span's input stamps


@needs_ffmpeg
def test_reel_with_tier2_whole_reel_filters_keeps_frames_and_order(tmp_path, monkeypatch, stub):
    flt, warm = tier2("flt", "filter"), stored("warm", "filter")
    install(monkeypatch, flt, warm)
    cfg = cfg_for(tmp_path)
    cfg.paths.library_dir = tmp_path / "assets"
    clips = [{"id": "a", "source": SID, "frames": [0, 20]}, {"id": "b", "source": SID, "frames": [40, 60]}]
    project, _ = reel(tmp_path, clips, cfg, filters=[{"ref": "warm@1"}, {"ref": "flt@1"}, {"ref": "warm@1"}])
    result = run_compose(project, 1, cfg)
    assert result["frames"] == 120
    [job] = stub.jobs
    assert job["kind"] == "filter" and job["frames"] == 120


def test_split_filters():
    from editz.tier2.reel import split_filters
    warm, flt = stored("warm", "filter"), tier2("flt", "filter")
    assets = {warm.ref: warm, flt.ref: flt}
    from editz.assetlib.plan import AssetUse
    w, f = AssetUse(ref=warm.ref), AssetUse(ref=flt.ref)
    assert split_filters([w, w], assets) == ([w, w], [])
    graph, steps = split_filters([w, f, w, w, f], assets)
    assert graph == [w] and steps == [("tier2", f), ("tier1", [w, w]), ("tier2", f)]


@needs_ffmpeg
@pytest.mark.sandbox
@pytest.mark.skipif(__import__("os").environ.get("EDITZ_SANDBOX_TESTS") != "1", reason="set EDITZ_SANDBOX_TESTS=1")
def test_real_sandbox_reel_with_tier2_clip_effect_transition_and_filter(tmp_path, monkeypatch):
    """The three reel placements together, in the real editz-fx sandbox: exact frames, pixels actually changed."""
    import os
    import numpy as np
    from editz.tier2.runner import decode_frames
    inv, cross, flt = tier2(), tier2("cross", "transition"), tier2("flt", "filter")
    install(monkeypatch, inv, cross, flt)
    cfg = cfg_for(tmp_path)
    cfg.paths.library_dir = tmp_path / "assets"
    cfg.fx.enabled, cfg.fx.runtime = True, os.environ.get("EDITZ_CONTAINER", "auto")
    clips = [{"id": "a", "source": SID, "frames": [0, 20], "effects": {"stack": [{"ref": "invert@1"}]}},
             {"id": "b", "source": SID, "frames": [40, 60],
              "transition": {"type": "asset", "frames": 8, "asset": {"ref": "cross@1"}}}]
    project, _ = reel(tmp_path, clips, cfg, filters=[{"ref": "flt@1"}])
    result = run_compose(project, 1, cfg)
    assert result["frames"] == 120
    video = next((project.root / "reels/1").rglob("video.mp4"))
    frames = decode_frames(video, 64, 96, 120, 30)
    # clip a is inverted twice (clip effect, then the whole-reel filter), clip b once: they must differ in tone
    assert abs(float(frames[:40].mean()) - float(frames[80:].mean())) > 5


@needs_ffmpeg
@pytest.mark.parametrize("mode", ["invert", "raise"])
def test_compose_removes_tier2_intermediates_after_success_and_failure(tmp_path, monkeypatch, stub, mode):
    monkeypatch.setattr(sandbox, "default_run", Fake(mode, ms=0.5))
    flt, inv = tier2("flt", "filter"), tier2()
    install(monkeypatch, flt, inv)
    cfg = cfg_for(tmp_path)
    cfg.paths.library_dir = tmp_path / "assets"
    clips = [{"id": "a", "source": SID, "frames": [0, 20], "effects": {"stack": [{"ref": "invert@1"}]}},
             {"id": "b", "source": SID, "frames": [40, 60]}]
    project, _ = reel(tmp_path, clips, cfg, filters=[{"ref": "flt@1"}])
    if mode == "raise":
        with pytest.raises(ComposeError, match="ZeroDivisionError"):
            run_compose(project, 1, cfg)
    else:
        assert run_compose(project, 1, cfg)["frames"] == 120
    assert not [p for p in project.root.rglob("tier2") if p.is_dir() and p.parent.name != "cache"]
