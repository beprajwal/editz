"""Editor/QA: the draft sampled at [agents] qa_fps (lowered to fit [agents.qa] max_images) + the plan and
compose's report -> pass/fail and issues tagged with the stage that should fix them.

compose.json already measures beats, duration caps, music length, caption safe zone, overflow, subject
overlap and contrast; those become automatic issues, so QA can't pass a draft that fails them."""
from pathlib import Path

from editz.agents.binding import Binding, Bound, binder
from editz.agents.context import RunContext
from editz.agents.prompting import image, task, untrusted
from editz.agents.schemas import QAIssue, QAOutput
from editz.agents.stills import sample_video
from editz.compose import load_draft
from editz.edit import ReelPlan
from editz.fsutil import write_json
from editz.reel import reel_dir

HELP = "Submit {passed, issues: [{stage, clip, time_s, issue, severity}], notes}."
MAX_ISSUES = 30  # QAOutput.issues
AGENT_SLOTS = 5  # issue slots always left for the agent: automatic issues are cut (majors kept first) to fit
SUBJECT_OVERLAP = 0.1  # share of a caption box covering a tracked subject that counts as covering it


def static_issues(report: dict) -> list[QAIssue]:
    out = []
    if not report["beats"]["ok"]:
        off = [c for c in report["beats"]["cuts"] if c.get("off_frames") is None or abs(c["off_frames"]) > 1]
        out.append(QAIssue(stage="director", issue=f"cuts off the beat grid: {off}"))
    for name, fits in report.get("fits", {}).items():
        if not fits:
            out.append(QAIssue(stage="director", issue=f"{report['duration_s']}s is over the {name} duration cap"))
    if report["music"].get("short_by_s", 0) > 0:
        out.append(QAIssue(stage="director", issue=f"the track runs out {report['music']['short_by_s']}s early"))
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
    return out


def qa_path(ctx: RunContext, reel: int) -> Path:
    return reel_dir(ctx.project, reel) / "qa.json"


def run_qa(ctx: RunContext, reel: int, plan: ReelPlan) -> QAOutput:
    gen, report = load_draft(ctx.project, reel)
    a = ctx.agent("qa")
    frames = sample_video(gen / "draft.mp4", report["duration_s"], ctx.cfg.agents.qa_fps, ctx.cfg.agents.qa_width,
                          a.max_images, reel_dir(ctx.project, reel) / "qa" / "frames")
    auto_all = static_issues(report)
    auto = sorted(auto_all, key=lambda i: i.severity != "major")[:MAX_ISSUES - AGENT_SLOTS]
    content = [task(f"Check the draft of reel {reel} ({report['duration_s']}s). Frames are labelled with their "
                    "reel time."),
               untrusted("plan", {"clips": report["clips"], "cues": [c.model_dump(mode="json", exclude={"placed"})
                                                                      for c in plan.cues],
                                  "look": plan.look, "music": plan.music.model_dump(mode="json")}),
               untrusted("automatic_checks", {"issues": [i.model_dump(mode="json") for i in auto],
                                              "more_issues_not_shown": len(auto_all) - len(auto),
                                              "captions": [{k: v for k, v in c.items() if k in (
                                                  "role", "text", "start_s", "end_s", "x", "y", "size",
                                                  "inside_safe_zone", "subject_overlap", "contrast_ok")}
                                                  for c in report.get("captions", [])]})]
    content += [image(p, f"t={t:.2f}s") for t, p in frames]
    # the merged list is one QAOutput (at most MAX_ISSUES): the agent gets the rest
    params = {"ids": [c.id for c in plan.clips], "room": MAX_ISSUES - len(auto), "auto": len(auto)}
    req, _ = ctx.bound("qa", "qa", "qa", reel, content, Binding("qa", params), HELP)
    out = ctx.call(req)
    passed = out.passed and not any(i.severity == "major" for i in auto_all)
    merged = QAOutput(passed=passed, issues=[*auto, *out.issues], notes=out.notes)
    write_json(qa_path(ctx, reel), merged.model_dump(mode="json"))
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
