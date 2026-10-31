import json
from pathlib import Path

import pytest
from media import SID, needs_ffmpeg
from test_compose import cfg_for, reel
from test_rendering import stored

from editz.assetlib.store import Library
from editz.compose import prepare, run_compose
from editz.export import ExportError, plan_outputs


def install(monkeypatch, *assets):
    entries = {f"{a.manifest.name}@1": a for a in assets}
    def get(self, ref, *, kind=None, allow_deleted=False, locked_dependencies=None):
        base, _, digest = ref.partition("#")
        asset = entries[base]
        if digest and not asset.manifest.content_sha256.startswith(digest):
            raise ValueError("hash mismatch")
        return asset
    monkeypatch.setattr(Library, "get", get)


@needs_ffmpeg
def test_compose_and_export_share_pinned_plan_and_filter_digest(tmp_path, monkeypatch):
    warm = stored(kind="filter")
    install(monkeypatch, warm)
    cfg = cfg_for(tmp_path)
    cfg.sfx.auto = "off"  # Library.get is stubbed with these assets only (the click track has a "drop")
    cfg.paths.library_dir = tmp_path / "assets"
    clips = [{"id": "a", "source": SID, "frames": [0, 20]},
             {"id": "b", "source": SID, "frames": [40, 60]}]
    project, _ = reel(tmp_path, clips, cfg, filters=[{"ref": "warm@1"}])
    path = project.root / "reels/1/plan.json"
    authored = path.read_bytes()
    result = run_compose(project, 1, cfg)
    assert result["frames"] == 120
    assert path.read_bytes() == authored
    expanded = json.loads(path.with_name("plan.expanded.json").read_text())
    assert expanded["filters"][0]["ref"] == warm.ref
    assert json.loads(path.with_name("assets.lock.json").read_text())["assets"]["warm@1"] == warm.manifest.content_sha256
    assert plan_outputs(project, 1, cfg)
    assert run_compose(project, 1, cfg)["cached"]
    changed = json.loads(authored)
    changed["filters"][0]["params"] = {"amount": .2}
    path.write_text(json.dumps(changed))
    with pytest.raises(ExportError, match="changed"):
        plan_outputs(project, 1, cfg)


@needs_ffmpeg
def test_custom_transition_and_clip_effect_execute_together(tmp_path, monkeypatch):
    tone = stored()
    graph = {"engine": "graph", "inputs": 2, "frames": "same",
             "nodes": [{"id": "cross", "filter": "xfade", "in": ["in0", "in1"],
                        "params": {"transition": "custom", "expr": {"expr": "A*(1-p)+B*p+amount*sin(3.14159*p)"}}}],
             "out": "cross"}
    cross = stored("cross", "transition", graph)
    install(monkeypatch, tone, cross)
    cfg = cfg_for(tmp_path)
    cfg.sfx.auto = "off"  # Library.get is stubbed with these assets only (the click track has a "drop")
    cfg.paths.library_dir = tmp_path / "assets"
    clips = [{"id": "a", "source": SID, "frames": [0, 20], "effects": {"stack": [{"ref": "warm@1"}]}},
             {"id": "b", "source": SID, "frames": [40, 60],
              "transition": {"type": "asset", "frames": 8, "asset": {"ref": "cross@1"}}}]
    project, _ = reel(tmp_path, clips, cfg)
    result = run_compose(project, 1, cfg)
    assert result["frames"] == 120
    assert result["transitions"][0]["asset"] == cross.ref
    assert result["clips"][1]["start_s"] == 2.
    before = prepare(project, 1, cfg)
    path = project.root / "reels/1/plan.json"
    changed = json.loads(path.read_text())
    changed["clips"][1]["transition"]["asset"]["params"] = {"amount": .2}
    path.write_text(json.dumps(changed))
    after = prepare(project, 1, cfg)
    assert before.video_fp != after.video_fp  # automatic caption placement must sample the changed pixels
