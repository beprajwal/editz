"""`editz run`: a deterministic state machine over the pipeline's stages.

    probe -> telemetry -> proxy -> candidates -> scout -> director -> [x-*] -> crafter -> checkpoint-1
    per reel: colorist-base -> stitch-frames -> track -> cameraman -> [x-*] -> reframe -> colorist-look -> [x-*]
              -> compose -> [x-*] -> qa (-> back to a stage, at most [agents] redo_limit times each)
              -> checkpoint-2 -> export

[x-*] are the hook points of dynamic roles (editz/agents/roles.py): a role the Director put in a reel's plan runs
there as stage x-<slug> (after-director, after-cameraman, after-colorist-look, before-qa), roles of one hook in
name order. A role that fails is skipped (status skipped, logged); it never fails the run.

Every stage records status/<stage>.status.json (per reel: status/<n>/<stage>.status.json) through Plan 2a's
stage(). A re-run skips a stage whose status is ok/skipped and whose outputs are there, unless `--from`
names it or an earlier stage, or an earlier stage of the same reel ran again in this run. The orchestrator
stops at the first failure and prints the command that resumes there. Media work goes through Engines, so
tests can stand in for the container (probe, telemetry, stitch) and the vision extra (track).
"""
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import ValidationError

from editz.agents import asset_checkpoints, cameraman, colorist, crafter, director, qa, scout
from editz.agents import roles as dynroles
from editz.agents.checkpoints import CheckpointUnavailable, Console, ConsoleDecider, Decider, Decision
from editz.agents.context import RunContext
from editz.agents.interactive import AwaitingAgent, AwaitingCheckpoint
from editz.agents.cuts import timings
from editz.agents.prompting import Untrusted
from editz.agents.review import draft_page, plan_page, plan_section
from editz.agents.revisions import Revisions
from editz.agents.runner import AgentFailed, scrub
from editz.agents.schemas import REDO_ORDER, QAOutput
from editz.agents.stills import StitchedClip, proxy_still
from editz.agents.usage import BudgetExceeded
from editz.assetlib.expand import expand_project
from editz.assetlib.models import parse_ref
from editz.assetlib.plan import AssetUse
from editz.assetlib.store import LibraryError as AssetLibraryError, _json as asset_json
from editz.beats import BeatsError
from editz.candidates import CandidatesError, current_candidates, load_candidates, run_candidates
from editz.aspects import fit_long
from editz.camera import lens, path_for
from editz.compose import ComposeError, PlanProblem, compose_current, load_draft, plan_digest, run_compose_all
from editz.config import Config, fonts_root, luts_root, music_root
from editz.edit import EditError, ReelPlan, load_camera, load_plan, save_model
from editz.export import ExportError, export_current, run_export
from editz.ff import FFmpegError
from editz.fonts import FontError, find_family
from editz.fonts import load_catalog as load_font_catalog
from editz.fsutil import read_json, write_json
from editz.grade import GradeError
from editz.heading import measure as measure_heading
from editz.library import LibraryError, cube_path
from editz.music import MusicError, load_catalog
from editz.platforms import PlatformError, safe_zone_for, select_outputs
from editz.preview import PreviewError
from editz.probe import ProbeError, load_probe, run_probe
from editz.project import Project, ProjectError
from editz.proxy import ProxyError, run_proxy
from editz.raster import RasterError
from editz.reel import ReelError, camera_path, plan_path, reel_dir, resolve_clip, resolve_reel
from editz.reframe import ReframeError, clip_sweeps, load_reframed, push_of, run_reframe_all
from editz.reframe import fingerprint as reframe_fingerprint
from editz.status import read_status, stage
from editz.stitch import StitchError, StitchJob, StitchParams, cached_result, run_stitch_jobs
from editz.telemetry import TelemetryError, run_telemetry
from editz.textpreview import TextError, TextSpec, text_preview
from editz.timeline import TimelineError, clip_frames
from editz.track import TrackError, TrackFile, run_track, stitched_input
from editz.vision import VisionMissing

SAME_EDIT = object()  # a stage result: the edit itself didn't change (Plan 5: only a new output format was made)
PROJECT_STAGES = ("probe", "telemetry", "proxy", "candidates", "scout", "director", "crafter", "checkpoint-1")
REEL_STAGES = ("colorist-base", "stitch-frames", "track", "cameraman", "reframe", "colorist-look", "compose", "qa",
               "checkpoint-2", "export")
STAGES = PROJECT_STAGES + REEL_STAGES
ROLE_STAGE = r"^x-[a-z0-9][a-z0-9-]{0,47}$"  # a dynamic role's stage name (its agent id)
STAGE_ERRORS = (AgentFailed, BudgetExceeded, director.DirectorError, BeatsError, CandidatesError, ComposeError, EditError, ExportError,
                FFmpegError, FontError, GradeError, LibraryError, AssetLibraryError, MusicError, PlatformError, PreviewError,
                ProbeError, ProjectError, ProxyError, RasterError, ReelError, ReframeError, StitchError,
                TelemetryError, TimelineError, TrackError, CheckpointUnavailable,
                ValidationError)  # a model rebuilt by stage code after the agent's answer was accepted


class StageFailed(Exception):
    def __init__(self, stage: str, reel: int | None, error: Exception):
        super().__init__(f"{stage}{f' (reel {reel})' if reel else ''}: {error}")
        self.stage, self.reel = stage, reel


class QABlocked(Exception):
    """--auto refused to approve a draft with major QA issues against the brief."""


class Stopped(Exception):
    """The user quit at a checkpoint; everything so far is saved."""


ROLE_ERRORS = STAGE_ERRORS + (KeyError, OSError, ValueError)  # a role that hits any of these is skipped


def _probe(project: Project, cfg: Config, force: bool = False) -> bool:
    result, probed = run_probe(project, cfg.sdk, force, overrides={k: v.layout for k, v in cfg.sources.items()})
    bad = [p.id for p in result.sources.values() if not p.ok]
    if bad:
        raise ProbeError(f"probe failed for: {', '.join(bad)}")
    return bool(probed)


