"""Cameraman: stitched-space tracks + the Director's intent -> camera.json (Plan 2d's CameraFile).

Coordinate contract (Plan 2b/2d): the agent only ever sees stitched space: an equirect overview of each
clip's stitched frames, stitched_view renders and the track measured with `editz track --stitched`. The
Scout hint is shown labelled as proxy space. editz, not the agent, fills each path's space, source,
measured_on, stabilization and track fields from the stitched entry and its track file.

Output formats (Plan 5): one path frames every format of the reel (editz.camera.lens adapts it). The binder's
check refuses a path that loses a tracked subject in another format for more than framing.LOST_LIMIT of a clip
(editz.framing) until the clip gives that format `overrides` keyframes. The reel's own format and its other
formats travel in the binding params, so `editz mcp-serve` rebuilds the same tools and checks.

Bike forward and the rider (issue #65): for a source with a measured heading (editz.heading: pre-stitched,
vehicle-mounted footage), each clip's task data has its bike forward over time, the agent may give yaws relative to
it (`yaw_ref: "bike"`, baked into stitched keyframes by editz.rider) and shot variety is judged against it. With
[camera] rider avoiding the rider (the default for such footage), the check refuses a path whose frames show the
rider (editz.rider.rider_problems) in any format."""
from dataclasses import dataclass

from pydantic import ValidationError

from editz.agents.binding import Binding, Bound, binder
from editz.agents.context import RunContext
from editz.agents.prompting import feedback_block, image, task, untrusted
from editz.agents.runner import errors_of, scrub
from editz.agents.schemas import CameramanOutput
from editz.agents.scout import hint_for
from editz.agents.stills import StitchedClip, stitched_overview
from editz.agents.tools import DOCS, check_tool, stitched_view_tool, summarise_track, track_query_tool
from editz.agents.variety import VARIETY_MIN_CLIPS, min_classes, variety_problems
from editz.captions import is_ego
from editz.edit import CameraFile, CameraPath, ReelPlan
from editz.framing import LOST_LIMIT, lost_subjects
from editz.fsutil import read_json
from editz.heading import Heading, load_heading
from editz.reel import reel_dir
from editz.rider import bake_keyframes, fit_formats, rider_mode, rider_problems
from editz.track import TrackFile

HELP = ("Submit one camera path per clip: {clips: [{clip, keyframes, smoothing_s, subjects, overrides, reason}], "
        "notes}.")
SCALARS = (str, bool, int, float, type(None))


@dataclass(frozen=True)
class ClipTrack:
    file: TrackFile
    rel: str  # tracks/<source>/stitched-....json


