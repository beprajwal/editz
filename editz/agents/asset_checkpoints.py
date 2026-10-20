"""Owner-facing asset summaries and deterministic rejection fallbacks."""
from pathlib import Path

from editz.assetlib.models import parse_ref
from editz.assetlib.plan import asset_uses
from editz.assetlib.review_page import summary
from editz.assetlib.store import Library, _json, _read, _write
from editz.edit import Transition, load_plan, save_model
from editz.reel import reel_dir


def assets_summary(ctx, reels):
    from editz.agents.library_tools import library_for
    from editz.agents.crafter import AuthoringSpend
    from editz.config import library_root
    if not (ctx.project.root / "authoring").exists():
        return {"assets": [], "authoring_cost_usd": 0.}
    import hashlib
    spend_file = ctx.project.root / "authoring" / "spend" / \
        hashlib.sha256(ctx.authoring_scope_id.encode()).hexdigest()[:32] / "spend.json"
    cost = 0.
    if spend_file.exists():
        spend = AuthoringSpend(ctx, ctx.authoring_scope_id)
        cost = round(spend.limit - spend.remaining(), 6)
    if not any((root / "objects").exists() for root in (library_root(ctx.cfg), ctx.project.root / "library")):
        return {"assets": [], "authoring_cost_usd": cost}
    lib = library_for(ctx)
    usage = {}
    for reel in reels:
        path = reel_dir(ctx.project, reel) / "expansion.json"
        if path.exists():
            for item in _json(path).get("uses", []):
                usage.setdefault(item["ref"], []).append({"reel": reel, "location": item["location"]})
    rows = []
    for asset in lib.list(status="all"):
        provenance = asset.manifest.provenance
        if provenance.project != ctx.project.name or not (provenance.run or "").startswith(ctx.authoring_scope_id):
            continue
        row = {**summary(asset), "locations": usage.get(asset.ref, [])}
        source = asset.path / "previews" / "sheet.png"
        if source.exists():
            raw = _read(source, 32 * 1024 * 1024)
            if raw.startswith(b"\x89PNG\r\n\x1a\n"):
                path = ctx.project.root / "review" / "assets" / "library" / f"{asset.manifest.content_sha256}.png"
                _write(path, raw)
                row["sheet"] = str(path)
        rows.append(row)
    return {"assets": rows, "authoring_cost_usd": cost}


def assets_panel(page: Path, data: dict) -> str:
    from editz.agents.review import esc, img
    rows = []
    for row in data["assets"]:
        uses = ", ".join(f"reel {u['reel']} · {u['location']}" for u in row["locations"]) or "available for reuse"
        rows.append(f"<tr><td><code>{esc(row['ref'])}</code><br>{esc(row['title'])}</td>"
                    f"<td>{img(page, Path(row['sheet']) if row.get('sheet') else None, row['title'])}</td>"
                    f"<td>{esc(row['status'])}<br>{esc(', '.join(row['flags']))}</td>"
                    f"<td>{esc(uses)}</td><td>{esc(row['cost'].get('measured_ms_per_frame_1080'))} ms/frame</td></tr>")
    return ("<h2>New this run</h2>"
            f"<p>Authoring: ${data['authoring_cost_usd']:.3f}. Assets remain unreviewed until you keep or favourite "
            "them. To reject one, use <code>editz checkpoint &lt;project&gt; --reject-asset &lt;ref&gt;</code>.</p>"
            + ("<table><tr><th>Asset</th><th>Preview</th><th>Review</th><th>Used at</th><th>Measured cost</th></tr>"
               + "".join(rows) + "</table>" if rows else "<p class='muted'>No new assets.</p>"))


def reject_asset(ctx, ref, reels):
    """Reject one asset and leave every affected authored plan renderable."""
    from editz.agents.colorist import invalidate_colorist_asset
    from editz.agents.library_tools import library_for
    from editz.agents.crafter import request_key
    from editz.fsutil import write_json
    library = library_for(ctx)
    asset = library.inspect(ref)
    fullref = asset.ref
    affected = {fullref: asset}
    def matches(value):
        if not value or value.startswith("new:") or "@" not in value:
            return False
        parsed = parse_ref(value)
        return any(parsed.name == item.manifest.name and parsed.version == item.manifest.version and
                   (parsed.hash_prefix is None or item.manifest.content_sha256.startswith(parsed.hash_prefix))
                   for item in affected.values())

    # A rejected dependency blocks its consumers too, including consumers reached
    # through another dependency. Remove their placements or use request fallbacks.
    candidates = library.list(status="all")
    while True:
        dependents = [item for item in candidates if item.ref not in affected and
                      any(matches(required) for required in item.manifest.requires)]
        if not dependents:
            break
        affected.update((item.ref, item) for item in dependents)

    changed = []
    for reel in reels:
        folder = reel_dir(ctx.project, reel)
        plan = load_plan(folder / "plan.json")
        outcome_path = folder / "asset-outcomes.json"
        outcome = _json(outcome_path) if outcome_path.exists() else None
        removed_requests = set()
        replacement = {}
        for request in plan.asset_requests:
            if outcome and matches(outcome["outcomes"].get(request.id)):
                if matches(request.fallback_ref):
                    removed_requests.add(request.id)
                else:
                    replacement[request.id] = request.fallback_ref
            elif matches(request.fallback_ref):
                removed_requests.add(request.id)
        def removed(use):
            return matches(use.ref) or (use.ref.startswith("new:") and use.ref[4:] in removed_requests)
        for clip in plan.clips:
            if clip.transition and clip.transition.asset and removed(clip.transition.asset):
                clip.transition = Transition(type="cut")
            if clip.effects:
                clip.effects.stack = [use for use in clip.effects.stack if not removed(use)]
        plan.filters = [use for use in plan.filters if not removed(use)]
        plan.graphics = [graphic for graphic in plan.graphics if not matches(graphic.template)]
        if matches(plan.look):
            plan.look = None
        plan.asset_requests = [r for r in plan.asset_requests if r.id not in removed_requests]
        if outcome:
            outcome["outcomes"] = {k: replacement.get(k, v) for k, v in outcome["outcomes"].items()
                                   if k not in removed_requests}
            outcome["request_key"] = request_key(plan)
            outcome["details"] = [row for row in outcome.get("details", [])
                                  if row.get("request_id") not in removed_requests]
            for row in outcome.get("details", []):
                if row.get("request_id") in replacement:
                    row.update(ref=replacement[row["request_id"]], status="fallback",
                               reason=f"Owner rejected {fullref}")
        changed.append((folder, plan, outcome))
    owner = library if library.overlay and asset.path.is_relative_to(library.overlay) else \
        Library(library.root, max_bytes=library.max_bytes)
    owner.review(fullref, "reject", note="Rejected at a reel checkpoint")
    for folder, plan, outcome in changed:
        save_model(folder / "plan.json", plan)
        if outcome:
            write_json(folder / "asset-outcomes.json", outcome)
        for affected_ref in affected:
            invalidate_colorist_asset(ctx, plan.reel, affected_ref)
    return "colorist-look" if all(item.manifest.kind == "look" for item in affected.values()) else "crafter"
