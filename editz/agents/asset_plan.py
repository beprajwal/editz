"""Library checks shared by Director submissions and checkpoint rechecks."""
from collections import Counter
import re

from editz.assetlib.expand import AssetLock, expand_plan, has_assets
from editz.assetlib.plan import asset_uses
from editz.assetlib.rendering import check_plan_cost
from editz.assetlib.recipes import ExpansionError
from editz.fx.graph import RenderContext


def invention_caps(ctx, plans):
    levels = ("off", "low", "normal", "bold")
    level = ctx.authoring_invention
    caps = {"off": (0, 0), "low": (1, 1), "normal":
            (ctx.cfg.library.budget.max_new_assets, ctx.cfg.library.budget.max_new_per_kind), "bold": (6, 3)}
    errors, counts = [], Counter()
    for plan in plans:
        if plan.invention and levels.index(plan.invention.level) > levels.index(level):
            errors.append(f"reel {plan.reel}: invention exceeds the run's {level} allowance")
        own = plan.invention.level if plan.invention else level
        total, each = caps[own]
        by_kind = Counter(r.kind for r in plan.asset_requests)
        if sum(by_kind.values()) > total or any(n > each for n in by_kind.values()):
            errors.append(f"reel {plan.reel}: asset requests exceed {own} invention limits")
        counts.update(by_kind)
    total, each = caps[level]
    if sum(counts.values()) > total or any(n > each for n in counts.values()):
        errors.append(f"asset requests across reels exceed the shared {level} invention limits")
    return errors


def _overlap(a, b) -> float:
    return len(set(a) & set(b)) / len(set(b)) if b else 0.0


def justify_inventions(ctx, plan, library) -> list[str]:
    """A recipe or format the Director authored in this run must say, in invention.why, why no fitting library
    asset (tag overlap >= 0.6 with the new one) would do, naming it (spec §5.3)."""
    from editz.assetlib.plan import macro_uses
    from editz.assetlib.store import LibraryError
    errors = []
    for kind, use, where in macro_uses(plan):
        try:
            asset = library.get(use.ref, kind=kind)
        except (LibraryError, ValueError):
            continue  # expansion reports unknown refs
        prov = asset.manifest.provenance
        if prov.origin != "agent" or prov.run != ctx.authoring_scope_id:
            continue
        why = (plan.invention.why if plan.invention else "").lower()
        for row in library.search(kind=kind, limit=30):
            name = row["ref"].split("@")[0]
            if name == asset.manifest.name:
                continue
            if _overlap(asset.manifest.tags, row["tags"]) >= .6 and name not in why:
                errors.append(f"{where}: {asset.manifest.name} is new this run, but the library has the fitting "
                              f"{row['ref']}; reuse it, or name it in invention.why and say what differs")
                break
    return errors


def reuse_rate(ctx, plans, library) -> float | None:
    """Evals (#86): the share of recipe and format uses that reuse library assets rather than ones authored in
    this run; None when no plan uses any."""
    from editz.assetlib.plan import macro_uses
    used = reused = 0
    for plan in plans:
        for kind, use, _ in macro_uses(plan):
            used += 1
            prov = library.get(use.ref, kind=kind).manifest.provenance
            reused += not (prov.origin == "agent" and prov.run == ctx.authoring_scope_id)
    return reused / used if used else None


def check_assets(ctx, plan, info, *, library=None):
    from editz.assetlib.expand import with_auto_sfx
    if not has_assets(with_auto_sfx(plan, ctx.cfg.sfx.auto, getattr(info, "drops", ()))):
        return invention_caps(ctx, [plan])
    from editz.agents.cuts import reel_rate, timings
    from editz.agents.library_tools import library_for
    from editz.transitions import resolve

    errors = invention_caps(ctx, [plan])
    library = library or library_for(ctx)
    placed = {u.ref[4:] for _, u, _ in asset_uses(plan) if u.ref.startswith("new:")}
    for request in plan.asset_requests:
        if request.kind not in ("transition", "effect", "filter", "sound"):
            errors.append(f"{request.id}: requests support transition, effect, filter and sound")
        if request.id not in placed:
            errors.append(f"{request.id}: asset request is not used by this plan")
        words = set(re.findall(r"[a-z0-9-]+", request.intent.lower()))
        for row in library.search(kind=request.kind, limit=30):
            tags = set(row["tags"])
            if tags and len(words & tags) / len(tags) >= .6:
                name = row["ref"].split("@")[0]
                if name not in request.justification.lower():
                    errors.append(f"{request.id}: justify invention against the fitting asset {row['ref']}")
    errors += justify_inventions(ctx, plan, library)
    try:
        from editz.assetlib.store import _json
        from editz.reel import reel_dir
        path = reel_dir(ctx.project, plan.reel) / "assets.lock.json"
        lock = AssetLock.model_validate(_json(path)) if path.exists() else None
        sources = ctx.source_info()
        env = None
        if plan.recipes or plan.format is not None:
            from editz.assetlib.recipes import TimingEnv
            env = TimingEnv.from_beats(info, sources, ctx.cfg.compose)
        try:
            expanded = expand_plan(plan, library, lock=lock, use_fallbacks=True, auto_sfx=ctx.cfg.sfx.auto,
                                   drops=getattr(info, "drops", ()), env=env)
        except ExpansionError as exc:
            return errors + [f"assets: {problem}" for problem in exc.problems]
        resolved = expanded.plan
        spans = timings(resolved, sources, ctx.cfg)
        fps = float(reel_rate(resolved, sources))
        width, height = ctx.cfg.output.size(resolved.aspect)
        contexts = [RenderContext(width=width, height=height, fps=fps, frames=t.out_frames,
                                  beat_period=60. / info.bpm if info.bpm else .5) for t in spans]
        transitions = resolve(resolved, [t.out_frames for t in spans], info.bpm, fps)
        by_clip = {resolved.clips[t.clip].id: t.frames for t in transitions}
        for location, asset in expanded.assets.items():
            constraints = asset.manifest.constraints
            if constraints.needs_beats and not info.beats:
                errors.append(f"{location}: {asset.ref} requires beats")
            if location.startswith("clip:"):
                cid = location.split(":")[1]
                index = next(i for i, c in enumerate(resolved.clips) if c.id == cid)
                frames = by_clip.get(cid, 0) if asset.manifest.kind == "transition" else spans[index].out_frames
                if asset.manifest.kind == "transition" and constraints.same_source and index:
                    if resolved.clips[index - 1].source != resolved.clips[index].source:
                        errors.append(f"{location}: {asset.ref} requires the same source")
            else:
                frames = sum(t.out_frames for t in spans)
            if ((constraints.min_frames is not None and frames < constraints.min_frames) or
                    (constraints.max_frames is not None and frames > constraints.max_frames)):
                errors.append(f"{location}: span violates asset frame constraints")
        if contexts:
            from editz.fx.cost import coefficients_for
            check_plan_cost(expanded, spans, transitions, contexts, ctx.cfg.library.cost,
                            coefficients=coefficients_for(library.root, library.overlay))
    except (ValueError, OSError, KeyError) as exc:
        errors.append(f"assets: {exc}")
    return errors
