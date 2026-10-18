"""Beat-exact cuts. The Director chooses which beat each clip ends on; this module makes it exact.

snap_plan() moves music.start_s onto the nearest downbeat or drop and each clip's out point (whole source
frames) so its cut lands on the nearest beat, the last one preferably on a phrase boundary, never moving
anything further than [agents] max_snap_s. It uses Plan 2d's timeline (the same frame maths compose uses),
so a snapped plan passes compose's beat check. Anything it can't fix is returned as an error for the Director.
"""
import math
from dataclasses import dataclass
from fractions import Fraction

from editz.beats import BeatInfo
from editz.config import Config
from editz.edit import ClipPlan, ReelPlan, SpeedSegment
from editz.rate import exact_fps
from editz.timeline import TimelineError, check_beats, clip_frames, cut_times, reel_timeline

MIN_CLIP_S = 0.5  # snapping never makes a clip shorter than this (or than it already was)


@dataclass(frozen=True)
class SourceInfo:
    fps: float
    frame_count: int

    @property
    def duration_s(self) -> float:
        return self.frame_count / self.fps


def nearest(xs: list[float], t: float) -> float | None:
    return min(xs, key=lambda x: abs(x - t)) if xs else None


def _with_range(clip: ClipPlan, fps: float, f0: int, f1: int) -> ClipPlan:
    """The clip on whole source frames [f0, f1), speed segments trimmed to it."""
    in_s, out_s = f0 / fps, f1 / fps
    segs = []
    for s in clip.speed:
        a, b = max(s.from_s, in_s), min(s.to_s, out_s)
        if b - a >= 1 / fps:
            segs.append(SpeedSegment(from_s=a, to_s=b, speed=s.speed, blend=s.blend))
    return clip.model_copy(update={"in_s": in_s, "out_s": out_s, "frames": None, "speed": segs})


def reel_rate(plan: ReelPlan, sources: dict[str, SourceInfo]) -> Fraction:
    """The draft's frame rate as compose resolves it: the plan's, else the footage's own (exact)."""
    if plan.fps != "source":
        return Fraction(plan.fps)
    rates = sorted({exact_fps(sources[c.source].fps) for c in plan.clips if c.source in sources})
    return rates[0] if rates else Fraction(25)


def reel_end_s(items: list[tuple[ClipPlan, float, int, int]], cfg: Config, fps: Fraction) -> float:
    last = reel_timeline(items, fps, cfg.compose.base_blend, cfg.compose.slow_blend)[-1]
    return float(Fraction(last.start_frame + last.out_frames) / fps)


def timings(plan: ReelPlan, sources: dict[str, SourceInfo], cfg: Config):
    items = []
    for c in plan.clips:
        s = sources[c.source]
        f0, f1 = clip_frames(c, s.fps, s.frame_count)
        items.append((c, s.fps, f0, f1))
    return reel_timeline(items, reel_rate(plan, sources), cfg.compose.base_blend, cfg.compose.slow_blend)


def snap_plan(plan: ReelPlan, info: BeatInfo, sources: dict[str, SourceInfo], cfg: Config
              ) -> tuple[ReelPlan, list[str]]:
    errors: list[str] = []
    rate = reel_rate(plan, sources)
    limit = cfg.agents.max_snap_s
    tol = cfg.compose.beat_tolerance_frames
    start = plan.music.start_s
    anchor = nearest(sorted(info.downbeats + info.drops), start)
    if anchor is None or abs(anchor - start) > limit:
        errors.append(f"music.start_s {start:g} is not on a downbeat or drop (nearest: {anchor}); "
                      "choose one from the beats tool")
    else:
        start = round(anchor, 4)
    items: list[tuple[ClipPlan, float, int, int]] = []
    out: list[ClipPlan] = []
    for k, clip in enumerate(plan.clips):
        src = sources.get(clip.source)
        if src is None:
            errors.append(f"clip {clip.id}: unknown source {clip.source!r}")
            out.append(clip)
            continue
        try:
            f0, f1 = clip_frames(clip, src.fps, src.frame_count)
        except TimelineError as e:
            errors.append(str(e))
            out.append(clip)
            continue
        end = reel_end_s([*items, (clip, src.fps, f0, f1)], cfg, rate)
        grids = [info.beats]
        if k == len(plan.clips) - 1:  # the reel's end: a phrase boundary, else a downbeat, else a beat
            grids = [info.phrases, info.downbeats, info.beats]
        target = None
        for grid in grids:
            b = nearest(grid, end + start)
            if b is not None and abs(b - start - end) <= limit:
                target = b - start
                break
        if target is None:
            errors.append(f"clip {clip.id}: ends at reel {end:.2f}s, more than {limit:g}s from any beat; "
                          "make it a whole number of beats")
            items.append((clip, src.fps, f0, f1))
            out.append(clip)
            continue
        reach = math.ceil(limit * src.fps)
        shortest = min(f1 - f0, math.ceil(MIN_CLIP_S * src.fps))
        best = None
        for g in range(f1 - reach, f1 + reach + 1):
            if g < f0 + shortest or g > src.frame_count:
                continue
            c = _with_range(clip, src.fps, f0, g)
            off = (reel_end_s([*items, (c, src.fps, f0, g)], cfg, rate) - target) * float(rate)
            if best is None or abs(off) < abs(best[0]):
                best = (off, c, g)
        if best is None or abs(best[0]) > tol:
            errors.append(f"clip {clip.id}: no out point within {limit:g}s puts its cut on the beat at reel "
                          f"{target:.2f}s (source has {src.duration_s:.2f}s)")
            items.append((clip, src.fps, f0, f1))
            out.append(clip)
            continue
        items.append((best[1], src.fps, f0, best[2]))
        out.append(best[1])
    snapped = plan.model_copy(update={"clips": out, "music": plan.music.model_copy(update={"start_s": start})})
    return ReelPlan.model_validate_json(snapped.model_dump_json()), errors


@dataclass(frozen=True)
class ReelCheck:
    """The spec's agent evals for one reel (also enforced on every Director output)."""

    length_s: float
    length_ok: bool
    cuts_ok: bool
    cut_offsets: list[float]  # output frames from the nearest beat
    hook_end_s: float | None
    hook_ok: bool
    fits_cap: bool

    @property
    def ok(self) -> bool:
        return self.length_ok and self.cuts_ok and self.hook_ok and self.fits_cap


def check_reel(plan: ReelPlan, info: BeatInfo, sources: dict[str, SourceInfo], cfg: Config, length_s: float,
               cap_s: float) -> ReelCheck:
    t = timings(plan, sources, cfg)
    rate = reel_rate(plan, sources)
    length = float(Fraction(sum(x.out_frames for x in t)) / rate)
    ok, cuts = check_beats(cut_times(t), info.beats, plan.music.start_s, rate, cfg.compose.beat_tolerance_frames)
    hooks = [c for c in plan.cues if c.role == "hook"]
    hook_end = min((c.end_s for c in hooks), default=None)
    hook_ok = bool(hooks) and hooks[0].start_s <= 0.1 and hook_end is not None and hook_end <= cfg.agents.hook_max_s
    tol = cfg.agents.length_tolerance_s
    return ReelCheck(round(length, 3), length_s - tol <= length <= length_s + tol, ok,
                     [c.off_frames for c in cuts], hook_end, hook_ok, length <= cap_s)
