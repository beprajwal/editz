"""Director: Scout's ranking + music catalog + font catalog + platforms -> one ReelPlan per reel.

Every plan is normalised (reel number, run options), snapped to the beat grid (cuts.snap_plan) and checked
(length, hook, platform cap, music long enough, fonts and track from the catalogs, sources from --use, --must
ranges, no overlapping clips) before it is accepted; several reels must keep their overlap low and their
hooks distinct; the first clip must open on one of the most dynamic moments (editz.agents.hook, #57). The same
checks back the agent's `check_plan` tool, so it can fix problems before submitting.
"""
import json
import hashlib
from pathlib import Path

from editz.agents.binding import Binding, Bound, binder
from editz.agents.context import MustSpec, RunContext
from editz.agents.cuts import SourceInfo, check_reel, snap_plan
from editz.agents.hook import HookSignals, hook_problems
from editz.agents.prompting import feedback_block, image, task, untrusted
from editz.agents.runner import scrub
from editz.agents.schemas import DirectorOutput, ScoutFile
from editz.agents.scout import ranked
from editz.agents.stills import proxy_still
from editz.agents.tools import DOCS, beats_tool, check_tool, text_preview_tool
from editz.agents.library_tools import DISCOVERY, RECIPE_PREVIEW, authoring_tools, recipe_preview_tool, session_for
from editz.agents.asset_plan import check_assets, invention_caps
from editz.beats import BeatInfo, BeatsError, beats_for
from editz.candidates import load_candidates
from editz.config import fonts_root, graphics_root, music_root
from editz.edit import FontPair, ReelPlan, load_plan
from editz.fonts import FontError, find_family
from editz.graphics import GraphicsError, check_plan_graphics, load_library, reel_fonts
from editz.fonts import load_catalog as load_font_catalog
from editz.music import MusicError, cache_dir, load_catalog, resolve_track
from editz.project import Project
from editz.reel import plan_path

SUBMIT_HELP = "Submit all reel plans together: {plans: [ReelPlan, ...], notes}."


class DirectorError(Exception):
    pass


def allowed_tracks(ctx: RunContext) -> dict[str, Path]:
    """Catalog id -> file. With --music, only that track (by id, path under music/, or a file)."""
    music = music_root(ctx.cfg)
    catalog = load_catalog(music)
    if ctx.opts.music:
        path = resolve_track(music, ctx.opts.music)
        hit = next((t for t in catalog.tracks if (music / t.path).resolve() == path.resolve()), None)
        return {hit.id if hit else ctx.opts.music: path}
    return {t.id: music / t.path for t in catalog.tracks}


def music_summary(ctx: RunContext, tracks: dict[str, Path]) -> list[dict]:
    catalog = load_catalog(music_root(ctx.cfg))
    out = []
    for tid in tracks:
        t = catalog.find(tid)
        out.append({"id": tid, "title": t.title, "artist": t.artist, "tags": t.tags, "mood": t.mood,
                    "genre": t.genre, "bpm": t.bpm, "duration_s": t.duration_s, "energy_mean": t.energy_mean,
                    "trending_on": t.platforms, "attribution": t.attribution} if t else {"id": tid, "note": "forced with --music"})
    return out


def font_summary(ctx: RunContext) -> list[dict]:
    catalog = load_font_catalog(fonts_root(ctx.cfg))
    return [{"family": f.family, "id": f.id, "category": f.category, "moods": f.tags, "roles": f.roles}
            for f in catalog.families]


def _overlap(a: ReelPlan, b: ReelPlan) -> float:
    """Seconds of source time a's clips share with b's."""
    total = 0.0
    for x in a.clips:
        for y in b.clips:
            if x.source == y.source:
                total += max(0.0, min(x.out_s, y.out_s) - max(x.in_s, y.in_s))
    return total


def _source_seconds(p: ReelPlan) -> float:
    return sum(c.out_s - c.in_s for c in p.clips)