def _candidates(project: Project, cfg: Config, force: bool = False) -> bool:
    if not force and current_candidates(project, cfg) is not None:
        return False
    run_candidates(project, cfg)
    return True


@dataclass
class Engines:
    """The media side. Defaults are the real editz functions. The four analysis stages take (project, cfg, force):
    `--from probe|telemetry|proxy|candidates` redoes them (and everything after) instead of using their caches."""

    probe: Callable[[Project, Config, bool], bool] = _probe
    telemetry: Callable[[Project, Config, bool], bool] = lambda p, c, force=False: bool(run_telemetry(p, c.sdk, force))
    proxy: Callable[[Project, Config, bool], bool] = lambda p, c, force=False: bool(run_proxy(p, c, force)[0])
    candidates: Callable[[Project, Config, bool], bool] = _candidates
    stitch: Callable[[Project, Config, list[StitchJob]], list[dict]] = \
        lambda p, c, jobs: run_stitch_jobs(p, c.sdk, jobs)
    track: Callable = lambda p, inp, c, a, b: run_track(p, inp, c, a, b)
    reframe: Callable = lambda p, n, c: run_reframe_all(p, n, c)  # every output format of the plan (Plan 5)
    compose: Callable = lambda p, n, c, mode, replace: run_compose_all(p, n, c, mode=mode, replace_text=replace)
    export: Callable = lambda p, n, c, platforms, platform: run_export(p, n, c, platforms=platforms,
                                                                       platform=platform)
    heading: Callable = lambda p, source: measure_heading(p, source)  # bike forward (issue #65), cached per source


@dataclass
class RunState:
    """runs/<ts>/run.json: what this run decided (QA send-backs count against redo_limit per stage)."""

    redos: dict[int, dict[str, int]] = field(default_factory=dict)
    events: list[dict] = field(default_factory=list)


