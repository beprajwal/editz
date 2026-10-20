from types import SimpleNamespace
import json

import pytest

from editz.assetlib.builtins import builtin_asset
from editz.assetlib.expand import AssetLock, expand_plan
from editz.edit import Effects, ReelPlan


def plan(**kwargs):
    return ReelPlan.model_validate_json(json.dumps({
        "version": 1, "clips": [{"id": "c1", "source": "s", "in_s": 0., "out_s": 3.},
                                {"id": "c2", "source": "s", "in_s": 3., "out_s": 6.}],
        "music": {"track": "test"}, **kwargs,
    }))


class Resolver:
    def __init__(self, *manifests):
        self.manifests = {f"{m.name}@{m.version}": m for m in manifests}
        self.calls = []

    def get(self, ref, *, kind=None, allow_deleted=False, locked_dependencies=None):
        self.calls.append((ref, allow_deleted))
        base, _, hashed = ref.partition("#")
        manifest = self.manifests[base]
        if hashed and not manifest.content_sha256.startswith(hashed):
            raise ValueError("hash mismatch")
        return SimpleNamespace(manifest=manifest, ref=f"{base}#{manifest.content_sha256}")


def glow():
    return builtin_asset("glow")[0]


def test_expansion_pins_params_and_preserves_authored_plan():
    m = glow()
    p = plan()
    p.clips[0].effects = Effects(stack=[{"ref": "glow@1"}])
    before = p.model_dump_json()
    lib = Resolver(m)
    out = expand_plan(p, lib)
    assert out.plan.clips[0].effects.stack[0].ref == f"glow@1#{m.content_sha256}"
    assert out.plan.clips[0].effects.stack[0].params == {"strength": .2}
    assert out.lock.assets["glow@1"] == m.content_sha256
    assert p.model_dump_json() == before
    again = expand_plan(p, lib, out.lock)
    assert again.plan == out.plan
    assert lib.calls[-1][1] is True


def test_existing_lock_never_silently_repins():
    m = glow()
    p = plan(filters=[{"ref": "warm@1"}])
    m = m.model_copy(update={"name": "warm", "kind": "filter", "engine": "graph"})
    with pytest.raises(ValueError, match="hash"):
        expand_plan(p, Resolver(m), AssetLock(assets={"warm@1": "f" * 64}))


def test_kind_and_animatable_checks():
    m = glow()
    with pytest.raises(ValueError, match="kind"):
        expand_plan(plan(filters=[{"ref": "glow@1"}]), Resolver(m))
    m = m.model_copy(update={"name": "warm", "kind": "filter", "engine": "graph"})
    with pytest.raises(ValueError, match="animat"):
        expand_plan(plan(filters=[{"ref": "warm@1", "keyframes": [
            {"p": .2, "params": {"strength": .3}}]}]), Resolver(m))
    with pytest.raises(ValueError, match="bounds"):
        expand_plan(plan(filters=[{"ref": "warm@1", "params": {"strength": .8}}]), Resolver(m))


def test_placeholder_needs_explicit_outcome_or_fallback():
    m = glow().model_copy(update={"name": "warm", "kind": "filter", "engine": "graph"})
    p = plan(filters=[{"ref": "new:r1"}], asset_requests=[{
        "id": "r1", "kind": "filter", "intent": "Warm", "fallback_ref": "warm@1",
        "justification": "Need a new variation for night footage.",
    }])
    with pytest.raises(ValueError, match="unresolved"):
        expand_plan(p, Resolver(m))
    out = expand_plan(p, Resolver(m), use_fallbacks=True)
    assert out.plan.filters[0].ref.startswith("warm@1#")
    assert out.plan.asset_requests == []
    assert out.provenance[0]["fallback"] is True


def test_native_transition_lowering():
    m = builtin_asset("slide")[0]
    p = plan()
    data = p.model_dump(mode="json")
    data["clips"][1]["transition"] = {"type": "asset", "frames": 12,
                                      "asset": {"ref": "slide@1", "params": {"direction": "right"}}}
    p = ReelPlan.model_validate_json(json.dumps(data))
    out = expand_plan(p, Resolver(m))
    tr = out.plan.clips[1].transition
    assert tr.type == "slide" and tr.frames == 12 and tr.direction == "right" and tr.asset is None


def test_locked_deleted_dependency_keeps_rendering_but_rejection_still_blocks(tmp_path):
    from test_store import library, sample
    lib = library(tmp_path / "library")
    filt = lib.publish(*sample(name="base-filter", kind="filter"))
    effect = lib.publish(*sample(requires=[filt.ref]))
    p = plan()
    p.clips[0].effects = Effects(stack=[{"ref": "test-effect@1"}])
    locked = expand_plan(p, lib)
    lib.rm(filt.ref)
    with pytest.raises(ValueError, match="blocked"):
        expand_plan(p, lib)
    again = expand_plan(p, lib, locked.lock)
    assert again.lock == locked.lock
    lib.restore(filt.ref)
    lib.review(filt.ref, "reject")
    with pytest.raises(ValueError, match="blocked"):
        expand_plan(p, lib, locked.lock)


@pytest.mark.parametrize("all_versions", [False, True])
def test_rejected_trashed_dependency_blocks_existing_lock(tmp_path, all_versions):
    from test_store import library, sample
    lib = library(tmp_path / "library")
    filt = lib.publish(*sample(name="base-filter", kind="filter"))
    lib.publish(*sample(requires=[filt.ref]))
    p = plan()
    p.clips[0].effects = Effects(stack=[{"ref": "test-effect@1"}])
    locked = expand_plan(p, lib)
    lib.rm(filt.ref)
    assert expand_plan(p, lib, locked.lock).lock == locked.lock
    lib.review(filt.ref, "reject", all_versions=all_versions)
    with pytest.raises(ValueError, match="blocked"):
        expand_plan(p, lib, locked.lock)
    lib.restore(filt.ref)
    with pytest.raises(ValueError, match="blocked"):
        expand_plan(p, lib, locked.lock)