class PlanChecker:
    """The Director's checks, shared by submit_result and the check_plan tool."""

    def __init__(self, ctx: RunContext, tracks: dict[str, Path], reels: list[int], existing: dict[int, ReelPlan],
                 pool_size: int, hook_pool: list[tuple[str, float, float]] | None = None):
        self.ctx, self.tracks, self.reels, self.existing, self.pool_size = ctx, tracks, reels, existing, pool_size
        self.hook_pool = hook_pool or []  # (source, in_s, out_s) of the candidates the Director was shown
        self.hook = HookSignals(ctx.project)
        self.sources: dict[str, SourceInfo] = ctx.source_info()
        self.fonts = load_font_catalog(fonts_root(ctx.cfg))
        self._beats: dict[str, BeatInfo] = {}
        self.snapped: list[ReelPlan] = []

    def beats(self, track: str) -> BeatInfo:
        if track not in self._beats:
            self._beats[track] = beats_for(self.tracks[track], cache_dir(music_root(self.ctx.cfg)),
                                            backend=self.ctx.cfg.music.beat_backend)
        return self._beats[track]

    def normalise(self, plan: ReelPlan, reel: int) -> ReelPlan:
        o = self.ctx.opts
        aspects = self.ctx.aspects or [self.ctx.cfg.output.default_aspect]
        update = {"reel": reel, "look": None, "platforms": [], "platform": None, "placement": None,
                  "aspect": aspects[0], "formats": list(aspects[1:]),
                  "clips": [c.model_copy(update={"stitched": None}) for c in plan.clips]}
        if o.platform:
            update["platform"] = o.platform
        elif o.platforms:
            update["platforms"] = list(self.ctx.platforms)
        if o.captions in ("auto", "top", "middle", "bottom"):
            update["placement"] = o.captions
        if o.font:
            reason = plan.fonts.reason if plan.fonts else ""
            update["fonts"] = FontPair(display=o.font[0], body=o.font[1], reason=reason or "forced with --font")
        return ReelPlan.model_validate_json(plan.model_copy(update=update).model_dump_json())

    def one(self, plan: ReelPlan, reel: int) -> tuple[ReelPlan, list[str]]:
        errors: list[str] = []
        plan = self.normalise(plan, reel)
        cfg, opts = self.ctx.cfg, self.ctx.opts
        for c in plan.clips:
            if c.source not in self.ctx.sources:
                errors.append(f"clip {c.id}: source {c.source} is not in this run (allowed: {self.ctx.sources})")
            elif c.source not in self.sources:
                errors.append(f"clip {c.id}: source {c.source} has no probe data")
            elif c.in_s is None:
                errors.append(f"clip {c.id}: give in_s/out_s (source seconds), not frames")
            elif c.out_s > self.sources[c.source].duration_s + 1e-6:
                errors.append(f"clip {c.id}: out_s {c.out_s:g} is past the end of {c.source} "
                              f"({self.sources[c.source].duration_s:.2f}s)")
        if errors:
            return plan, errors
        for i, a in enumerate(plan.clips):
            for b in plan.clips[i + 1:]:
                if a.source == b.source and min(a.out_s, b.out_s) - max(a.in_s, b.in_s) > 0:
                    errors.append(f"clips {a.id} and {b.id} overlap in {a.source}")
        if plan.fonts is not None:
            for name in (plan.fonts.display, plan.fonts.body):
                try:
                    find_family(self.fonts, name)
                except FontError as e:
                    errors.append(str(e))
        if plan.music.track not in self.tracks:
            errors.append(f"music.track {plan.music.track!r} is not a catalog id you were given")
            return plan, errors
        try:
            info = self.beats(plan.music.track)
        except (BeatsError, MusicError) as e:
            return plan, [*errors, f"music.track {plan.music.track}: {e}"]
        plan, snap_errors = snap_plan(plan, info, self.sources, cfg)
        errors += snap_errors
        if snap_errors:
            return plan, errors
        rc = check_reel(plan, info, self.sources, cfg, opts.length_s, self.ctx.cap_s)
        errors += check_assets(self.ctx, plan, info)
        tol = cfg.agents.length_tolerance_s
        if not rc.length_ok:
            errors.append(f"the reel is {rc.length_s:.2f}s; it must be {opts.length_s - tol:g}-{opts.length_s + tol:g}s")
        if not rc.fits_cap:
            errors.append(f"the reel is {rc.length_s:.2f}s, over the shortest platform cap ({self.ctx.cap_s:g}s)")
        # a text-free reel is the brief's choice (#59: "no text"), not a missing hook: no cues at all is fine then
        if not rc.hook_ok and not (opts.brief and not plan.cues):
            errors.append(f"needs a hook cue starting at 0 and ending by {cfg.agents.hook_max_s:g}s")
        if not rc.cuts_ok:
            errors.append(f"cuts are off the beat grid by {rc.cut_offsets} frames")
        for cue in plan.cues:
            if cue.end_s > rc.length_s + 1e-6:
                errors.append(f"cue {cue.text!r} ends at {cue.end_s:g}s, after the reel ({rc.length_s:.2f}s)")
        if plan.graphics:  # #36: templates exist, params fit them, times inside the reel
            try:
                fonts = reel_fonts(fonts_root(cfg), plan.fonts.display if plan.fonts else None,
                                   plan.fonts.body if plan.fonts else None)
                library = load_library(graphics_root(cfg))
                refs = [g.template for g in plan.graphics if "@" in g.template]
                if refs:
                    from editz.agents.library_tools import library_for
                    from editz.assetlib.migrate import augment_graphics
                    assets = library_for(self.ctx)
                    library = augment_graphics(library, {ref: assets.get(ref) for ref in refs})
                errors += check_plan_graphics(plan.graphics, library, fonts, rc.length_s)
            except GraphicsError as e:
                errors.append(f"graphics: {e}")
        if plan.music.start_s + rc.length_s > info.duration_s + 0.05:
            errors.append(f"the track is {info.duration_s:.1f}s; from start_s {plan.music.start_s:g} it can't cover "
                          f"{rc.length_s:.1f}s")
        errors += self.must_errors(plan)
        if plan.clips and self.hook_pool and not self.ctx.opts.must:  # #57 (a --must range may have to open)
            first = plan.clips[0]
            errors += hook_problems(self.hook, self.hook_pool, first.source, first.in_s, first.out_s,
                                    cfg.agents.hook_max_s)
        return plan, errors

    def must_errors(self, plan: ReelPlan) -> list[str]:
        out = []
        for m in self.ctx.opts.must:
            hit = [c for c in plan.clips if c.source == m.source and (
                m.in_s is None or min(c.out_s, m.out_s) - max(c.in_s, m.in_s) > 0)]
            if not hit:
                out.append(f"--must {m.label()}: no clip uses it")
        return out

    def all(self, out: DirectorOutput) -> list[str]:
        if len(out.plans) != len(self.reels):
            return [f"plan exactly {len(self.reels)} reel(s); got {len(out.plans)}"]
        errors, snapped = [], []
        for reel, plan in zip(self.reels, out.plans):
            s, e = self.one(plan, reel)
            snapped.append(s)
            errors += [f"reel {reel}: {x}" for x in e]
        if errors:
            return errors
        everything = {**self.existing, **{r: p for r, p in zip(self.reels, snapped)}}
        errors += invention_caps(self.ctx, list(everything.values()))
        from editz.agents.roles import plan_errors as role_errors
        errors += role_errors(self.ctx, list(everything.values()))
        need = sum(len(p.clips) for p in everything.values())
        if self.pool_size >= 2 * need:  # enough material: reels must be mostly their own
            for r in self.reels:
                for other, q in everything.items():
                    if other != r and _overlap(everything[r], q) > self.ctx.cfg.agents.max_overlap * \
                            _source_seconds(everything[r]):
                        errors.append(f"reel {r} reuses too much of reel {other}'s footage; pick other clips")
        hooks = {}
        for r, p in everything.items():
            for cue in (c for c in p.cues if c.role == "hook"):
                key = cue.text.strip().lower()
                if key in hooks and hooks[key] != r:
                    errors.append(f"reels {hooks[key]} and {r} share the hook {cue.text!r}")
                hooks[key] = r
        if not errors:
            self.snapped = snapped
        return errors

    def env_for(self, plan: ReelPlan):
        """Timing for recipe previews on a draft plan: the probe and its track's beat grid (if known)."""
        from editz.assetlib.recipes import TimingEnv
        try:
            info = self.beats(plan.music.track) if plan.music.track in self.tracks else None
        except (BeatsError, MusicError):
            info = None
        return TimingEnv.from_beats(info, self.sources, self.ctx.cfg.compose)

    def dry_run(self, plan: ReelPlan) -> dict:
        reel = plan.reel if plan.reel in self.reels else self.reels[0]
        snapped, errors = self.one(plan, reel)
        return {"ok": not errors, "problems": [scrub(e) for e in errors],
                "snapped": {"music_start_s": snapped.music.start_s,
                            "clips": [{"id": c.id, "in_s": round(c.in_s, 4), "out_s": round(c.out_s, 4)}
                                      for c in snapped.clips if c.in_s is not None]}}