class Pipeline:
    def __init__(self, ctx: RunContext, console: Console, engines: Engines | None = None,
                 decider: Decider | None = None):
        self.ctx, self.console, self.engines = ctx, console, engines or Engines()
        self.decider = decider or ConsoleDecider(console)
        if hasattr(self.decider, "asset_context"):
            self.decider.asset_context = ctx
        self.project, self.cfg, self.opts = ctx.project, ctx.cfg, ctx.opts
        self.revisions = Revisions(self.project.root)  # feedback and send-back counts that outlive a process
        self.state = RunState(redos=self.revisions.redos())
        self._scout = None
        self._roles: tuple[str, dynroles.Selection] | None = None
        self._roles_ran: dict[tuple[int, str], str] = {}  # (reel, agent) -> plan digest a role ran on here
        self.start = self.position(self.opts.from_stage) if self.opts.from_stage else (len(STAGES), 0, "")

    # ---- bookkeeping ---------------------------------------------------------------------------------------

    def log(self, **event) -> None:
        self.state.events.append(event)
        self.revisions.save_redos(self.state.redos)
        write_json(self.ctx.run_dir / "run.json", {"options": _jsonable(self.opts), "redos": self.state.redos,
                                                   "events": self.state.events})

    def position(self, name: str) -> tuple[int, int, str]:
        """Where a stage runs: a built-in stage by its index, a role right after its hook's anchor stage (roles
        of one hook by name), so `--from x-<slug>` redoes that role and everything after it."""
        if not name.startswith("x-"):
            return STAGES.index(name), 0, ""
        role = self.roles().agents().get(name)
        if role is None:
            raise StageFailed(name, None, EditError(f"no reel of {self.project.name} runs the role {name} (its "
                                                    "plan's roles)"))
        return STAGES.index(dynroles.HOOK_ANCHOR[role.spec.hook]), 1, role.spec.slug

    def forced(self, name: str) -> bool:
        return self.position(name) >= self.start

    # ---- dynamic roles ---------------------------------------------------------------------------------------

    def roles(self) -> dynroles.Selection:
        """The roles of this run, from the plans' `roles` (reloaded when a plan's roles change)."""
        plans = {}
        for r in range(1, self.opts.reels + 1):
            if plan_path(self.project, r).is_file():
                try:
                    plans[r] = self.plan(r)
                except EditError:
                    continue
        key = json.dumps({r: p.roles for r, p in plans.items()}, sort_keys=True)
        if self._roles is None or self._roles[0] != key:
            selection = dynroles.select(self.ctx, plans)
            for note in selection.skipped:
                self.console.say(f"  ! {note}")
                self.log(roles_skipped=note)
            self._roles = (key, selection)
        return self._roles[1]

    def reel_stages(self, n: int) -> list[str]:
        """REEL_STAGES with the reel's roles at their hooks."""
        sel = self.roles()
        out = []
        for name in REEL_STAGES:
            out.append(name)
            out += [r.agent for hook, anchor in dynroles.HOOK_ANCHOR.items() if anchor == name
                    for r in sel.at(n, hook)]
        return out

    def role_done(self, n: int, name: str) -> bool:
        role = self.roles().agents().get(name)
        if role is None or not self.ok(name, n):
            return False
        s = read_status(self.project.root, name, n)
        return s.status == "skipped" or dynroles.load_result(self.ctx, role=role, reel=n) is not None

    def run_role(self, n: int, name: str) -> None:
        """One role on one reel, inside its stage: skipped (and logged) on any failure, never fatal."""
        role = self.roles().agents()[name]

        def go():
            try:
                out = dynroles.run_stage(self.ctx, role, n, self.plan(n), self.pairs(), self._scout)
            except (AwaitingAgent, AwaitingCheckpoint):
                raise
            except ROLE_ERRORS as e:
                out = f"{type(e).__name__}: {scrub(str(e))}"
            if isinstance(out, str):
                dynroles.result_path(self.ctx, n, role.spec.slug).unlink(missing_ok=True)  # never a stale patch
                self.log(stage=name, reel=n, role=role.ref, skipped=out)
                return f"role skipped: {out}"
            problem = self.check_role_patch(n, role)
            if problem:
                dynroles.result_path(self.ctx, n, role.spec.slug).unlink(missing_ok=True)
                self.log(stage=name, reel=n, role=role.ref, dropped=problem)
                return f"role skipped: its result was dropped: {problem}"
            self.log(stage=name, reel=n, role=role.ref, output=role.spec.output)
            return None

        self.step(name, n, go)
        self._roles_ran[(n, name)] = dynroles.plan_sha(self.plan(n))

    def after_director(self, reels: list[int]) -> set[int]:
        """The after-director roles of these reels (before the Crafter, so their asset requests are crafted).
        A role runs again when its reel's plan changed since its result was made, or on --from."""
        ran = set()
        for r in reels:
            for role in self.roles().at(r, "after-director"):
                sha, key = dynroles.plan_sha(self.plan(r)), (r, role.agent)
                current = self._roles_ran.get(key) == sha if key in self._roles_ran else (
                    not self.forced(role.agent) and self.role_done(r, role.agent)
                    and (dynroles.load_result(self.ctx, r, role) or {}).get("plan_sha") in (sha, None))
                if current:
                    self.step(role.agent, r, lambda: None, skip="done")
                    continue
                self.run_role(r, role.agent)
                ran.add(r)
        return ran

    def check_role_patch(self, n: int, role) -> str | None:
        """#108: the role's additions are applied in expansion; the result must expand (its patch applied, not
        dropped) and pass the Director's asset checks, or the whole result is dropped."""
        if role.spec.output not in ("plan-patch", "sfx-cues"):
            return None
        try:
            expanded = expand_project(self.project, n, self.cfg, plan=self.plan(n))
            dropped = [d["dropped"] for d in expanded.deferred if d.get("source") == f"role {role.agent}"]
            if dropped:
                return scrub(dropped[0])
            self.check_asset_compatibility(expanded.plan)
        except (ValueError, OSError, EditError, MusicError) as e:
            return scrub(str(e))
        return None

    def stage_role(self, n: int, name: str, feedback: str | None):
        self.run_role(n, name)
        role = self.roles().agents()[name]
        saved = dynroles.load_result(self.ctx, n, role) or {}
        if role.spec.hook == "before-qa" and saved.get("output") in ("plan-patch", "sfx-cues"):
            return self.stage_compose(n, None)  # the draft must carry what the role added before QA sees it
        return None

    def ok(self, name: str, reel: int | None = None) -> bool:
        s = read_status(self.project.root, name, reel)
        return s is not None and s.status in ("ok", "skipped")

    def step(self, name: str, reel: int | None, fn: Callable[[], object], skip: str | None = None):
        """Run fn inside stage(); `skip` records a skipped status instead. Known errors become StageFailed."""
        label = f"{name}" + (f" [reel {reel}]" if reel else "")
        try:
            with stage(self.project.root, name, reel) as run:
                if skip is not None:
                    run.skip(skip)
                    self.console.say(f"  = {label}: {skip}")
                    return None
                self.console.say(f"  > {label}")
                result = fn()
                if isinstance(result, str):  # a stage may report why it did nothing
                    run.skip(result)
                return result
        except STAGE_ERRORS as e:
            self.log(stage=name, reel=reel, failed=str(e))
            raise StageFailed(name, reel, e) from e

    def guard(self, name: str, reel: int | None, fn: Callable[[], object]):
        """Work outside a stage's own step() (page rendering, loading plans): a known error is recorded as the
        stage's failed status and raised as StageFailed, never a traceback. Success records nothing."""
        try:
            return fn()
        except STAGE_ERRORS as e:
            try:
                with stage(self.project.root, name, reel):
                    raise e
            except STAGE_ERRORS:
                pass
            self.log(stage=name, reel=reel, failed=str(e))
            raise StageFailed(name, reel, e) from e

    def plan(self, reel: int) -> ReelPlan:
        """The authored plan, including placeholders; all plan mutations start here."""
        return load_plan(plan_path(self.project, reel))

    def resolved_plan(self, reel: int) -> ReelPlan:
        """A pinned copy for renderers and readonly review, never the editable source."""
        try:
            return expand_project(self.project, reel, self.cfg, plan=self.plan(reel)).plan
        except (ValueError, OSError) as exc:
            raise EditError(f"reel {reel} assets: {exc}") from exc

    def save_plan(self, plan: ReelPlan) -> None:
        save_model(plan_path(self.project, plan.reel), plan)

    def craft(self, reels: list[int]) -> set[int]:
        """The after-director roles, then the Crafter: resume the durable controller before review; report the
        reels whose roles ran or whose asset outcomes changed."""
        changed = self.after_director(reels)

        def go():
            before = {}
            for reel in reels:
                path = reel_dir(self.project, reel) / "asset-outcomes.json"
                before[reel] = asset_json(path, 1024 * 1024).get("outcomes", {}) if path.exists() else {}
            plans = [self.plan(reel) for reel in reels]
            outcomes = crafter.run_crafter(self.ctx, plans)
            for plan in plans:
                eligible = []
                for request in plan.asset_requests:
                    chosen = parse_ref(outcomes[plan.reel][request.id])
                    fallback = parse_ref(request.fallback_ref)
                    if (chosen.name != fallback.name or chosen.version != fallback.version or
                            (fallback.hash_prefix and not (chosen.hash_prefix or "").startswith(fallback.hash_prefix))):
                        eligible.append(request.id)
                try:
                    resolved = self.resolved_plan(plan.reel)
                    if eligible:
                        self.check_asset_compatibility(resolved)
                except EditError as exc:
                    if not eligible:
                        raise
                    outcomes[plan.reel] = crafter.fallback_outcomes(
                        self.ctx, plan, str(exc), request_ids=eligible)
                    self.check_asset_compatibility(self.resolved_plan(plan.reel))
            return {reel for reel in reels if before[reel] != outcomes.get(reel, {})}

        return self.step("crafter", None, go) | changed

    def check_asset_compatibility(self, plan: ReelPlan) -> None:
        """Check resolved placements against the real timeline, beats and cost caps."""
        tracks = director.allowed_tracks(self.ctx)
        if plan.music.track not in tracks:
            raise MusicError(f"music.track {plan.music.track!r} is not an allowed catalog track")
        info = director.beats_for(tracks[plan.music.track], director.cache_dir(music_root(self.cfg)),
                                  backend=self.cfg.music.beat_backend)
        errors = director.check_assets(self.ctx, plan, info)
        if errors:
            raise EditError(f"reel {plan.reel} assets: " + "; ".join(errors))

    def apply_colorist_assets(self, reel: int, plan: ReelPlan, legacy_name: str | None) -> ReelPlan:
        """Switch Colorist choices while preserving filters authored outside Colorist."""
        path = reel_dir(self.project, reel) / "colorist-applied-assets.json"
        previous = asset_json(path, 64 * 1024) if path.exists() else {}
        managed = [AssetUse.model_validate(value) for value in previous.get("filters", [])]
        filters = list(plan.filters)
        if plan.look == previous.get("look"):
            for use in managed:
                if use in filters:
                    filters.remove(use)
        ref, selected = colorist.selected_assets(self.ctx, reel, legacy_name)
        added = []
        for use in selected:
            if use not in filters:
                filters.append(use)
                added.append(use)
        resolved = ReelPlan.model_validate_json(plan.model_copy(
            update={"look": ref or legacy_name, "filters": filters}).model_dump_json())
        write_json(path, {"version": 1, "look": resolved.look,
                          "filters": [use.model_dump(mode="json") for use in added]})
        return resolved

    # ---- the run ---------------------------------------------------------------------------------------------

    def run(self) -> list[int]:
        """Run to the end; returns the reels exported. Raises StageFailed or Stopped."""
        for name in ("probe", "telemetry", "proxy", "candidates"):
            fn = getattr(self.engines, name)
            force = self.forced(name)
            self.step(name, None, lambda fn=fn, force=force: None if fn(self.project, self.cfg, force)
                      else "up to date")
        cands = load_candidates(self.project)
        if self.forced("scout") or not scout.is_current(self.ctx, cands):
            self._scout = self.step("scout", None, lambda: scout.run_scout(self.ctx, rescore=self.forced("scout")))
        else:
            self.step("scout", None, lambda: None, skip="scout.json matches the candidates")
        self._scout = scout.load_scout(self.ctx)
        reels = list(range(1, self.opts.reels + 1))
        todo = [r for r in reels if self.forced("director") or not plan_path(self.project, r).is_file()
                or not self.ok("director", r)]
        waiting = self.revisions.get("director")  # a Director redo that a previous run didn't finish
        if waiting is not None:
            self.direct(waiting["reels"], self.revisions.text("director"))
            todo = sorted(set(todo) | set(waiting["reels"]))
            todo_new = [r for r in todo if r not in waiting["reels"] and not self.ok("director", r)]
            if todo_new:
                self.direct(todo_new)
        elif todo:
            self.direct(todo)
        crafted = self.craft(reels)
        pending = [r for r in reels if r in todo or r in crafted or self.forced("checkpoint-1")
                   or self.revisions.get(f"{r}:asset-review") or not self.ok("checkpoint-1", r)]
        if pending:
            self.checkpoint1(pending)
        self.sync_formats(reels)
        done = []
        for r in reels:
            self.reel(r, rerun=r in todo or r in pending)
            done.append(r)
        return done

    def sync_formats(self, reels: list[int]) -> None:
        """`--aspects` on a later run (Plan 5): an existing plan takes the run's formats, so a format can be added
        or dropped without redoing the edit (the formats it already has are reused by their own fingerprints).
        Its own format can't change here: that is a new edit (`--from director`). Without --aspects, a plan
        keeps the formats it has."""
        if not self.opts.aspects:
            return
        want = list(self.ctx.aspects)
        for r in reels:
            plan = self.guard("director", r, lambda r=r: self.plan(r))
            if plan.outputs() == want:
                continue
            if plan.aspect != want[0]:
                raise StageFailed("director", r, EditError(
                    f"reel {r} is composed for {plan.aspect}; --aspects must start with it (or redo the edit with "
                    "--from director)"))
            self.save_plan(plan.model_copy(update={"formats": want[1:]}))
            self.log(formats=r, aspects=want)
            self.console.say(f"  ~ reel {r}: formats now {', '.join(want)}")

    def direct(self, reels: list[int], feedback: str | None = None) -> None:
        existing = {r: p for r, p in self.guard("director", reels[0], lambda: director.project_plans(
            self.project, list(range(1, 21)))).items() if r not in reels}
        previous = self.guard("director", reels[0], lambda: director.project_plans(self.project, reels)) \
            if feedback else None
        for r in reels:
            reel_dir(self.project, r).mkdir(parents=True, exist_ok=True)
        if feedback:
            self.revisions.remember("director", feedback, reels=list(reels))

        def go():
            plans = director.run_director(self.ctx, self._scout, reels, existing, feedback, previous)
            for p in plans.values():
                self.save_plan(p)
            return None

        self.step("director", reels[0], go)  # one call plans every reel; each reel records the outcome
        for r in reels[1:]:
            self.step("director", r, lambda: None)
        if feedback:
            self.revisions.done("director")

    # ---- checkpoint 1 ----------------------------------------------------------------------------------------

    def render_plans(self, reels: list[int]) -> Path:
        page = self.project.root / "review" / "plan.html"
        sections = [self.plan_section(page, r) for r in reels]
        rows = dynroles.page_rows(self.ctx, self.roles(), reels)
        return plan_page(page, self.project.name, sections,
                         asset_summary=asset_checkpoints.assets_summary(self.ctx, reels), **({"roles": rows} if rows else {}))

    def plan_section(self, page: Path, reel: int) -> str:
        plan = self.resolved_plan(reel)
        sources = self.ctx.source_info()
        ts = timings(plan, sources, self.cfg)
        spans = [(t.start_s, t.end_s) for t in ts]
        cands = load_candidates(self.project)
        pairs = scout.ranked(self.ctx, self._scout, cands) if self._scout else []
        assets = self.project.root / "review" / "assets" / f"reel-{reel}"
        thumbs = {}
        for c in plan.clips:
            yaw, pitch = scout.hint_for(pairs, c.source, c.in_s, c.out_s)
            thumbs[c.id] = [proxy_still(self.project, c.source, c.in_s + (c.out_s - c.in_s) * f, yaw, pitch,
                                        assets / f"{c.id}-{k}.jpg", size=(320, 180))
                            for k, f in enumerate((0.1, 0.5, 0.9))]
        hook, note = self.hook_preview(plan, pairs, assets / "hook.png")
        probe = load_probe(self.project)
        ranges = []
        for c in plan.clips:
            sp = probe.sources[c.source]
            ranges.append({"source": c.source, "files": self.project.source(c.source).files, "in_s": c.in_s,
                           "out_s": c.out_s, "frames": clip_frames(c, sp.fps, sp.frame_count)})
        track = load_catalog(music_root(self.cfg)).find(plan.music.track)
        return plan_section(page, plan, spans, thumbs, hook, note, ranges,
                            f"{track.title} ({track.id})" if track else plan.music.track, self.ctx.cap_s)

    def hook_preview(self, plan: ReelPlan, pairs, out: Path) -> tuple[Path | None, str]:
        hooks = [c for c in plan.cues if c.role == "hook"]
        if not hooks or plan.fonts is None:
            return None, "no hook text"
        first = plan.clips[0]
        yaw, pitch = scout.hint_for(pairs, first.source, first.in_s, first.out_s)
        size = fit_long(self.cfg.output.size(plan.aspect), 960)  # 540x960 for 9:16
        names = select_outputs(self.cfg, plan.outputs(), self.opts.platforms, self.opts.platform)[plan.aspect]
        still = proxy_still(self.project, first.source, first.in_s, yaw, pitch, out.with_name("hook-still.png"),
                            fov=lens(70, *size).h_fov, size=size)
        try:
            catalog = load_font_catalog(fonts_root(self.cfg))
            spec = TextSpec("hook", hooks[0].text, find_family(catalog, plan.fonts.display), position="middle")
            text_preview(still, out, [spec], self.cfg, fonts_root(self.cfg),
                         safe_zone_for(self.cfg, names, plan.aspect), names, size=size, aspect=plan.aspect)
            return out, f"{plan.fonts.display} on the first clip"
        except (TextError, FontError, RasterError) as e:
            return None, f"hook preview unavailable: {e}"

    def checkpoint1(self, reels: list[int]) -> None:
        while True:
            page = self.guard("checkpoint-1", reels[0], lambda: self.render_plans(reels))
            decision = Decision("approve") if self.opts.auto else self.decider.checkpoint1(page, reels)
            self.log(checkpoint=1, reels=reels, decision=decision.action, text=decision.text)
            if decision.action == "approve":
                # the plan files may have been edited by hand since the Director wrote them: approve only plans
                # that pass the Director's checks (nothing is rewritten here)
                problems = self.recheck(reels, save=False)
                if problems:
                    for p in problems:
                        self.console.say(f"  ! {p}")
                    if self.opts.auto:
                        raise StageFailed("checkpoint-1", reels[0], EditError("; ".join(problems)))
                    self.console.say("  ! approval rejected: fix reels/<n>/plan.json (or give feedback) before "
                                     "approving again")
                    self.commit()  # this approval is used up: the next round needs a new answer
                    continue
                for r in reels:
                    self.step("checkpoint-1", r, lambda: None)
                    self.revisions.done(f"{r}:asset-review")
                self.commit()
                return
            if decision.action == "quit":
                raise Stopped(f"stopped at checkpoint 1; resume with `editz run {self.project.name}`")
            if decision.action == "reject-asset":
                target = self.guard("checkpoint-1", reels[0], lambda: asset_checkpoints.reject_asset(
                    self.ctx, decision.text, reels))
                text = f"Owner rejected asset {decision.text}; use the saved fallback."
                for reel in reels:
                    self.revisions.remember(f"{reel}:asset-review", text)
                if target != "crafter":
                    self.revisions.remember("director", text, reels=list(reels))
                self.commit()
                if target != "crafter":
                    self.direct(reels, text)
                self.craft(reels)
                continue
            if decision.action == "edited":
                self.commit()
                problems = self.recheck(reels)
                for p in problems:
                    self.console.say(f"  ! {p}")
                if not problems:
                    self.craft(reels)
                continue
            self.revisions.remember("director", decision.text, reels=list(reels))  # before the answer is used up
            self.commit()
            self.direct(reels, decision.text)
            self.craft(reels)

    def commit(self) -> None:
        """The checkpoint answer has been acted on (or its feedback saved): the decider may consume it."""
        commit = getattr(self.decider, "commit", None)
        if commit is not None:
            commit()

    def recheck(self, reels: list[int], save: bool = True) -> list[str]:
        """Hand-edited plans: strict schema, then the Director's checks; good plans are saved snapped."""
        checker = director.PlanChecker(self.ctx, director.allowed_tracks(self.ctx), reels, {}, 0)
        problems = []
        for r in reels:
            try:
                plan = self.plan(r) if save else self.resolved_plan(r)
            except EditError as e:
                problems.append(str(e))
                continue
            snapped, errors = checker.one(plan, r)
            if errors:
                problems += [f"reel {r}: {e}" for e in errors]
            elif save:
                self.save_plan(snapped)
        return problems

    # ---- per reel --------------------------------------------------------------------------------------------

    def reel(self, n: int, rerun: bool = False) -> None:
        i, ran = 0, rerun
        # feedback a previous run saved but didn't finish acting on: those stages redo it with the same request
        feedback = {s: self.revisions.text(f"{n}:{s}") for s in REEL_STAGES if self.revisions.get(f"{n}:{s}")}
        stages = self.reel_stages(n)
        while i < len(stages):
            name = stages[i]
            if not (ran or name in feedback or self.forced(name) or not self.done(n, name)):
                self.step(name, n, lambda: None, skip="done")
                i += 1
                continue
            had = name in feedback
            if name.startswith("x-"):
                jump = self.stage_role(n, name, feedback.pop(name, None))
            else:
                jump = getattr(self, "stage_" + name.replace("-", "_"))(n, feedback.pop(name, None))
            if had:
                self.revisions.done(f"{n}:{name}")
            if jump is SAME_EDIT:  # only new output formats were made: later stages still check their own state
                i += 1
                continue
            ran = True
            if jump is None:
                i += 1
                continue
            target, text = jump
            if target == "director":
                self.redo_director(n, text)
                stages = self.reel_stages(n)  # the new plan may run other roles
                i = 0
            else:
                feedback[target] = text
                self.revisions.remember(f"{n}:{target}", text)
                i = stages.index(target)

    def done(self, n: int, name: str) -> bool:
        """A stage is done when its status is ok/skipped AND the artifacts it produced are still there and
        match the current plan: deleting or corrupting one makes the stage run again."""
        if name.startswith("x-"):
            return self.role_done(n, name)
        if not self.ok(name, n):
            return False
        try:
            plan = self.resolved_plan(n)
            ids = {c.id for c in plan.clips}
            if name == "colorist-base":
                return set(colorist.load_grade(self.ctx, n).base) == ids
            if name == "stitch-frames":
                return all(c.stitched and cached_result(self.project, c.stitched) for c in plan.clips)
            if name == "track":
                return self.tracks_done(n, plan)
            if name == "cameraman":
                camera = load_camera(camera_path(self.project, n))
                return set(camera.clips) == ids and all(camera.clips[c.id].measured_on == c.stitched
                                                        for c in plan.clips)
            if name == "reframe":  # every output format (Plan 5): a missing or outdated one makes it run again
                for fmt in plan.outputs():
                    gen, meta = load_reframed(self.project, n, fmt)
                    if set(meta["clips"]) != ids or not all(_nonempty(gen / m["file"]) for m in meta["clips"].values()):
                        return False
                    if (meta["width"], meta["height"]) != self.cfg.output.size(fmt):  # [output.sizes] changed
                        return False
                return self.reframes_current(n)
            if name == "colorist-look":
                if plan.look is None:
                    return colorist.selection_complete(self.ctx, n, None)
                if "@" in plan.look:
                    from editz.assetlib.migrate import resolved_look
                    expanded = expand_project(self.project, n, self.cfg, plan=self.plan(n))
                    return _nonempty(resolved_look(expanded.assets["look"]).cube)
                return _nonempty(cube_path(luts_root(self.cfg), plan.look))  # verifies the library entry too
            if name in ("compose", "qa", "checkpoint-2", "export"):
                for fmt in plan.outputs():
                    gen, report = load_draft(self.project, n, fmt)
                    if not _nonempty(gen / "draft.mp4") or report.get("plan_digest") != plan_digest(plan):
                        return False  # a format without a draft, or one made from another plan
                    if not compose_current(self.project, n, self.cfg, fmt, self.opts.captions):
                        return False  # compose would make another draft now (resized, new zones, fonts, ...)
            if name == "qa":
                return qa.qa_current(self.ctx, n, plan)  # a verdict on every current draft (Plan 5)
            if name == "export":
                return export_current(self.project, n, self.cfg, self.opts.platforms, self.opts.platform) is not None
        except (EditError, ReframeError, ComposeError, ReelError, LibraryError, OSError, ValueError, KeyError):
            return False
        return True

    def reframes_current(self, n: int) -> bool:
        """Every format's reframed clips were made from the current stitched frames, camera path, size and
        [reframe] settings (the fingerprint reframe itself would compute)."""
        plan, camera = self.resolved_plan(n), load_camera(camera_path(self.project, n))
        inputs = resolve_reel(self.project, plan, camera)
        for fmt in plan.outputs():
            _, meta = load_reframed(self.project, n, fmt)
            swept = clip_sweeps(self.project, plan, camera, inputs, fmt, self.cfg)
            for inp in inputs:
                want = reframe_fingerprint(inp, path_for(camera.clips[inp.clip.id], fmt), self.cfg.reframe,
                                           self.cfg.output.size(fmt), swept.get(inp.clip.id), push_of(inp.clip))
                if meta["clips"][inp.clip.id]["fingerprint"] != want:
                    return False
        return True

    def tracks_done(self, n: int, plan: ReelPlan) -> bool:
        """tracks.json exists and every file it names is a readable track file; an empty map is only right
        when the stage recorded that tracking was skipped (no vision extra)."""
        p = self.tracks_path(n)
        if not p.is_file():
            return False
        rels = read_json(p)
        if not rels:
            s = read_status(self.project.root, "track", n)
            return s is not None and s.status == "skipped"
        if set(rels) != {c.id for c in plan.clips}:
            return False
        for rel in rels.values():
            f = self.project.root / rel
            if not _nonempty(f):
                return False
            TrackFile.model_validate(read_json(f))
        return True

    def redo_director(self, n: int, text: str) -> None:
        self.direct([n], text)
        self.craft([n])
        self.checkpoint1([n])

    def pairs(self):
        return scout.ranked(self.ctx, self._scout, load_candidates(self.project)) if self._scout else []

    def stage_colorist_base(self, n: int, feedback: str | None):
        self.step("colorist-base", n, lambda: colorist.run_base(self.ctx, n, self.plan(n), self.pairs(), feedback)
                  and None)

    def stage_stitch_frames(self, n: int, feedback: str | None):
        def go():
            plan = self.plan(n)
            base = colorist.load_grade(self.ctx, n).base
            # recipes may re-time a clip inside its source (a ramp re-solves its out point): stitch what the
            # expanded plan plays as well as what was authored
            wide = {c.id: c for c in self.resolved_plan(n).clips}
            jobs = [StitchJob(source=c.source, in_s=min(c.in_s, wide[c.id].in_s), out_s=max(c.out_s, wide[c.id].out_s),
                              params=StitchParams(color=base[c.id].color)) for c in plan.clips]
            results = self.engines.stitch(self.project, self.cfg, jobs)
            clips = [c.model_copy(update={"stitched": r["key"]}) for c, r in zip(plan.clips, results)]
            self.save_plan(plan.model_copy(update={"clips": clips}))
            return None

        self.step("stitch-frames", n, go)

    def stitched(self, plan: ReelPlan) -> tuple[dict[str, StitchedClip], dict[str, dict]]:
        probe = load_probe(self.project)
        clips, stab = {}, {}
        for c in plan.clips:
            inp = resolve_clip(self.project, c, probe)
            clips[c.id] = StitchedClip(inp.key, inp.fps, inp.f0, inp.f1)
            stab[c.id] = inp.stabilization
        return clips, stab

    def tracks_path(self, n: int) -> Path:
        return reel_dir(self.project, n) / "tracks.json"

    def stage_track(self, n: int, feedback: str | None):
        def go():
            plan = self.resolved_plan(n)  # the ranges the reel plays (recipes may re-time clips)
            out = {}
            for c in plan.clips:
                inp = stitched_input(self.project, c.stitched)
                try:
                    _, path = self.engines.track(self.project, inp, self.cfg, c.in_s, c.out_s)
                except VisionMissing as e:
                    write_json(self.tracks_path(n), {})
                    return f"no tracking ({e}); the Cameraman frames from stitched views only"
                out[c.id] = str(path.relative_to(self.project.root))
            write_json(self.tracks_path(n), out)
            return None

        self.step("track", n, go)

    def load_tracks(self, n: int) -> dict[str, cameraman.ClipTrack]:
        p = self.tracks_path(n)
        rels = read_json(p) if p.is_file() else {}
        return {cid: cameraman.ClipTrack(TrackFile.model_validate(read_json(self.project.root / rel)), rel)
                for cid, rel in rels.items()}

    def measure_headings(self, plan: ReelPlan) -> None:
        """Measure each source's bike forward once (cached); a failure only costs the Cameraman that help."""
        for source in sorted({c.source for c in plan.clips}):
            try:
                h = self.engines.heading(self.project, source)
            except (FFmpegError, OSError, ValueError) as e:
                self.console.say(f"  ! {source}: no bike-forward estimate ({scrub(str(e))[:200]})")
                continue
            if h is not None:
                self.log(heading=source, ok=h.ok, method=h.method)

    def stage_cameraman(self, n: int, feedback: str | None):
        def go():
            plan = self.resolved_plan(n)  # recipe ranges and camera hints (intents, push-ins) included
            self.measure_headings(plan)
            clips, stab = self.stitched(plan)
            camera = cameraman.run_cameraman(self.ctx, n, plan, clips, self.load_tracks(n), stab, self.pairs(),
                                             feedback)
            save_model(camera_path(self.project, n), camera)
            return None

        self.step("cameraman", n, go)

    def stage_reframe(self, n: int, feedback: str | None):
        plan = self.plan(n)
        done = self.step("reframe", n, lambda: self.engines.reframe(self.project, n, self.cfg))
        main = done.get(plan.aspect) if isinstance(done, dict) else None
        if main and all(c.reused for c in main):  # the reel's own format is unchanged: a format was added
            return SAME_EDIT
        return None

    def stage_colorist_look(self, n: int, feedback: str | None):
        def go():
            plan = self.plan(n)
            if self.opts.look:
                chosen = colorist.use_library_look(self.ctx, n, plan, self.opts.look)
            else:
                chosen = colorist.run_looks(self.ctx, n, plan, feedback)[0]
            self.save_plan(self.apply_colorist_assets(
                n, chosen.model_copy(update={"look": plan.look}), chosen.look))
            return None

        self.step("colorist-look", n, go)

    def stage_compose(self, n: int, feedback: str | None):
        try:
            self.step("compose", n, lambda: self.engines.compose(self.project, n, self.cfg, self.opts.captions,
                                                                 feedback is not None) and None)
        except StageFailed as e:
            if not isinstance(e.__cause__, PlanProblem):
                raise
            # the plan can't be composed (reel too short, loudness unreachable, text overflow, ...): back to the
            # Director with the message, like a QA send-back (counted against redo_limit)
            counts = self.state.redos.setdefault(n, {})
            if counts.get("director", 0) >= self.cfg.agents.redo_limit:
                raise StageFailed("compose", n, ComposeError(
                    f"{e.__cause__} (the Director already redid this reel {counts['director']} time(s); edit "
                    f"reels/{n}/plan.json, then `editz run {self.project.name} --from compose`)")) from e.__cause__
            counts["director"] = counts.get("director", 0) + 1
            self.log(compose_sendback=n, redo="director", count=counts["director"])
            self.console.say(f"  ~ compose cannot use reel {n}'s plan; back to the Director "
                             f"({counts['director']}/{self.cfg.agents.redo_limit}): {e.__cause__}")
            return "director", Untrusted(f"Composing the draft failed because of the plan: {scrub(str(e.__cause__))}",
                                         "compose_error")
        return None

    def stage_qa(self, n: int, feedback: str | None):
        result: QAOutput = self.step("qa", n, lambda: qa.run_qa(self.ctx, n, self.resolved_plan(n)))
        if result.passed:
            return None
        counts = self.state.redos.setdefault(n, {})
        majors = [i for i in result.issues if i.severity == "major"]
        for s in REDO_ORDER:
            mine = [i for i in majors if i.stage == s]
            if mine and counts.get(s, 0) < self.cfg.agents.redo_limit:
                counts[s] = counts.get(s, 0) + 1
                text = Untrusted("QA found these problems:\n" + "\n".join(
                    f"- {i.issue}" + (f" (clip {i.clip})" if i.clip else "") +
                    (f" in the {i.aspect} format" if i.aspect else "") +
                    (f" at {i.time_s:g}s" if i.time_s is not None else "") for i in mine), "qa_issues")
                self.log(qa=n, redo=s, count=counts[s])
                self.console.say(f"  ~ QA sends reel {n} back to {s} ({counts[s]}/{self.cfg.agents.redo_limit})")
                return s, text
        self.console.say(f"  ! reel {n}: {len(majors)} QA issue(s) left for checkpoint 2")
        return None

    def render_draft(self, n: int) -> Path:
        plan = self.resolved_plan(n)
        gen, report = load_draft(self.project, n, plan.aspect)
        others = [(fmt, *load_draft(self.project, n, fmt)) for fmt in plan.formats]
        grade = colorist.load_grade(self.ctx, n)
        looks = [{"name": lk.name, "reason": lk.reason,
                  "still": str(self.project.root / lk.still) if lk.still else None} for lk in grade.looks]
        qa_file = qa.qa_path(self.ctx, n)
        issues = json.loads(qa_file.read_text())["issues"] if qa_file.is_file() else []
        return draft_page(self.project.root / "review" / f"reel-{n}.html", self.project.name, n, gen / "draft.mp4",
                          report, looks, grade.chosen, issues,
                          [(fmt, fgen / "draft.mp4", frep) for fmt, fgen, frep in others],
                          asset_summary=asset_checkpoints.assets_summary(self.ctx, [n]),
                          **({"roles": rows} if (rows := dynroles.page_rows(self.ctx, self.roles(), [n])) else {}))

    def stage_checkpoint_2(self, n: int, feedback: str | None):
        while True:
            page = self.guard("checkpoint-2", n, lambda: self.render_draft(n))
            looks = self.guard("checkpoint-2", n, lambda: colorist.load_grade(self.ctx, n)).looks
            if self.opts.auto:
                self.guard_auto_export(n)
            decision = Decision("approve") if self.opts.auto else self.decider.checkpoint2(page, n, looks)
            self.log(checkpoint=2, reel=n, decision=decision.action, text=decision.text, look=decision.look)
            if decision.action == "approve":
                self.step("checkpoint-2", n, lambda: None)
                self.state.redos.pop(n, None)  # the reel is accepted: its send-back budget starts over
                self.revisions.save_redos(self.state.redos)
                self.commit()
                return None
            if decision.action == "quit":
                raise Stopped(f"stopped at checkpoint 2; resume with `editz run {self.project.name}`")
            if decision.action == "reject-asset":
                target = self.guard("checkpoint-2", n, lambda: asset_checkpoints.reject_asset(
                    self.ctx, decision.text, [n]))
                text = f"Owner rejected asset {decision.text}; use the saved fallback."
                if target == "crafter":
                    self.revisions.remember(f"{n}:asset-review", text)
                elif target == "director":
                    self.revisions.remember("director", text, reels=[n])
                else:
                    self.revisions.remember(f"{n}:{target}", text)
                self.commit()
                if target == "crafter":
                    self.craft([n])
                    self.checkpoint1([n])
                    return "reframe", text
                return target, text
            if decision.action == "look":
                name = looks[decision.look].name
                grade = colorist.load_grade(self.ctx, n)
                colorist.save_grade(self.ctx, n, grade.model_copy(update={"chosen": name}))
                self.save_plan(self.apply_colorist_assets(n, self.plan(n), name))
                self.commit()
                jump = self.stage_compose(n, None)  # the look is applied by compose: no re-stitch, no re-reframe
                if jump is not None:
                    return jump
                qa.restamp(self.ctx, n, self.resolved_plan(n))  # the person chose this look: QA's verdict carries over
                continue
            if decision.stage == "director":
                self.revisions.remember("director", decision.text, reels=[n])
            else:
                self.revisions.remember(f"{n}:{decision.stage}", decision.text)
            self.commit()  # the feedback is saved: the answer may be used up now
            return decision.stage, decision.text

    def guard_auto_export(self, n: int) -> None:
        """--auto never exports over a major QA issue against the brief (or the rider rule) that the send-backs
        did not fix (issue #65): the person decides."""
        qa_file = qa.qa_path(self.ctx, n)
        issues = json.loads(qa_file.read_text())["issues"] if qa_file.is_file() else []
        blocking = [i for i in issues if i.get("severity") == "major" and i.get("brief")]
        if not blocking:
            return
        self.log(checkpoint=2, reel=n, decision="blocked", issues=len(blocking))
        listed = "; ".join(f"[{i['stage']}{' ' + i['clip'] if i.get('clip') else ''}] {i['issue']}"
                           for i in blocking[:5])
        raise StageFailed("checkpoint-2", n, QABlocked(
            f"--auto will not export reel {n}: {len(blocking)} major QA issue(s) against the brief remain after "
            f"the send-backs: {scrub(listed)[:1200]}. Review {self.project.root / 'review' / f'reel-{n}.html'}; "
            f"redo a stage with `editz run {self.project.name} --from <stage>` or approve it yourself at the "
            "checkpoint (run without --auto)"))

    def stage_export(self, n: int, feedback: str | None):
        def go():
            result = self.engines.export(self.project, n, self.cfg, self.opts.platforms, self.opts.platform)
            if self.ok("checkpoint-2", n):
                self.record_export_use(n, result)
            for name, item in result["platforms"].items():
                self.console.say(f"    {name}: {Path(result['dir']) / item['file']}")
            return None

        self.step("export", n, go)

    def record_export_use(self, n: int, result: dict) -> None:
        """Count each successfully approved export once, without reviewing its assets."""
        from editz.agents.library_tools import library_for

        try:
            expanded = expand_project(self.project, n, self.cfg, plan=self.plan(n))
            refs = {asset.ref for asset in expanded.assets.values()} | set(expanded.lock.dependencies)
            if not refs:
                return
            fingerprint = result.get("fingerprint")
            if not isinstance(fingerprint, str) or not fingerprint or len(fingerprint) > 100:
                raise EditError("asset usage requires a valid export fingerprint")
            project_id = hashlib.sha256(str(self.project.root.resolve()).encode()).hexdigest()[:16]
            export_id = f"{project_id}:reel-{n}:{fingerprint}"
            library = library_for(self.ctx)
            for ref in sorted(refs):
                library.record_use(ref, export_id, allow_deleted=True,
                                   locked_dependencies=expanded.lock.dependencies)
        except (ValueError, OSError) as exc:
            raise EditError(f"reel {n} export asset usage: {exc}") from exc


def _nonempty(path: Path) -> bool:
    return path.is_file() and path.stat().st_size > 0


def _jsonable(opts) -> dict:
    out = {}
    for k, v in vars(opts).items():
        if hasattr(v, "model_dump"):
            v = v.model_dump()
        elif isinstance(v, list):
            v = [x.label() if hasattr(x, "label") else x for x in v]
        out[k] = v
    return out
