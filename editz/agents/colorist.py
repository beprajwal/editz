"""Colorist. Pass 1: MediaSDK base params per clip from proxy stills (baked in at stitch time).
Pass 2: three looks on reframed stills, baked into the luts/ library (Plan 2c), one recommended.

grade.json (reels/<n>/grade.json) holds both passes; the chosen look's name goes into plan.json, which is
what compose applies. --look <name> skips pass 2's proposals and uses that library look."""
from pathlib import Path
import hashlib
import json

import numpy as np
from pydantic import Field, model_validator

from editz.agents.binding import Binding, Bound, binder
from editz.agents.context import RunContext
from editz.agents.library_tools import AUTHORING, DISCOVERY, authoring_tools, copy_provenance, session_for
from editz.agents.prompting import feedback_block, image, task, untrusted
from editz.agents.runner import ImageBudget
from editz.agents.schemas import BaseGrade, ColoristBaseOutput, ColoristLookOutput, GradeFile, LookRecord
from editz.agents.scout import hint_for
from editz.agents.stills import proxy_still, reframed_still
from editz.agents.tools import applied_look, grade_preview_tool, look_preview_tool
from editz.assetlib.authoring import DraftId
from editz.assetlib.canonical import canonical_json
from editz.assetlib.models import AssetRef
from editz.assetlib.plan import AssetUse
from editz.assetlib.store import LibraryError
from editz.config import luts_root
from editz.edit import ReelPlan
from editz.fsutil import write_json
from editz.grade import grade_preview
from editz.library import bake_look, cube_path, list_entries, load_entry
from editz.looks import LookSource
from editz.reel import reel_dir
from editz.reframe import load_reframed

BASE_HELP = "Submit one base grade per clip: {clips: [{clip, color, reason}], notes}."
LOOK_HELP = "Submit exactly three look options and the index of the recommended one."


class ColoristAssetOutput(ColoristLookOutput):
    look_draft: DraftId | None = None
    filter_draft: DraftId | None = None
    look_ref: AssetRef | None = None
    filter_ref: AssetRef | None = None
    saved_assets: list[DraftId] = Field(default_factory=list, max_length=6)

    @model_validator(mode="after")
    def selections(self):
        if self.look_draft and self.look_ref or self.filter_draft and self.filter_ref:
            raise ValueError("select a draft or offered ref for each kind, not both")
        return self


def grade_path(ctx: RunContext, reel: int) -> Path:
    return reel_dir(ctx.project, reel) / "grade.json"


def load_grade(ctx: RunContext, reel: int) -> GradeFile:
    p = grade_path(ctx, reel)
    return GradeFile.model_validate_json(p.read_bytes()) if p.is_file() else GradeFile()


def save_grade(ctx: RunContext, reel: int, grade: GradeFile) -> None:
    write_json(grade_path(ctx, reel), grade.model_dump(mode="json"))


PREVIEW_RESERVE = 6  # images of the call's budget kept for grade_preview results


def shown_clips(ctx: RunContext, clips: list) -> list:
    """The clips whose stills the Colorist sees: all of them while they fit max_images (less a reserve for
    previews) at one still each, else an evenly spaced subset that always includes the first and the last."""
    room = max(1, ctx.agent("colorist").max_images - PREVIEW_RESERVE)
    if len(clips) <= room:
        return list(clips)
    if room == 1:
        return [clips[0]]
    picks = sorted({round(i * (len(clips) - 1) / (room - 1)) for i in range(room)})
    return [clips[i] for i in picks]