def _must_still(ctx: RunContext, m: MustSpec, out: Path) -> Path | None:
    if m.in_s is None:
        return None
    return proxy_still(ctx.project, m.source, (m.in_s + m.out_s) / 2, 0.0, 0.0, out)


def run_director(ctx: RunContext, scout: ScoutFile, reels: list[int], existing: dict[int, ReelPlan],
                 feedback: str | None = None, previous: dict[int, ReelPlan] | None = None) -> dict[int, ReelPlan]:
    cands = load_candidates(ctx.project)
    pairs = ranked(ctx, scout, cands)[:ctx.cfg.agents.director_candidates]
    tracks = allowed_tracks(ctx)
    if not tracks:
        raise MusicError("the music catalog is empty: run `editz music scan` (or `editz music fetch`) first")
    if not load_font_catalog(fonts_root(ctx.cfg)).families:
        raise FontError("the font catalog is empty: run `editz fonts sync` (or `editz fonts add`) first")
    if not pairs:
        raise DirectorError("no scored candidates for the selected sources (check --use and `editz candidates`)")

    content = [task(
        f"Plan {len(reels)} reel(s), numbered {reels}. Target length {ctx.opts.length_s:g}s "
        f"(allowed {ctx.opts.length_s - ctx.cfg.agents.length_tolerance_s:g}-"
        f"{ctx.opts.length_s + ctx.cfg.agents.length_tolerance_s:g}s, never above {ctx.cap_s:g}s: the shortest cap "
        f"of {', '.join(ctx.platforms)}). Output frame rate 30. Output formats: "
        f"{', '.join(ctx.aspects or [ctx.cfg.output.default_aspect])} (the first is the one you compose for; text and "
        "framing must also work in the others). The hook must be over by "
        f"{ctx.cfg.agents.hook_max_s:g}s."
        + (f" Use music track {next(iter(tracks))!r}." if ctx.opts.music else "")
        + (f" The font pair is fixed: {ctx.opts.font[0]} + {ctx.opts.font[1]}." if ctx.opts.font else "")
        + (" Every reel must include: " + ", ".join(m.label() for m in ctx.opts.must) + "." if ctx.opts.must else "")
        + (" Earlier reels exist (see existing_reels): keep new reels distinct from them." if existing else ""))]
    hook = HookSignals(ctx.project)
    openings = {c.id: hook.best_opening(c.source, c.in_s, c.out_s, ctx.cfg.agents.hook_max_s) for c, _ in pairs}
    order = sorted((o.energy, cid) for cid, o in openings.items() if o is not None)[::-1]
    hook_rank = {cid: i + 1 for i, (_, cid) in enumerate(order)}
    content.append(untrusted("candidates", [
        {"id": c.id, "source": c.source, "in_s": c.in_s, "out_s": c.out_s, "peak_s": c.peak_s,
         "scout_score": s.score, "tags": s.tags, "description": s.description, "content_type": c.content_type,
         "golden_hour": c.golden_hour,
         **({"hook_energy": openings[c.id].energy, "hook_rank": hook_rank[c.id],
             "best_opening_s": openings[c.id].start_s} if openings.get(c.id) else {})} for c, s in pairs]))
    info = ctx.source_info()
    content.append(untrusted("sources", [{"id": sid, "duration_s": round(info[sid].duration_s, 3), "fps": info[sid].fps}
                                         for sid in ctx.sources if sid in info]))
    content.append(untrusted("music_catalog", music_summary(ctx, tracks)))
    content.append(untrusted("font_catalog", font_summary(ctx)))
    content.append(untrusted("graphics_templates", [t.summary() for t in load_library(
        graphics_root(ctx.cfg)).templates.values()]))
    digest_key = "director:" + hashlib.sha256(json.dumps({"reels": reels, "feedback": feedback},
                                                        sort_keys=True).encode()).hexdigest()[:24]
    session = session_for(ctx, ctx.authoring_scope_id, agent="director", call_id=digest_key, kinds=DIRECTOR_KINDS)
    tags = sorted({tag for _, score in pairs for tag in score.tags})
    from editz.assetlib.builtins import seed_macros
    seed_macros(session.library)  # packaged recipes and formats are offered like any library asset
    # FTS supplies relevance; unfiltered ranked rows keep reuse available when the brief is sparse.
    digest = session.snapshot_digest(digest_key, kinds=("transition", "effect", "filter", "look", "recipe", "format"),
                                     text=" ".join(tags) or None)
    content.append(untrusted("library_digest", digest))
    content.append(task(f"Invention allowance: {ctx.authoring_invention}. Built-in fallback refs are "
                        "cut@1, dissolve@1, slide@1, zoom@1, blur@1, whip@1 and the native effect refs "
                        "push-in@1, vignette-pulse@1, flash@1, glow@1, grain@1. Prefer existing assets; "
                        "every requested invention needs a compatible fallback and a reason for creating it."))
    from editz.agents import roles as dynroles
    role_drafts = dynroles.draft_allowance(ctx)
    guide, offered = dynroles.director_guide(ctx, role_drafts), dynroles.digest(ctx)
    if guide and (offered or role_drafts):  # nothing to pick from or draft: the prompt stays as it was
        content.append(task(guide))
        content.append(untrusted("roles_digest", offered))
    if existing:
        content.append(untrusted("existing_reels", {r: {"hook": [c.text for c in p.cues if c.role == "hook"],
                                                        "clips": [[c.source, c.in_s, c.out_s] for c in p.clips]}
                                                    for r, p in existing.items()}))
    if previous:
        content.append(untrusted("previous_plans", {r: p.model_dump(mode="json") for r, p in previous.items()}))
    if feedback:
        content.append(feedback_block(feedback))
    stills: dict[str, Path] = {}
    for c, _ in pairs[:ctx.cfg.agents.director_images]:
        kf = next((k for k in c.keyframes if k.kind == "moment"), c.keyframes[0] if c.keyframes else None)
        if kf is not None:
            stills[c.id] = ctx.project.root / kf.path
            content.append(image(stills[c.id], c.id))
    for i, m in enumerate(ctx.opts.must):
        if len(stills) < ctx.agent("director").max_images and (p := _must_still(ctx, m, ctx.run_dir / f"must-{i}.png")):
            stills[f"must-{i}"] = p
            content.append(image(p, f"must-{i} ({m.label()})"))
    params = {"tracks": {k: str(v) for k, v in tracks.items()}, "stills": {k: str(v) for k, v in stills.items()},
              "reels": list(reels), "existing": {str(r): p.model_dump(mode="json") for r, p in existing.items()},
              "pool_size": len(pairs), "hook_pool": [[c.source, c.in_s, c.out_s] for c, _ in pairs],
              "library_call": digest_key, **({"role_drafts": role_drafts} if role_drafts else {})}
    req, bound = ctx.bound("director", "director", "director", None, content, Binding("director", params),
                           SUBMIT_HELP)
    ctx.call(req)
    return dict(zip(reels, bound.state.snapped))


