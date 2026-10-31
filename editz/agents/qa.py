"""Editor/QA: the draft sampled at [agents] qa_fps (lowered to fit [agents.qa] max_images) + the plan and
compose's report -> pass/fail and issues tagged with the stage that should fix them.

compose.json already measures beats, duration caps, music length, caption safe zone, overflow, subject
overlap and contrast; those become automatic issues, so QA can't pass a draft that fails them.

Output formats (Plan 5): QA sees every format's draft (the image budget split between them, frames labelled
with the format) and every format's automatic checks; a format's caption and framing problems name it
(QAIssue.aspect), and a subject a format loses (compose.json `framing`) goes back to the Cameraman."""
import json
from pathlib import Path

from editz.agents.binding import Binding, Bound, binder
from editz.agents.context import RunContext
from editz.agents.prompting import image, task, untrusted
from editz.agents.runner import AgentFailed
from editz.agents.schemas import QAIssue, QAOutput
from editz.agents.stills import sample_video
from editz.aspects import slug
from editz.compose import load_draft
from editz.edit import ReelPlan
from editz.edit import load_camera
from editz.fsutil import read_json, write_json
from editz.heading import load_heading
from editz.reel import camera_path, reel_dir
from editz.rider import rider_mode, rider_problems

HELP = "Submit {passed, issues: [{stage, clip, time_s, issue, severity}], notes}."
MAX_ISSUES = 30  # QAOutput.issues
AGENT_SLOTS = 5  # issue slots always left for the agent: automatic issues are cut (majors kept first) to fit
SUBJECT_OVERLAP = 0.1  # share of a caption box covering a tracked subject that counts as covering it


def static_issues(report: dict, aspect: str | None = None) -> list[QAIssue]:
    """Issues compose already measured. `aspect`: another format's draft (its captions and framing only: the cuts
    and music are the same in every format)."""
    if aspect is not None:  # each format's own platforms have their own duration caps (feed: 140 s)
        out = [i.model_copy(update={"aspect": aspect}) for i in _cap_issues(report) + _caption_issues(report)]
        for lost in report.get("framing", []):
            out.append(QAIssue(stage="cameraman", clip=lost["clip"], aspect=aspect,
                               severity="major" if lost["major"] else "minor",
                               issue=f"subject #{lost['track']} ({lost['label']}) leaves the {aspect} frame in "
                                     f"{lost['frames']} of {lost['shown']} frames from {lost['first_t']}s (source); "
                                     f"give the clip overrides[\"{aspect}\"] keyframes"))
        return out
    out = []
    if not report["beats"]["ok"]:
        off = [c for c in report["beats"]["cuts"] if c.get("off_frames") is None or abs(c["off_frames"]) > 1]
        out.append(QAIssue(stage="director", issue=f"cuts off the beat grid: {off}"))
    out += _cap_issues(report)
    if report["music"].get("short_by_s", 0) > 0:
        out.append(QAIssue(stage="director", issue=f"the track runs out {report['music']['short_by_s']}s early"))
    for item in ((report.get("sfx") or {}).get("qa") or {}).get("issues", []):  # v0.9 #95: loud or muddy sfx
        out.append(QAIssue(stage="director", severity="minor", time_s=item["time_s"], issue=item["issue"][:300]))
    return out + _caption_issues(report)


def _cap_issues(report: dict) -> list[QAIssue]:
    return [QAIssue(stage="director", issue=f"{report['duration_s']}s is over the {name} duration cap")
            for name, fits in report.get("fits", {}).items() if not fits]


def _caption_issues(report: dict) -> list[QAIssue]:
    out = []
    for item in report.get("captions", []):
        t, text = item["start_s"], item["text"]
        if not item.get("inside_safe_zone", True):
            out.append(QAIssue(stage="compose", time_s=t, issue=f"{text!r} is outside the safe zone"))
        if item.get("overflow"):
            out.append(QAIssue(stage="director", time_s=t, issue=f"{text!r} is too long for one line width"))
        if item.get("subject_overlap", 0) > SUBJECT_OVERLAP:
            out.append(QAIssue(stage="compose", time_s=t, issue=f"{text!r} covers the subject"))
        if item.get("missing_glyphs"):
            out.append(QAIssue(stage="director", time_s=t, issue=f"{text!r} has characters the font lacks"))
        if not item.get("contrast_ok", True):
            out.append(QAIssue(stage="compose", time_s=t, severity="minor", issue=f"{text!r} has low contrast"))
    black = report.get("black")
    if black and not black.get("ok", True):
        if black.get("edge_hits") and not black.get("black"):
            # every source is a whole 360 picture, so a view can't run off it: a dark band is something in front of
            # the lens (the rider's hand on the ride reel, #65), and only another moment fixes it
            out.append(QAIssue(stage="director", issue=f"black edges: {black.get('summary')}; something dark covers "
                                                       "the lens there (a hand?): replace that moment"))
        else:
            out.append(QAIssue(stage="compose", issue=f"black frames: {black.get('summary')}"))
    for item in report.get("graphics", []):  # #36: graphics sit inside the safe zone and clear of the text
        t, name = item["start_s"], item["template"]
        if not item.get("inside_safe_zone", True):
            out.append(QAIssue(stage="director", time_s=t, issue=f"the {name} graphic is outside the safe zone "
                                                                  f"(box {item['box']}); move or shrink it"))
        if item.get("text_overlap", 0) > SUBJECT_OVERLAP:
            out.append(QAIssue(stage="director", time_s=t, severity="minor",
                               issue=f"the {name} graphic overlaps text on screen at the same time"))
    return out