def stills_per_clip(ctx: RunContext, clips: int) -> int:
    """[agents] stills_per_clip, lowered so every shown clip's stills (plus a reserve for previews) fit max_images."""
    room = max(1, (ctx.agent("colorist").max_images - PREVIEW_RESERVE) // max(1, clips))
    return min(ctx.cfg.agents.stills_per_clip, room)


def base_stills(ctx: RunContext, reel: int, plan: ReelPlan, pairs) -> dict[str, Path]:
    shown = shown_clips(ctx, plan.clips)
    n = stills_per_clip(ctx, len(shown))
    out_dir = reel_dir(ctx.project, reel) / "stills" / "base"
    stills = {}
    for clip in shown:
        yaw, pitch = hint_for(pairs, clip.source, clip.in_s, clip.out_s)
        for i in range(n):
            t = clip.in_s + (clip.out_s - clip.in_s) * (i + 0.5) / n
            stills[f"{clip.id}-{i}"] = proxy_still(ctx.project, clip.source, t, yaw, pitch,
                                                   out_dir / f"{clip.id}-{i}.png")
    return stills


def run_base(ctx: RunContext, reel: int, plan: ReelPlan, pairs, feedback: str | None = None) -> dict[str, BaseGrade]:
    stills = base_stills(ctx, reel, plan, pairs)
    shown = {c.id for c in shown_clips(ctx, plan.clips)}
    subset = ("" if len(shown) == len(plan.clips) else
              f" There are too many clips to show them all: stills are given for {len(shown)} of them, evenly "
              "spaced. Still give every clip an entry; for a clip without stills reuse the correction of the "
              "nearest shown clip from the same source (or 0).")
    content = [task(f"Set the base correction for the {len(plan.clips)} clips of reel {reel}. Stills are labelled "
                    f"'<clip id>-<k>'.{subset}"),
               untrusted("clips", [{"id": c.id, "source": c.source, "in_s": c.in_s, "out_s": c.out_s,
                                    "intent": c.intent} for c in plan.clips])]
    if feedback:
        content.append(feedback_block(feedback))
    content += [image(p, label) for label, p in stills.items()]
    params = {"stills": {k: str(v) for k, v in stills.items()}, "want": [c.id for c in plan.clips]}
    req, _ = ctx.bound("colorist", "colorist_base", "colorist-base", reel, content, Binding("colorist_base", params),
                       BASE_HELP)
    out = ctx.call(req)
    grades = {g.clip: g for g in out.clips}
    grade = load_grade(ctx, reel)
    save_grade(ctx, reel, grade.model_copy(update={"base": grades}))
    return grades


@binder("colorist_base", "colorist", ColoristBaseOutput, ("grade_preview",))
def bind_base(ctx: RunContext, tctx, params: dict) -> Bound:
    stills = {k: Path(v) for k, v in params["stills"].items()}
    want = set(params["want"])

    def check(out: ColoristBaseOutput) -> list[str]:
        got = [g.clip for g in out.clips]
        return [] if sorted(got) == sorted(want) else [f"give exactly one entry per clip {sorted(want)}; got {got}"]

    return Bound(ColoristBaseOutput, [grade_preview_tool(tctx, stills)], check)


def look_stills(ctx: RunContext, reel: int, plan: ReelPlan) -> dict[str, Path]:
    gen, meta = load_reframed(ctx.project, reel)
    n = min(ctx.cfg.agents.look_stills, len(plan.clips))
    picks = sorted({round(i * (len(plan.clips) - 1) / max(1, n - 1)) for i in range(n)})
    out_dir = reel_dir(ctx.project, reel) / "stills" / "look"
    stills = {}
    for i in picks:
        cid = plan.clips[i].id
        m = meta["clips"][cid]
        stills[f"still-{cid}"] = reframed_still(gen / m["file"], m["frames"] / m["fps"] / 2,
                                                out_dir / f"{cid}.png")
    return stills


def unique_name(names: set[str], name: str) -> str:
    if name not in names:
        return name
    k = 2
    while f"{name[:63-len(str(k))]}-{k}" in names:
        k += 1
    return f"{name[:63-len(str(k))]}-{k}"


def use_library_look(ctx: RunContext, reel: int, plan: ReelPlan, name: str) -> ReelPlan:
    """--look: no proposals; the plan uses the library look as is."""
    ref = None
    if "@" in name:
        from editz.assetlib.migrate import resolved_look
        asset = _extra_session(ctx, "colorist-forced").library.get(name, kind="look")
        resolved_look(asset)  # verify that the available asset has a supported frozen LUT
        name, ref = asset.manifest.name, asset.ref
    else:
        load_entry(luts_root(ctx.cfg), name)
    grade = load_grade(ctx, reel)
    save_grade(ctx, reel, grade.model_copy(update={"looks": [LookRecord(name=name, reused=True,
                                                                        reason="chosen with --look")],
                                                   "recommended": name, "chosen": name, "forced": True}))
    write_json(_controller_dir(ctx) / f"reel-{reel}-selected.json",
               {"workflow": "forced", "looks": {name: {"ref": ref, "filters": []}},
                "completed": True, "chosen": ref or name})
    return plan.model_copy(update={"look": ref or name})


def _scope(ctx):
    return ctx.authoring_scope_id


def _extra_session(ctx, call_id, reel=None):
    return session_for(ctx, _scope(ctx), agent="colorist", call_id=call_id,
                       kinds=("look", "filter"), reel=reel)


def _controller_dir(ctx):
    return _extra_session(ctx, "colorist-controller").session_dir / "controller" / "colorist"


def _accepted_path(ctx, call_id):
    return _controller_dir(ctx) / "accepted" / (hashlib.sha256(call_id.encode()).hexdigest() + ".json")


def _baseline_session(ctx, key):
    """Controller-only allowance for the three required legacy proposals."""
    from dataclasses import replace
    cfg = ctx.cfg.model_copy(deep=True)
    cfg.library.invent = cfg.library.invent_max = "normal"
    cfg.library.budget.max_new_assets = cfg.library.budget.max_new_per_kind = 3
    baseline = replace(ctx, cfg=cfg)
    session = session_for(baseline, _scope(ctx) + "/colorist-baseline/" + key,
                          agent="colorist", call_id="baseline:" + key,
                          kinds=("look",), invention="normal")
    copy_provenance(_extra_session(ctx, "colorist:" + key), session)
    return session


def _finish_asset(ctx, session, draft_id, reel):
    from editz.agents.asset_review import review_asset
    from editz.agents.crafter import AuthoringSpend, cached_review
    info = session.draft_info(draft_id)
    if info["status"] in {"pending_qa", "publishing"}:
        # The agent may have supplied its own request_id to asset_save. Reusing
        # the already-reserved slot must not change that immutable association.
        result = {"status": "pending_qa"}
    elif info["status"] == "rejected":
        return {"draft_id": draft_id, "status": "rejected", "ref": None}
    elif info["status"] in {"published", "reused"}:
        for asset in session.library.list(kind=info["manifest"].kind):
            if asset.manifest.content_sha256 == info["manifest"].content_sha256:
                return {"draft_id": draft_id, "status": info["status"], "ref": asset.ref}
        raise LibraryError("previously published draft is no longer offered")
    else:
        result = session.save(draft_id)
    if result["status"] != "pending_qa":
        return result
    info = session.draft_info(draft_id)
    spend = AuthoringSpend(ctx, _scope(ctx))
    key = "asset-review:" + info["manifest"].content_sha256
    cache = ctx.project.root / "authoring" / "qa" / hashlib.sha256(_scope(ctx).encode()).hexdigest()[:32]
    reviewed = spend.run(
        key, .05,
        lambda cap: review_asset(ctx, info["manifest"], info["preview"], info["report"],
                                library=session.library, cache_dir=cache,
                                reel=reel, max_usd=cap),
        recover=lambda: cached_review(cache, info["manifest"].content_sha256))
    verdict = {"passed": reviewed["passed"], "reason": reviewed.get("reason", "")[:2000]}
    token = None
    if reviewed.get("skipped") == "budget":
        if reviewed.get("budget_exhausted") is not True or not spend.budget_exhausted(key):
            raise ValueError("visual review has no verified exhausted global budget")
        verdict.update(status="skipped", skipped="budget")
        token = object()
        session.budget_authorizer = lambda candidate: candidate is token
    else:
        verdict["status"] = "passed" if verdict["passed"] else "failed"
    return session.finalize(draft_id, verdict, budget_token=token)


def selected_assets(ctx, reel, look_name):
    """Checkpoint selection preserves legacy names while resolving shared assets."""
    path = _controller_dir(ctx) / f"reel-{reel}-selected.json"
    if not path.is_file():
        return None, []
    row = json.loads(path.read_text()).get("looks", {}).get(look_name, {})
    library = _extra_session(ctx, "colorist-selection").library
    ref, filters = row.get("ref"), []
    if ref:
        try:
            if library.get(ref).manifest.kind != "look":
                ref = None
        except (ValueError, OSError):
            ref = None
    for value in row.get("filters", []):
        use = AssetUse.model_validate(value)
        try:
            if library.get(use.ref).manifest.kind == "filter":
                filters.append(use)
        except (ValueError, OSError):
            pass
    return ref, filters


def selection_complete(ctx, reel, look_name):
    """An explicit completed neutral selection is a valid resume state."""
    path = _controller_dir(ctx) / f"reel-{reel}-selected.json"
    if not path.is_file():
        return False
    state = json.loads(path.read_text())
    return state.get("completed") is True and state.get("chosen") == look_name


def invalidate_colorist_asset(ctx, reel, fullref):
    """Remove only owner-rejected selections; keep accepted proposals and paid QA."""
    folder = _controller_dir(ctx)
    if not folder.exists():
        return
    for path in folder.glob("*.json"):
        state = json.loads(path.read_text())
        if state.get("identity", {}).get("reel") != reel:
            continue
        for row in state.get("records", []):
            if row.get("asset_ref") == fullref:
                row.pop("asset_ref")
                row["rejected_ref"] = fullref
                row["publication"]["selection_note"] = "Owner rejected this look; its identical legacy option is excluded."
        for draft_id, result in state.get("extras", {}).items():
            if result.get("ref") == fullref:
                state["extras"][draft_id] = {"status": "rejected", "ref": None, "rejected_ref": fullref}
        write_json(path, state)
    selection = folder / f"reel-{reel}-selected.json"
    if selection.is_file():
        state = json.loads(selection.read_text())
        state["completed"] = False
        for row in state.get("looks", {}).values():
            if row.get("ref") == fullref:
                row["ref"] = None
            row["filters"] = [value for value in row.get("filters", []) if value.get("ref") != fullref]
        write_json(selection, state)


def _same_legacy_cube(ctx, name, asset):
    from editz.lut import parse_cube
    original = parse_cube(cube_path(luts_root(ctx.cfg), name).read_text())
    current = parse_cube(asset.payload()["look.cube"].decode())
    return original.shape == current.shape and np.allclose(original, current, atol=.000002, rtol=0)


def run_looks(ctx: RunContext, reel: int, plan: ReelPlan, feedback: str | None = None) -> tuple[ReelPlan, GradeFile]:
    from editz.agents.crafter import _lock
    with _lock(_controller_dir(ctx), ".lock"):
        return _run_looks(ctx, reel, plan, feedback)


def _run_looks(ctx, reel, plan, feedback):
    from editz.agents.crafter import AuthoringInterrupted, AuthoringShareExceeded, AuthoringSpend
    from editz.agents.runner import AgentFailed
    from editz.library import LibraryError as LegacyLibraryError
    from editz.lut import CubeError

    # Applying this stage's result must not become a new proposal request.
    proposal_plan = plan.model_dump(mode="json", exclude={"look", "filters"})
    identity = {"plan": proposal_plan, "feedback": feedback, "brief": ctx.opts.brief, "reel": reel}
    key = hashlib.sha256(canonical_json(identity)).hexdigest()[:32]
    folder = _controller_dir(ctx)
    snapshot = folder / f"{key}.json"
    extra = _extra_session(ctx, "colorist:" + key, reel)
    if snapshot.is_file():
        state = json.loads(snapshot.read_text())
        if state.get("identity") != identity:
            raise LibraryError("Colorist workflow snapshot identity mismatch")
    else:
        listing = list_entries(luts_root(ctx.cfg))
        stills = look_stills(ctx, reel, plan)
        state = {"identity": identity, "stills": {k: str(v) for k, v in stills.items()},
                 "names": sorted(e.look.name for e in listing.entries),
                 "legacy": [{"name": e.look.name, "tags": e.look.tags, "note": e.look.note}
                            for e in listing.entries[:40]],
                 "digest": extra.snapshot_digest("colorist:" + key, kinds=("look", "filter"), text=ctx.opts.brief),
                 "output": None, "records": [], "extras": {}}
        write_json(snapshot, state)
    stills = {k: Path(v) for k, v in state["stills"].items()}
    if state["output"] is None:
        spend = AuthoringSpend(ctx, _scope(ctx))
        if "authoring" not in state:
            state["authoring"] = ctx.authoring_invention != "off" and spend.remaining() >= .0001
            write_json(snapshot, state)
        content = [task(f"Propose three looks for reel {reel}; stills of its reframed clips follow."),
                   untrusted("library", state["legacy"]), untrusted("library_digest", state["digest"]),
                   untrusted("reel", {"clips": [{"id": c.id, "intent": c.intent} for c in plan.clips],
                                      "music": plan.music.reason, "fonts": plan.fonts.reason if plan.fonts else ""})]
        if feedback:
            content.append(feedback_block(feedback))
        content += [image(p, label) for label, p in stills.items()]
        params = {"stills": state["stills"], "names": state["names"], "call_id": "colorist:" + key, "reel": reel}
        accepted = _accepted_path(ctx, params["call_id"])
        def recover():
            return ColoristAssetOutput.model_validate_json(accepted.read_bytes()).model_dump(mode="json") \
                if accepted.is_file() else None
        while True:
            kind = "colorist_look" if state["authoring"] else "colorist_look_baseline"
            blocks = content if state["authoring"] else [*content, task(
                "Optional asset authoring is unavailable for this call. Propose the three normal looks "
                "and optionally reuse offered refs; do not submit draft IDs.")]
            req, _ = ctx.bound("colorist", "colorist_look", "colorist-look", reel, blocks,
                               Binding(kind, params), LOOK_HELP)
            def author(cap=None):
                if cap is not None:
                    req.max_usd = min(req.max_usd, cap)
                if accepted.is_file() and getattr(ctx.runner, "name", None) != "interactive":
                    return recover()
                return ctx.call(req).model_dump(mode="json")
            if state["authoring"]:
                req.max_sessions = 1
                try:
                    state["output"] = spend.run("colorist:" + key, req.max_usd, author, recover=recover)
                except AuthoringShareExceeded:
                    # Another role can consume the last allowance before this
                    # reservation. The baseline workflow still has its own call.
                    state["authoring"] = False
                    write_json(snapshot, state)
                    continue
            else:
                state["output"] = author()
            break
        write_json(snapshot, state)
    out = ColoristAssetOutput.model_validate(state["output"])
    names = set(state["names"]) | {row["record"]["name"] for row in state["records"]}
    tctx = ctx.tools(ImageBudget(0))
    first = next(iter(stills.values()))
    for k, opt in enumerate(out.options):
        if k < len(state["records"]):
            continue
        if opt.library is not None:
            entry = load_entry(luts_root(ctx.cfg), opt.library)
            name, reused, distance = opt.library, True, None
        else:
            look = opt.look.model_copy(update={"name": unique_name(names, opt.look.name),
                                               "source": LookSource(project=ctx.project.name, reel=reel)})
            result = bake_look(luts_root(ctx.cfg), look, ctx.cfg.looks.dedupe_threshold)
            entry = result.entry
            name, reused, distance = entry.look.name, result.reused, result.distance
            names.add(name)
        still = reel_dir(ctx.project, reel) / "looks" / f"{k}-{name}.png"
        still.parent.mkdir(parents=True, exist_ok=True)
        grade_preview(first, still, look=applied_look(tctx, name, None))
        record = LookRecord(name=name, reused=reused, distance=distance, reason=opt.reason, still=ctx.rel(still))
        state["records"].append({"record": record.model_dump(mode="json"), "look": entry.look.model_dump(mode="json")})
        write_json(snapshot, state)
    records = [LookRecord.model_validate(row["record"]) for row in state["records"] if not row.get("rejected_ref")]
    wanted = state["records"][out.recommended]["record"]["name"]
    chosen = wanted if any(record.name == wanted for record in records) else records[0].name if records else None
    grade = load_grade(ctx, reel).model_copy(update={"looks": records, "recommended": chosen, "chosen": chosen,
                                                     "forced": False})
    save_grade(ctx, reel, grade)
    baseline = _baseline_session(ctx, key)
    failures = (LibraryError, LegacyLibraryError, CubeError, ValueError, OSError,
                AuthoringInterrupted, AuthoringShareExceeded, AgentFailed)
    for row in state["records"]:
        if "publication" in row:
            continue
        try:
            name = row["record"]["name"]
            draft = baseline.draft(kind="look", engine="look", name=name[:48].rstrip("-"),
                                   payload=row["look"], tags=row["look"]["tags"],
                                   description=row["look"].get("note") or f"Colorist proposal {name}")
            row["draft_id"] = draft["draft_id"]
            write_json(snapshot, state)
            row["publication"] = _finish_asset(ctx, baseline, draft["draft_id"], reel)
            ref = row["publication"].get("ref")
            if ref:
                if _same_legacy_cube(ctx, name, baseline.library.get(ref)):
                    row["asset_ref"] = ref
                else:
                    row["publication"]["selection_note"] = "Original legacy cube retained; derived cube differs."
        except failures as exc:
            row["publication"] = {"status": "failed", "ref": None, "reason": str(exc)[:2000]}
        write_json(snapshot, state)
    draft_ids = dict.fromkeys([out.look_draft, out.filter_draft, *out.saved_assets])
    for draft_id in draft_ids:
        if draft_id is None or draft_id in state["extras"]:
            continue
        try:
            state["extras"][draft_id] = _finish_asset(ctx, extra, draft_id, reel)
        except failures as exc:
            state["extras"][draft_id] = {"status": "failed", "ref": None, "reason": str(exc)[:2000]}
        write_json(snapshot, state)
    selections = {row["record"]["name"]: {"ref": row.get("asset_ref"), "filters": []}
                  for row in state["records"] if not row.get("rejected_ref")}
    for kind in ("look", "filter"):
        draft_id = getattr(out, kind + "_draft")
        ref = getattr(out, kind + "_ref") or state["extras"].get(draft_id, {}).get("ref")
        if ref and chosen is not None:
            try:
                asset = extra.library.get(ref)
                if asset.manifest.kind != kind:
                    raise LibraryError(f"selected {kind} asset has the wrong kind")
                if kind == "look":
                    selections[chosen]["ref"] = asset.ref
                else:
                    selections[chosen]["filters"] = [AssetUse(ref=asset.ref).model_dump(mode="json")]
            except failures as exc:
                state["extras"][kind + "-selection"] = {"status": "failed", "reason": str(exc)[:2000]}
                write_json(snapshot, state)
    write_json(folder / f"reel-{reel}-selected.json",
               {"workflow": key, "looks": selections, "completed": True, "chosen": chosen})
    return plan.model_copy(update={"look": chosen}), grade


@binder("colorist_look", "colorist", ColoristAssetOutput, ("look_preview", *AUTHORING))
def bind_look(ctx: RunContext, tctx, params: dict) -> Bound:
    return _bind_look(ctx, tctx, params, allow_authoring=True)


@binder("colorist_look_baseline", "colorist", ColoristAssetOutput, ("look_preview", *DISCOVERY))
def bind_look_baseline(ctx: RunContext, tctx, params: dict) -> Bound:
    return _bind_look(ctx, tctx, params, allow_authoring=False)


def _bind_look(ctx, tctx, params, *, allow_authoring):
    stills = {k: Path(v) for k, v in params["stills"].items()}
    names = set(params["names"])
    session = _extra_session(ctx, params.get("call_id", "colorist-legacy"), params.get("reel"))

    def check(out: ColoristAssetOutput) -> list[str]:
        errors = [f"library look {o.library!r} doesn't exist" for o in out.options
                  if o.library is not None and o.library not in names]
        if len({o.name for o in out.options}) < 3:
            errors.append("the three options need three different names")
        if not allow_authoring and (out.look_draft or out.filter_draft or out.saved_assets):
            errors.append("optional authoring is unavailable; select offered refs or the three normal looks")
        for kind in ("look", "filter"):
            try:
                draft = getattr(out, kind + "_draft")
                ref = getattr(out, kind + "_ref")
                manifest = session.draft_info(draft)["manifest"] if draft else session.library.get(ref).manifest if ref else None
                if manifest is not None and manifest.kind != kind:
                    errors.append(f"selected {kind} has the wrong asset kind")
            except (ValueError, OSError) as exc:
                errors.append(str(exc)[:500])
        for draft in out.saved_assets:
            try:
                session.draft_info(draft)
            except (ValueError, OSError) as exc:
                errors.append(str(exc)[:500])
        if not errors and params.get("call_id"):
            accepted = _accepted_path(ctx, params["call_id"])
            value = out.model_dump(mode="json")
            if accepted.is_file() and json.loads(accepted.read_text()) != value:
                return ["a different result already completed this Colorist call"]
            write_json(accepted, value)
        return errors

    tools = AUTHORING if allow_authoring else DISCOVERY
    return Bound(ColoristAssetOutput, [look_preview_tool(tctx, stills), *authoring_tools(session, tctx, tools)], check, session)
