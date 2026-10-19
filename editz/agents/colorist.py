"""Colorist. Pass 1: MediaSDK base params per clip from proxy stills (baked in at stitch time).
Pass 2: three looks on reframed stills, baked into the luts/ library (Plan 2c), one recommended.

grade.json (reels/<n>/grade.json) holds both passes; the chosen look's name goes into plan.json, which is
what compose applies. --look <name> skips pass 2's proposals and uses that library look."""
from pathlib import Path

from editz.agents.binding import Binding, Bound, binder
from editz.agents.context import RunContext
from editz.agents.prompting import feedback_block, image, task, untrusted
from editz.agents.runner import ImageBudget
from editz.agents.schemas import BaseGrade, ColoristBaseOutput, ColoristLookOutput, GradeFile, LookRecord
from editz.agents.scout import hint_for
from editz.agents.stills import proxy_still, reframed_still
from editz.agents.tools import applied_look, grade_preview_tool, look_preview_tool
from editz.config import luts_root
from editz.edit import ReelPlan
from editz.fsutil import write_json
from editz.grade import grade_preview
from editz.library import bake_look, list_entries, load_entry
from editz.looks import LookSource
from editz.reel import reel_dir
from editz.reframe import load_reframed

BASE_HELP = "Submit one base grade per clip: {clips: [{clip, color, reason}], notes}."
LOOK_HELP = "Submit exactly three look options and the index of the recommended one."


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
    while f"{name}-{k}"[:64] in names:
        k += 1
    return f"{name}-{k}"[:64]


def use_library_look(ctx: RunContext, reel: int, plan: ReelPlan, name: str) -> ReelPlan:
    """--look: no proposals; the plan uses the library look as is."""
    load_entry(luts_root(ctx.cfg), name)
    grade = load_grade(ctx, reel)
    save_grade(ctx, reel, grade.model_copy(update={"looks": [LookRecord(name=name, reused=True,
                                                                        reason="chosen with --look")],
                                                   "recommended": name, "chosen": name, "forced": True}))
    return plan.model_copy(update={"look": name})


def run_looks(ctx: RunContext, reel: int, plan: ReelPlan, feedback: str | None = None) -> tuple[ReelPlan, GradeFile]:
    stills = look_stills(ctx, reel, plan)
    root = luts_root(ctx.cfg)
    listing = list_entries(root)
    names = {e.look.name for e in listing.entries}
    tctx = ctx.tools(ImageBudget(0))  # for applied_look() below; the agent's own tools come from the binding
    content = [task(f"Propose three looks for reel {reel}; stills of its reframed clips follow."),
               untrusted("library", [{"name": e.look.name, "tags": e.look.tags, "note": e.look.note}
                                     for e in listing.entries[:40]]),
               untrusted("reel", {"clips": [{"id": c.id, "intent": c.intent} for c in plan.clips],
                                  "music": plan.music.reason, "fonts": plan.fonts.reason if plan.fonts else ""})]
    if feedback:
        content.append(feedback_block(feedback))
    content += [image(p, label) for label, p in stills.items()]
    params = {"stills": {k: str(v) for k, v in stills.items()}, "names": sorted(names)}
    req, _ = ctx.bound("colorist", "colorist_look", "colorist-look", reel, content, Binding("colorist_look", params),
                       LOOK_HELP)
    out = ctx.call(req)
    first = next(iter(stills.values()))
    records = []
    for k, opt in enumerate(out.options):
        if opt.library is not None:
            name, reused, distance = opt.library, True, None
        else:
            look = opt.look.model_copy(update={"name": unique_name(names, opt.look.name),
                                               "source": LookSource(project=ctx.project.name, reel=reel)})
            res = bake_look(root, look, ctx.cfg.looks.dedupe_threshold)
            name, reused, distance = res.entry.look.name, res.reused, res.distance
            names.add(name)
        still = reel_dir(ctx.project, reel) / "looks" / f"{k}-{name}.png"
        still.parent.mkdir(parents=True, exist_ok=True)
        grade_preview(first, still, look=applied_look(tctx, name, None))
        records.append(LookRecord(name=name, reused=reused, distance=distance, reason=opt.reason,
                                  still=ctx.rel(still)))
    chosen = records[out.recommended].name
    grade = load_grade(ctx, reel).model_copy(update={"looks": records, "recommended": chosen, "chosen": chosen,
                                                     "forced": False})
    save_grade(ctx, reel, grade)
    return plan.model_copy(update={"look": chosen}), grade


@binder("colorist_look", "colorist", ColoristLookOutput, ("look_preview",))
def bind_look(ctx: RunContext, tctx, params: dict) -> Bound:
    stills = {k: Path(v) for k, v in params["stills"].items()}
    names = set(params["names"])

    def check(out: ColoristLookOutput) -> list[str]:
        errors = [f"library look {o.library!r} doesn't exist" for o in out.options
                  if o.library is not None and o.library not in names]
        if len({o.name for o in out.options}) < 3:
            errors.append("the three options need three different names")
        return errors

    return Bound(ColoristLookOutput, [look_preview_tool(tctx, stills)], check)