def rider_issues(ctx: RunContext, reel: int, plan: ReelPlan) -> list[QAIssue]:
    """The camera's own rider in frame (issue #65): the Cameraman's check, re-run on the saved camera.json (a path
    edited by hand, or saved before the rule existed, gets caught here)."""
    path = camera_path(ctx.project, reel)
    if not path.is_file():
        return []
    camera = load_camera(path)
    headings = {s: h for s in {c.source for c in plan.clips} if (h := load_heading(ctx.project, s)) and h.ok}
    if not rider_mode(ctx.cfg, headings):
        return []
    out = []
    for c in plan.clips:
        cam = camera.clips.get(c.id)
        if cam is None or c.source not in headings:
            continue
        for p in rider_problems(c.id, cam, c.in_s, c.out_s, headings[c.source], plan.outputs(), ctx.cfg):
            out.append(QAIssue(stage="cameraman", clip=c.id, aspect=p.aspect, brief=True,
                               issue=p.message()[len(f"clip {c.id}: "):][:300]))
    return out


class QABudget(AgentFailed):
    """The image budget can't show QA every format: fail before the call (never a text-only pass)."""


def frame_quotas(formats: list[str], main: str, max_images: int, minimum: int) -> dict[str, int]:
    """Images per format: an equal share, the remainder to the reel's own format; never under `minimum`."""
    share, extra = divmod(max_images, len(formats))
    if share < minimum:
        raise QABudget(f"QA needs at least {minimum} frames per format: {minimum * len(formats)} images for "
                       f"{len(formats)} formats ({', '.join(formats)}), but [agents.qa] max_images is {max_images}; "
                       "raise it or use fewer --aspects")
    return {f: share + (extra if f == main else 0) for f in formats}


def qa_path(ctx: RunContext, reel: int) -> Path:
    return reel_dir(ctx.project, reel) / "qa.json"


def qa_current(ctx: RunContext, reel: int, plan: ReelPlan) -> bool:
    """qa.json is a valid verdict on EVERY current draft: a new format or a changed draft means QA again."""
    data = read_json(qa_path(ctx, reel))
    drafts = data.pop("drafts", None)
    QAOutput.model_validate_json(json.dumps(data))
    want = {fmt: load_draft(ctx.project, reel, fmt)[1]["fingerprint"] for fmt in plan.outputs()}
    return drafts == want


def qa_width(width: int, size: tuple[int, int]) -> int:
    """[agents] qa_width is the short side of a sampled frame: the frame's width for that short side."""
    w, h = size
    return max(2, round(width * w / min(w, h) / 2) * 2)


def restamp(ctx: RunContext, reel: int, plan: ReelPlan) -> None:
    """A look picked at checkpoint 2 re-composes the drafts; the person approved that change, so QA's verdict is
    kept and re-tied to the new drafts (Plan 3's rule: a look change re-runs compose only). Any other change to
    a draft still means QA again."""
    path = qa_path(ctx, reel)
    if path.is_file():
        data = read_json(path)
        data["drafts"] = {fmt: load_draft(ctx.project, reel, fmt)[1]["fingerprint"] for fmt in plan.outputs()}
        write_json(path, data)