# The Director authors recipes and formats itself (spec §4.1); they have no picture, so no asset_preview.
DIRECTOR_AUTHORING = ("asset_schema", "asset_draft", "asset_validate", "asset_save", "asset_fork")
DIRECTOR_KINDS = ("recipe", "format")


@binder("director", "director", DirectorOutput, ("beats", "text_preview", "check_plan", *DISCOVERY, RECIPE_PREVIEW,
                                                 *DIRECTOR_AUTHORING, "role_draft"))
def bind_director(ctx: RunContext, tctx, params: dict) -> Bound:
    tracks = {k: Path(v) for k, v in params["tracks"].items()}
    stills = {k: Path(v) for k, v in params["stills"].items()}
    existing = {int(r): ReelPlan.model_validate_json(json.dumps(p)) for r, p in params["existing"].items()}
    checker = PlanChecker(ctx, tracks, list(params["reels"]), existing, params["pool_size"],
                          [tuple(x) for x in params.get("hook_pool", [])])
    tools = [beats_tool(tctx, tracks), text_preview_tool(tctx, stills),
             check_tool("check_plan", DOCS["check_plan"], ReelPlan, checker.dry_run, tctx)]
    session = session_for(ctx, ctx.authoring_scope_id, agent="director",
                          call_id=params.get("library_call", "director"), kinds=DIRECTOR_KINDS)
    tools += authoring_tools(session, tctx, DISCOVERY)
    tools.append(recipe_preview_tool(session, tctx, checker.env_for))
    tools += authoring_tools(session, tctx, DIRECTOR_AUTHORING)
    if params.get("role_drafts"):
        from editz.agents.roles import role_draft_tool
        tools.append(role_draft_tool(ctx, tctx, int(params["role_drafts"])))
    return Bound(DirectorOutput, tools, checker.all, checker)


def project_plans(project: Project, reels: list[int]) -> dict[int, ReelPlan]:
    return {r: load_plan(plan_path(project, r)) for r in reels if plan_path(project, r).is_file()}