def run_cameraman(ctx: RunContext, reel: int, plan: ReelPlan, stitched: dict[str, StitchedClip],
                  tracks: dict[str, ClipTrack], stabilization: dict[str, dict], pairs,
                  feedback: str | None = None) -> CameraFile:

    out_dir = reel_dir(ctx.project, reel) / "stills" / "camera"
    clips_data, images = [], []
    headings = {s: load_heading(ctx.project, s) for s in {c.source for c in plan.clips}}
    headings = {s: h for s, h in headings.items() if h is not None and h.ok}
    avoid = rider_mode(ctx.cfg, headings)
    for c in plan.clips:
        yaw, pitch = hint_for(pairs, c.source, c.in_s, c.out_s)
        tr = tracks.get(c.id)
        h = headings.get(c.source)
        clips_data.append({"id": c.id, "source": c.source, "in_s": round(c.in_s, 4), "out_s": round(c.out_s, 4),
                           "intent": c.intent, "scout_hint_PROXY_space": {"yaw": yaw, "pitch": pitch},
                           "bike_forward_stitched": h.summary(c.in_s, c.out_s) if h else None,
                           "stitched_track": summarise_track(tr.file, c.in_s, c.out_s, per_track=12) if tr else None})
        mid = (c.in_s + c.out_s) / 2
        images.append(image(stitched_overview(ctx.project, stitched[c.id], mid, out_dir / f"{c.id}-overview.png"),
                            f"{c.id} stitched overview at {mid:.2f}s"))
    formats = plan.outputs()
    others = (f" The reel is made in {plan.aspect} (frame for it) and also in {', '.join(formats[1:])}: editz adapts "
              "your path to them; check them with stitched_view and give `overrides` only for a format that "
              "loses the subject.") if len(formats) > 1 else ""
    n = len(plan.clips)
    variety = (f" Shot variety is checked (relative to each clip's forward_yaw): at least {min_classes(n)} kinds of "
               f"angle, no more than {'70%' if avoid else 'half'} static forward views, at least one moving reveal, "
               "no two consecutive "
               f"near-identical views; the hook clip {plan.clips[0].id} must move in its first second."
               if n >= VARIETY_MIN_CLIPS else "")
    bike = (" Clips with `bike_forward_stitched` have a measured direction of travel (it drifts within the clip): "
            "give them `yaw_ref: \"bike\"` and yaws relative to it (0 = straight down the road), and editz keeps the "
            "view on the road as the picture drifts." if headings else "")
    rider = (" The camera sits on the bike, centimetres from the rider: submit_result refuses any clip whose frames "
             "show the rider (arms, legs, torso) in any format. Stay within about 15 degrees of bike forward, look "
             "up or down rather than to the side; a wider format that alone shows the rider is narrowed by editz."
             if avoid else "")
    content = [task(f"Frame the {n} clips of reel {reel} (in reel order). Each clip has an equirect overview of its "
                    "stitched frames at mid-clip." + others + variety + bike + rider + " Run check_camera on the "
                    "whole result and fix what it lists before you call submit_result."),
               untrusted("clips", clips_data)]
    if feedback:
        content.append(feedback_block(feedback))
    content += images
    params = {"reel": reel,
              "clips": [{"id": c.id, "source": c.source, "in_s": c.in_s, "out_s": c.out_s} for c in plan.clips],
              "stitched": {k: {"key": v.key, "fps": v.fps, "f0": v.f0, "f1": v.f1} for k, v in stitched.items()},
              "tracks": {k: v.rel for k, v in tracks.items()},
              "stabilization": {k: {a: b for a, b in v.items() if isinstance(b, SCALARS)}
                                for k, v in stabilization.items()},
              "formats": formats,  # Plan 5: the reel's own format first
              "headings": sorted(headings), "rider_avoid": avoid}
    req, bound = ctx.bound("cameraman", "cameraman", "cameraman", reel, content, Binding("cameraman", params), HELP)
    out = ctx.call(req)
    make_path = bound.state
    camera = CameraFile(version=1, reel=reel, clips={x.clip: make_path(x) for x in out.clips})
    return CameraFile.model_validate_json(camera.model_dump_json())