def run_qa(ctx: RunContext, reel: int, plan: ReelPlan) -> QAOutput:
    formats = plan.outputs()
    drafts = {fmt: load_draft(ctx.project, reel, fmt) for fmt in formats}
    gen, report = drafts[plan.aspect]
    a = ctx.agent("qa")
    many = len(formats) > 1
    minimum = ctx.cfg.agents.qa_min_frames_per_format
    quotas = frame_quotas(formats, plan.aspect, a.max_images, minimum)
    frames = []
    for fmt, (fgen, frep) in drafts.items():
        folder = "frames" if fmt == plan.aspect else f"frames-{slug(fmt)}"
        width = qa_width(ctx.cfg.agents.qa_width, tuple(frep.get("size") or ctx.cfg.output.size(fmt)))
        # at least the minimum even when qa_fps is low (sample_video caps the rate at quota / duration), but never
        # faster than the draft itself (that would only repeat frames)
        fps = min(max(ctx.cfg.agents.qa_fps, (minimum + 0.5) / max(frep["duration_s"], 1e-3)),
                  float(frep.get("fps") or 240))
        got = sample_video(fgen / "draft.mp4", frep["duration_s"], fps, width, quotas[fmt],
                           reel_dir(ctx.project, reel) / "qa" / folder)
        if len(got) < minimum:  # what was actually decoded, not the allocation: never judge on fewer frames
            raise QABudget(f"only {len(got)} frame(s) could be sampled from the {fmt} draft ({frep['duration_s']}s); "
                           f"QA needs at least {minimum} per format ([agents] qa_min_frames_per_format)")
        frames += [(fmt, t, p) for t, p in got]
    auto_all = static_issues(report) + [i for fmt, (_, frep) in drafts.items() if fmt != plan.aspect
                                        for i in static_issues(frep, fmt)] + rider_issues(ctx, reel, plan)
    auto = sorted(auto_all, key=lambda i: i.severity != "major")[:MAX_ISSUES - AGENT_SLOTS]
    which = f" in {len(formats)} formats ({', '.join(formats)}; frames are labelled with the format too)" if many \
        else ""
    content = [task(f"Check the draft of reel {reel} ({report['duration_s']}s){which}. Frames are labelled with "
                    "their reel time."),
               untrusted("plan", {"clips": report["clips"], "cues": [c.model_dump(mode="json", exclude={
                   "placed", "placements"}) for c in plan.cues], "look": plan.look,
                   "music": plan.music.model_dump(mode="json")}),
               untrusted("automatic_checks", {"issues": [i.model_dump(mode="json", exclude_none=True) for i in auto],
                                              "more_issues_not_shown": len(auto_all) - len(auto),
                                              "captions": [{**({"aspect": fmt} if many else {}),
                                                            **{k: v for k, v in c.items() if k in (
                                                                "role", "text", "start_s", "end_s", "x", "y", "size",
                                                                "inside_safe_zone", "subject_overlap", "contrast_ok")}}
                                                           for fmt, (_, frep) in drafts.items()
                                                           for c in frep.get("captions", [])],
                                              **({"graphics": [{**({"aspect": fmt} if many else {}),
                                                                **{k: v for k, v in g.items() if k in (
                                                                    "template", "start_s", "end_s", "placement",
                                                                    "inside_safe_zone", "text_overlap")}}
                                                               for fmt, (_, frep) in drafts.items()
                                                               for g in frep.get("graphics", [])]}
                                                 if any(frep.get("graphics") for _, frep in drafts.values()) else {})})]
    content += [image(p, f"[{fmt}] t={t:.2f}s" if many else f"t={t:.2f}s") for fmt, t, p in frames]
    # the merged list is one QAOutput (at most MAX_ISSUES): the agent gets the rest
    params = {"ids": [c.id for c in plan.clips], "room": MAX_ISSUES - len(auto), "auto": len(auto)}
    req, _ = ctx.bound("qa", "qa", "qa", reel, content, Binding("qa", params), HELP)
    out = ctx.call(req)
    passed = out.passed and not any(i.severity == "major" for i in auto_all)
    merged = QAOutput(passed=passed, issues=[*auto, *out.issues], notes=out.notes)
    write_json(qa_path(ctx, reel), {**merged.model_dump(mode="json"),
                                    "drafts": {fmt: frep.get("fingerprint") for fmt, (_, frep) in drafts.items()}})
    return merged


@binder("qa", "qa", QAOutput)
def bind_qa(ctx: RunContext, tctx, params: dict) -> Bound:
    """No tools: QA judges the frames it is given."""
    ids, room, auto = set(params["ids"]), params["room"], params["auto"]

    def check(out: QAOutput) -> list[str]:
        errors = [f"issue clip {i.clip!r} is not a clip id of this reel" for i in out.issues
                  if i.clip is not None and i.clip not in ids]
        if len(out.issues) > room:
            errors.append(f"at most {max(room, 0)} issues (the automatic checks already list {auto}); "
                          "keep the most important")
        return errors

    return Bound(QAOutput, [], check)
