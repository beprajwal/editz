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

    def get(self, ref, *, kind=None, allow_deleted=False, locked_dependencies=None):
        base, _, digest = ref.partition("#")
        asset = entries[base]
        if digest and not asset.manifest.content_sha256.startswith(digest):
            raise ValueError("hash mismatch")
        return asset
    monkeypatch.setattr(Library, "get", get)

CODE = b"import numpy as np\nAPI = 1\ndef process(frames, ctx):\n    return 255 - frames\n"


def tier2(name="invert", kind="effect"):
    base = stored(name, kind)
    payload = {"processor.py": CODE, "tier2.json": json.dumps({"api": 1, "reason": "test"}).encode()}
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
@pytest.mark.parametrize("where", ["transition", "filter"])
def test_reel_refuses_tier2_transitions_and_whole_reel_filters(tmp_path, monkeypatch, stub, where):
    cross, flt = tier2("cross", "transition"), tier2("flt", "filter")
    install(monkeypatch, cross, flt)
    cfg = cfg_for(tmp_path)
    cfg.paths.library_dir = tmp_path / "assets"
    clips = [{"id": "a", "source": SID, "frames": [0, 20]}, {"id": "b", "source": SID, "frames": [40, 60]}]
    if where == "transition":
        clips[1]["transition"] = {"type": "asset", "frames": 8, "asset": {"ref": "cross@1"}}
        project, _ = reel(tmp_path, clips, cfg)
    else:
        project, _ = reel(tmp_path, clips, cfg, filters=[{"ref": "flt@1"}])
    with pytest.raises(ComposeError, match=f"Tier 2 {where}s render in previews"):
        run_compose(project, 1, cfg)
    assert stub.calls == []