@binder("cameraman", "cameraman", CameramanOutput, ("stitched_view", "track_query", "check_camera"))
def bind_cameraman(ctx: RunContext, tctx, params: dict) -> Bound:
    reel = params["reel"]
    by_id = {c["id"]: c for c in params["clips"]}
    stitched = {k: StitchedClip(**v) for k, v in params["stitched"].items()}
    tracks = {k: ClipTrack(TrackFile.model_validate(read_json(ctx.project.root / rel)), rel)
              for k, rel in params["tracks"].items()}
    stabilization = params["stabilization"]
    formats = params.get("formats") or [ctx.cfg.output.default_aspect]
    tctx.aspect = formats[0]  # stitched_view's default format: the one this reel is composed for
    headings: dict[str, Heading] = {s: h for s in params.get("headings", [])
                                    if (h := load_heading(ctx.project, s)) is not None}
    avoid = bool(params.get("rider_avoid"))

    def stitched_keys(x, kfs):
        c = by_id[x.clip]
        if x.yaw_ref != "bike":
            return kfs
        return bake_keyframes(kfs, headings[c["source"]], c["in_s"], c["out_s"], c["source"])

    def make_path(x) -> CameraPath:
        c, tr = by_id[x.clip], tracks.get(x.clip)
        stab = {k: v for k, v in (tr.file.stabilization if tr else stabilization.get(x.clip, {})).items()
                if isinstance(v, SCALARS)}
        path = CameraPath(space="stitched", source=c["source"], measured_on=stitched[x.clip].key,
                          stabilization=stab or None, keyframes=stitched_keys(x, x.keyframes),
                          smoothing_s=x.smoothing_s, track=tr.rel if tr else None,
                          subjects=x.subjects if tr else None,
                          overrides={a: stitched_keys(x, k) for a, k in x.overrides.items()})
        if avoid and c["source"] in headings and len(formats) > 1:  # wide formats: editz narrows them itself
            path = fit_formats(x.clip, path, c["in_s"], c["out_s"], headings[c["source"]], formats, ctx.cfg)
        return path

    def forward_of(x):
        h = headings.get(by_id[x.clip]["source"])
        return h.forward_at if h is not None else x.forward_yaw

    def check(out: CameramanOutput) -> list[str]:
        errors = []
        got = [x.clip for x in out.clips]
        if sorted(got) != sorted(by_id):
            return [f"give exactly one path per clip {sorted(by_id)}; got {got}"]
        for x in out.clips:
            c = by_id[x.clip]
            slack = 1 / stitched[x.clip].fps
            ts = [k.t for k in x.keyframes]
            if ts[0] > c["in_s"] + 0.5:
                errors.append(f"clip {x.clip}: the first keyframe ({ts[0]:g}s) must be at the clip start "
                              f"({c['in_s']:g}s)")
            bad = [t for t in ts if not c["in_s"] - slack <= t <= c["out_s"] + slack]
            if bad:
                errors.append(f"clip {x.clip}: keyframe times {bad} are outside {c['in_s']:g}-{c['out_s']:g}s "
                              "(source seconds)")
            if x.subjects and x.clip in tracks:
                known = {t.id for t in tracks[x.clip].file.tracks}
                if unknown := sorted(set(x.subjects) - known):
                    errors.append(f"clip {x.clip}: subjects {unknown} are not track ids ({sorted(known)})")
            if extra := sorted(set(x.overrides) - set(formats[1:])):
                errors.append(f"clip {x.clip}: overrides {extra} are not other formats of this reel ({formats[1:]})")
            if x.yaw_ref == "bike" and c["source"] not in headings:
                errors.append(f"clip {x.clip}: yaw_ref \"bike\" needs a measured bike forward, which source "
                              f"{c['source']} has not; give stitched yaws")
                continue
            try:  # the exact model that gets saved: its own rules (increasing t, ...) are the agent's to fix
                path = make_path(x)
            except ValidationError as e:
                errors += [f"clip {x.clip}: {m}" for m in errors_of(e)]
                continue
            if x.clip in tracks and len(formats) > 1:
                sc, tr = stitched[x.clip], tracks[x.clip].file
                # the subjects captions keep clear of: named ones, else every track but the camera's own rider and
                # vehicle (#58; on a vehicle mount also its bars and tank, #65)
                vehicle = c["source"] in headings
                chosen = [t for t in tr.tracks
                          if (t.id in path.subjects if path.subjects is not None else not is_ego(t, vehicle))]
                times = [(sc.f0 + k) / sc.fps for k in range(sc.f1 - sc.f0)]
                for fmt in formats[1:]:
                    errors += [lost.message() for lost in lost_subjects(
                        x.clip, path, chosen, tr.fps, times, sc.fps, formats[0], ctx.cfg.output.size(formats[0]), fmt,
                        ctx.cfg.output.size(fmt), ctx.cfg.reframe.angle_step) if lost.share > LOST_LIMIT]
            if avoid and c["source"] in headings:  # issue #65: the camera's own rider stays out of every format
                errors += [p.message() for p in rider_problems(x.clip, path, c["in_s"], c["out_s"],
                                                               headings[c["source"]], formats, ctx.cfg)]
        if not errors:
            try:
                CameraFile(version=1, reel=reel, clips={x.clip: make_path(x) for x in out.clips})
            except ValidationError as e:
                errors += errors_of(e)
        if not errors:  # issues #54/#57: shot variety across the reel and a moving hook, in the reel's order
            by_clip = {x.clip: x for x in out.clips}
            order = [c["id"] for c in params["clips"]]
            errors += variety_problems([(cid, make_path(by_clip[cid]), by_id[cid]["in_s"], by_id[cid]["out_s"],
                                         forward_of(by_clip[cid])) for cid in order], formats[0], not avoid)[0]
        return errors

    def dry_run(out: CameramanOutput) -> dict:
        problems = check(out)
        return {"ok": not problems, "problems": [scrub(p) for p in problems]}

    tools = [stitched_view_tool(tctx, stitched, formats),
             track_query_tool(tctx, {k: v.file for k, v in tracks.items()}),
             check_tool("check_camera", DOCS["check_camera"], CameramanOutput, dry_run, tctx)]
    # on a vehicle mount the rider rule comes on top of the variety and format checks: room for a few more tries
    return Bound(CameramanOutput, tools, check, make_path, submissions=4 if avoid else 2)
