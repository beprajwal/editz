from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from editz.agents.asset_review import review_asset
from editz.agents.context import RunContext, RunOptions
from editz.agents.runner import AgentFailed, FakeRunner, FakeStep
from editz.assetlib.builtins import builtin_asset
from editz.config import Config
from editz.project import Manifest, Project


def context(tmp_path, runner):
    root = tmp_path / "project"
    root.mkdir()
    project = Project(root, Manifest(name="test", created_at=datetime.now(UTC)))
    return RunContext.create(project, Config(), RunOptions(), runner)


def preview(tmp_path):
    import base64
    sheet = tmp_path / "sheet.png"
    sheet.write_bytes(base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jE2sAAAAASUVORK5CYII="))
    return SimpleNamespace(sheet=sheet)


def test_asset_review_has_own_limits_and_reuses_verified_identity(tmp_path):
    runner = FakeRunner({"qa": [[FakeStep("submit_result", {"passed": True, "reason": "Matches the intended glow."})]]})
    ctx = context(tmp_path, runner)
    manifest, _ = builtin_asset("glow")
    picture = preview(tmp_path)
    result = review_asset(ctx, manifest, picture, {"passed": False, "gates": {}}, cache_dir=tmp_path / "cache")
    assert result["passed"] and result["status"] == "reviewed"
    call = runner.calls[0]
    assert call.max_usd <= .05 and call.max_images <= 4 and call.max_tokens <= 8000
    assert call.binding.kind == "asset_review"
    assert review_asset(ctx, manifest, picture, {}, cache_dir=tmp_path / "cache") == result
    assert len(runner.calls) == 1


def test_asset_review_failure_is_not_a_budget_skip(tmp_path):
    runner = FakeRunner({"qa": [[FakeStep("submit_result", {"passed": False, "reason": "Broken edges."})]]})
    ctx = context(tmp_path, runner)
    manifest, _ = builtin_asset("glow")
    result = review_asset(ctx, manifest, preview(tmp_path), {})
    assert result["passed"] is False and "skipped" not in result


def test_real_budget_exhaustion_is_explicit(tmp_path):
    ctx = context(tmp_path, FakeRunner({}))
    ctx.ledger.data.total_usd = ctx.ledger.data.max_usd
    manifest, _ = builtin_asset("glow")
    result = review_asset(ctx, manifest, preview(tmp_path), {})
    assert result["passed"] and result["skipped"] == "budget"
    assert result["flags"] == ["qa-skipped"]
    assert ctx.runner.calls == []


def test_review_freezes_comparisons_before_publications_change_the_library(tmp_path):
    class Library:
        calls = 0

        def search(self, **kwargs):
            self.calls += 1
            assert self.calls <= 2, "a resumed review must use its original comparisons"
            return []

    library = Library()
    runner = FakeRunner({"qa": [[FakeStep("submit_result", {"passed": True, "reason": "Distinct."})]]})
    ctx = context(tmp_path, runner)
    manifest, _ = builtin_asset("glow")
    picture = preview(tmp_path)
    first = review_asset(ctx, manifest, picture, {}, library=library, max_usd=.01)
    assert runner.calls[0].max_usd == .01
    assert review_asset(ctx, manifest, picture, {}, library=library, max_usd=.01) == first
    assert len(runner.calls) == 1


def test_identical_visual_with_different_tags_is_rejected_without_paid_review(tmp_path):
    import struct
    import zlib
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    pixels = b"".join(b"\0" + bytes([i * 25, 180, 200 - i * 20]) * 8 for i in range(8))
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 8, 8, 8, 2, 0, 0, 0)) +
           chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b""))
    picture = preview(tmp_path)
    picture.sheet.write_bytes(png)
    existing = tmp_path / "existing"
    (existing / "previews").mkdir(parents=True)
    (existing / "previews" / "sheet.png").write_bytes(png)
    candidate, _ = builtin_asset("glow")
    other, _ = builtin_asset("grain")
    ref = f"{other.name}@1#{other.content_sha256}"

    class Library:
        def search(self, **kwargs):
            return [] if "text" in kwargs else [{"ref": ref}]

        def get(self, requested):
            assert requested == ref
            return SimpleNamespace(ref=ref, manifest=other, path=existing)

    ctx = context(tmp_path, FakeRunner({}))
    result = review_asset(ctx, candidate, picture, {}, library=Library())
    assert result["passed"] is False and result["near_copy"] == ref
    assert result["similarity"] == pytest.approx(1.) and result["cost_usd"] == 0
    assert not ctx.runner.calls


def test_reduced_image_budget_keeps_candidate_and_comparison_metadata(tmp_path, monkeypatch):
    from editz.agents.runner import ImageBlock
    picture = preview(tmp_path)
    (tmp_path / "candidate.png").write_bytes(picture.sheet.read_bytes())
    (tmp_path / "nearest-0.png").write_bytes(picture.sheet.read_bytes())
    monkeypatch.setattr("editz.agents.asset_review._inputs", lambda *args: (
        tmp_path, [{"ref": "grain@1", "title": "Prior", "image": "nearest-0.png"}]))
    runner = FakeRunner({"qa": [[FakeStep("submit_result", {"passed": True, "reason": "Distinct."})]]})
    ctx = context(tmp_path, runner)
    ctx.cfg.agents.asset_qa.max_images = 1
    manifest, _ = builtin_asset("glow")
    assert review_asset(ctx, manifest, picture, {})["passed"]
    assert len([block for block in runner.calls[0].content if isinstance(block, ImageBlock)]) == 1
    assert any("grain@1" in block for block in runner.calls[0].content if isinstance(block, str))
