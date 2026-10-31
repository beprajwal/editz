"""G10: one bounded visual verdict after the measured asset gates."""
import hashlib
import json
import math
from pathlib import Path

from pydantic import BaseModel, Field, model_validator

from editz.agents.binding import Binding, Bound, binder
from editz.agents.prompting import image, task, untrusted
from editz.agents.runner import AgentFailed
from editz.agents.usage import BudgetExceeded
from editz.assetlib.models import AssetRef, STRICT
from editz.assetlib.store import _json, _read, _write, _write_json


class AssetReviewOutput(BaseModel):
    model_config = STRICT
    passed: bool
    reason: str = Field(min_length=1, max_length=300)
    near_copy: AssetRef | None = None

    @model_validator(mode="after")
    def _copy_fails(self):
        if self.near_copy and self.passed:
            raise ValueError("a near-copy must fail review")
        return self


@binder("asset_review", "qa", AssetReviewOutput)
def bind_review(ctx, tctx, params):
    if set(params) != {"content_sha256"} or len(params["content_sha256"]) != 64:
        raise ValueError("invalid asset review binding")
    return Bound(AssetReviewOutput, [])


def _inputs(root, manifest, preview, library):
    """Freeze comparison metadata and bytes before a resumable paid call."""
    folder = root / "inputs" / manifest.content_sha256
    snapshot = folder / "comparison.json"
    if snapshot.exists():
        data = _json(snapshot)
        if data.get("content_sha256") != manifest.content_sha256:
            raise ValueError("asset review comparison identity mismatch")
        return folder, data["assets"]
    _write(folder / "candidate.png", _read(Path(preview.sheet), 32 * 1024 * 1024))
    comparison = []
    if library is not None:
        rows = library.search(kind=manifest.kind, text=" ".join(manifest.tags + manifest.moods), limit=4)
        # Metadata is authored by the candidate's creator. It cannot hide existing
        # same-kind assets from the visual comparison.
        seen = {row["ref"] for row in rows}
        rows += [row for row in library.search(kind=manifest.kind, limit=30) if row["ref"] not in seen]
        from editz.fx.validation import _ssim
        from editz.raster import read_rgb
        candidate = None
        for row in rows:
            other = library.get(row["ref"])
            if other.manifest.content_sha256 == manifest.content_sha256:
                continue
            item = {"ref": other.ref, "title": other.manifest.title, "description": other.manifest.description}
            path = other.path / "previews" / "sheet.png"
            if path.exists():
                raw = _read(path, 32 * 1024 * 1024)
                if raw.startswith(b"\x89PNG\r\n\x1a\n"):
                    if candidate is None:
                        candidate = read_rgb(folder / "candidate.png", 192, 192) * 255
                    pixels = read_rgb(path, 192, 192) * 255
                    item["similarity"] = float(_ssim(candidate, pixels))
                    item["_image_bytes"] = raw
            comparison.append(item)
        comparison.sort(key=lambda item: (-item.get("similarity", -1), item["ref"]))
        comparison = comparison[:3]
        for i, item in enumerate(comparison):
            raw = item.pop("_image_bytes", None)
            if raw:
                item["image"] = f"nearest-{i}.png"
                _write(folder / item["image"], raw)
    _write_json(snapshot, {"content_sha256": manifest.content_sha256, "assets": comparison})
    return folder, comparison


def review_asset(ctx, manifest, preview, report, *, library=None, cache_dir=None, reel=None, max_usd=None):
    """A pending interactive call propagates; only BudgetExceeded permits a skip."""
    if max_usd is not None and (not math.isfinite(max_usd) or max_usd <= 0):
        raise BudgetExceeded("asset QA authoring budget is exhausted")
    root = Path(cache_dir) if cache_dir else ctx.project.root / "authoring" / "qa"
    folder, comparison = _inputs(root, manifest, preview, library)
    config = ctx.cfg.agents.asset_qa
    max_images = min(4, config.max_images)
    content = [task("Review the candidate asset against its description and the nearest existing assets.")]
    content.append(untrusted("candidate", {
        "kind": manifest.kind, "ref": f"{manifest.name}@{manifest.version}#{manifest.content_sha256}",
        "title": manifest.title, "description": manifest.description, "tags": manifest.tags,
        "params": {name: spec.model_dump(mode="json") for name, spec in manifest.params.items()},
        **({"tier": 2, "tier2_reason": str((report or {}).get("tier2", {}).get("reason", ""))[:300]}
           if manifest.tier == 2 else {}),
    }))
    content.append(image(folder / "candidate.png", "Candidate asset contact sheet"))
    for i, item in enumerate(comparison):
        if item.get("image") and i < max_images - 1:
            if item["image"] != f"nearest-{i}.png":
                raise ValueError("invalid asset review image snapshot")
            content.append(image(folder / item["image"], f"Existing asset {item['ref']}"))
    content.append(untrusted("nearest_assets", [{k: v for k, v in item.items() if k != "image"}
                                               for item in comparison]))
    req, _ = ctx.bound("qa", "asset_review", "asset-review", reel, content,
                       Binding("asset_review", {"content_sha256": manifest.content_sha256}),
                       "Submit {passed, reason, near_copy?}.")
    req.model, req.effort = config.model, config.effort
    req.max_usd, req.max_images = min(.05, config.max_usd, max_usd if max_usd is not None else .05), max_images
    req.max_tokens, req.max_turns, req.max_sessions = min(8000, config.max_tokens), min(2, config.max_turns), 1
    key = hashlib.sha256(f"{req.key()}:{req.model}".encode()).hexdigest()[:24]
    cache = root / f"{key}.json"
    if cache.exists():
        result = _json(cache)
        if result.get("request_key") != key or result.get("content_sha256") != manifest.content_sha256:
            raise ValueError("asset review cache identity mismatch")
        AssetReviewOutput.model_validate({k: result[k] for k in ("passed", "reason", "near_copy")})
        return result
    duplicate = next((item for item in comparison if item.get("similarity", 0) >= .98), None)
    if duplicate:
        result = {"passed": False, "reason": "Reference preview is a near-copy; reuse the existing asset.",
                  "near_copy": duplicate["ref"], "status": "duplicate", "request_key": key,
                  "content_sha256": manifest.content_sha256, "similarity": duplicate["similarity"], "cost_usd": 0.}
        _write_json(cache, result)
        return result
    before = ctx.ledger.spent
    try:
        output = ctx.call(req)
    except BudgetExceeded as exc:
        return {"passed": True, "status": "qa-skipped", "skipped": "budget", "flags": ["qa-skipped"],
                "reason": str(exc), "budget_exhausted": True, "content_sha256": manifest.content_sha256}
    except AgentFailed as exc:
        return {"passed": False, "status": "failed", "reason": str(exc)[:300],
                "content_sha256": manifest.content_sha256}
    result = {**output.model_dump(mode="json"), "status": "reviewed", "request_key": key,
              "content_sha256": manifest.content_sha256, "model": req.model,
              "cost_usd": round(ctx.ledger.spent - before, 6)}
    _write_json(cache, result)
    return result
