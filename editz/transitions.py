"""Transitions between clips (#37): resolved lengths, the xfade graph, and the 360 whip's camera sweep.

Every transition is centred on its cut, so the cut stays on its beat and the reel keeps its exact frame count
and its sync with the music. A transition of d frames (even) into clip i:
- xfade types (dissolve, slide, zoom, blur): clip i-1 gets d/2 held frames after its end and clip i d/2 held
  frames before its start (tpad clone: the clips are not lengthened in the source), and xfade crosses them over
  d frames from (start of i - d/2). Total length: (S + d/2) + (d/2 + N) - d = S + N, exactly the cut timeline.
- whip (clips of one source): no overlap at all. Reframe turns the last d/2 output frames of clip i-1 and the first
  d/2 of clip i into a fast yaw sweep (accelerating out, decelerating in), so the camera really pans across the
  sphere: from one clip's view to the next when they are 40-120 degrees apart, else a 70 degree pan out of one and
  into the other (never round the back, where a bike-mounted camera sees the rider); compose adds motion blur.
The length is `frames`, else `beats` x the track's beat period (DEFAULT_BEATS), made even and at most the
shorter neighbouring clip (and MAX_FRAMES).
"""
import math
from dataclasses import dataclass
from fractions import Fraction

from editz.camera import Pose
from editz.edit import ReelPlan, Transition
from editz.views import wrap_yaw

XFADE = {"dissolve": "fade", "zoom": "zoomin", "blur": "hblur"}
SLIDES = {"left": "smoothleft", "right": "smoothright", "up": "smoothup", "down": "smoothdown"}
DEFAULT_BEATS = {"dissolve": 0.5, "slide": 0.5, "zoom": 0.5, "blur": 0.5, "whip": 0.25}
FALLBACK_FRAMES = 8  # without a beat grid
MAX_FRAMES = 30
WHIP_MIN, WHIP_MAX = 40.0, 120.0  # degrees between the two views for one continuous pan
WHIP_DEG = 70.0  # otherwise: a pan this wide (half out of one clip, half into the next), never round the back
BLUR_LIGHT, BLUR_HEAVY = 0.025, 0.07  # gblur sigma as a share of the frame width, outer / inner half of a whip


@dataclass(frozen=True)
class Resolved:
    clip: int  # index of the clip the transition leads into
    type: str
    frames: int  # output frames, even
    direction: str
    asset: str | None = None
    graph: tuple[str, ...] = ()
    base: str | None = None

    @property
    def half(self) -> int:
        return self.frames // 2

    def as_dict(self) -> dict:
        return {"into": self.clip, "type": self.type, "frames": self.frames, "direction": self.direction,
                **({"asset": self.asset} if self.asset else {}), **({"base": self.base} if self.base else {})}


def length(tr: Transition, bpm: float | None, fps: Fraction | float, longest: int) -> int:
    """Output frames of a transition: even, 2..min(MAX_FRAMES, longest)."""
    if tr.frames is not None:
        d = tr.frames
    elif bpm:
        d = round((tr.beats or DEFAULT_BEATS.get(tr.base or tr.type, .5)) * 60.0 / bpm * float(fps))
    else:
        d = FALLBACK_FRAMES
    d = min(d, MAX_FRAMES, longest)
    return max(2, d - d % 2) if longest >= 2 else 0


def resolve(plan: ReelPlan, out_frames: list[int], bpm: float | None, fps: Fraction | float) -> list[Resolved]:
    """The plan's non-cut transitions, with their lengths (out_frames: each clip's output frames)."""
    out = []
    for i, clip in enumerate(plan.clips):
        tr = clip.transition
        if i == 0 or tr is None or tr.type == "cut":
            continue
        d = length(tr, bpm, fps, min(out_frames[i - 1], out_frames[i]))
        if d >= 2:
            out.append(Resolved(i, tr.type, d, tr.direction, base=tr.base))
    return out


def xfade_name(r: Resolved) -> str:
    return SLIDES[r.direction] if r.type == "slide" else XFADE[r.type]


def join_graph(n: int, starts: list[int], fps: str, trs: list[Resolved], total: int, look_chain: str,
               width: int) -> str:
    """[c0]..[c<n-1>] (each exactly its frame count) -> [v]: cuts by concat, transitions by xfade or whip blur."""
    by_clip = {r.clip: r for r in trs}
    lines, label = [], "[c0]"
    pads: dict[int, list[str]] = {i: [] for i in range(n)}
    blur: dict[int, list[str]] = {i: [] for i in range(n)}
    for r in trs:
        if r.type == "whip" or r.base == "whip":
            # n counts frames inside each clip: the last `half` of the one before, the first `half` of this one
            light, heavy = max(1.0, BLUR_LIGHT * width), max(1.0, BLUR_HEAVY * width)
            inner = max(1, r.half // 2)
            prev_len = starts[r.clip] - starts[r.clip - 1]
            blur[r.clip - 1] += [f"gblur=sigma={light:.1f}:sigmaV=0.01:enable='gte(n,{prev_len - r.half})'",
                                 f"gblur=sigma={heavy:.1f}:sigmaV=0.01:enable='gte(n,{prev_len - inner})'"]
            blur[r.clip] += [f"gblur=sigma={light:.1f}:sigmaV=0.01:enable='lt(n,{r.half})'",
                             f"gblur=sigma={heavy:.1f}:sigmaV=0.01:enable='lt(n,{inner})'"]
        else:
            pads[r.clip - 1].append(f"tpad=stop_mode=clone:stop={r.half}")
            pads[r.clip].append(f"tpad=start_mode=clone:start={r.half}")
    tb = Fraction(1) / Fraction(fps)  # one timebase everywhere: xfade refuses inputs whose timebases differ
    settb = f"settb={tb.numerator}/{tb.denominator}"
    for i in range(n):
        lines.append(f"[c{i}]{','.join(blur[i] + pads[i] + [settb])}[t{i}]")
    src = [f"[t{i}]" for i in range(n)]
    label = src[0]
    for i in range(1, n):
        r = by_clip.get(i)
        out = f"[j{i}]"
        if r is not None and r.type == "asset":
            if not r.graph:
                raise ValueError("asset transition has not been compiled")
            # Split only the padded transition span. The surrounding edit retains
            # its frame positions, including pads needed by a subsequent cut.
            start = starts[i] - r.half
            # A whip already occupies the tail/head halves of the original clips.
            # Hold each swept half to supply two d-frame graph inputs, then replace
            # those same halves. Other transition pads retain their existing span.
            outgoing_end = starts[i] if r.base == "whip" else start + r.frames
            incoming_end = r.half if r.base == "whip" else r.frames
            outgoing_pad = f",tpad=stop_mode=clone:stop={r.half},setpts=N/({fps}*TB)" if r.base == "whip" else ""
            incoming_pad = f",tpad=start_mode=clone:start={r.half},setpts=N/({fps}*TB)" if r.base == "whip" else ""
            lines += [
                f"{label}split[ap{i}][aa{i}]",
                f"[ap{i}]trim=end_frame={start},setpts=PTS-STARTPTS[ax{i}]",
                f"[aa{i}]trim=start_frame={start}:end_frame={outgoing_end},setpts=PTS-STARTPTS{outgoing_pad}[xa{i}]",
                f"{src[i]}split[ab{i}][ar{i}]",
                f"[ab{i}]trim=end_frame={incoming_end},setpts=PTS-STARTPTS{incoming_pad}[xb{i}]",
                f"[ar{i}]trim=start_frame={incoming_end},setpts=PTS-STARTPTS[ay{i}]",
                *r.graph,
                f"[ax{i}][xf{i}][ay{i}]concat=n=3:v=1:a=0,{settb}{out}",
            ]
        elif r is not None and r.type != "whip":
            offset = Fraction(starts[i] - r.half) / Fraction(fps)
            lines.append(f"{label}{src[i]}xfade=transition={xfade_name(r)}:duration={float(r.frames / Fraction(fps)):.6f}:"
                         f"offset={float(offset):.6f},{settb}{out}")
        else:
            lines.append(f"{label}{src[i]}concat=n=2:v=1:a=0,{settb}{out}")
        label = out
    tail = f"trim=end_frame={total},tpad=stop_mode=clone:stop={total},trim=end_frame={total},setpts=N/({fps}*TB)"
    from editz.raster import chain as join

    lines.append(f"{label}{join(tail, look_chain, 'format=yuv420p')}[v]")
    return ";".join(lines)


# ---- the 360 whip ------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Sweep:
    """Extra yaw over the first `head` or last `tail` frames of a clip's own frames (source frames)."""

    head: int = 0
    head_deg: float = 0.0  # yaw offset at the clip's first frame, easing to 0
    tail: int = 0
    tail_deg: float = 0.0  # yaw offset at the clip's last frame, easing from 0

    def as_dict(self) -> dict:
        return {"head": self.head, "head_deg": round(self.head_deg, 3), "tail": self.tail,
                "tail_deg": round(self.tail_deg, 3)}


def sweep_total(yaw_from: float, yaw_to: float, direction: str) -> float:
    """Degrees the whip turns (+ = right). When the two views are WHIP_MIN..WHIP_MAX apart, the short way: one
    continuous pan from the first view to the second. Otherwise (views nearly the same, or far apart, which on a
    bike-mounted camera would sweep across the rider) a fixed WHIP_DEG pan the way `direction` says, out of one
    view and into the other; the jump at the cut is hidden in the motion blur at full speed."""
    delta = wrap_yaw(yaw_to - yaw_from)
    if WHIP_MIN <= abs(delta) <= WHIP_MAX:
        return delta
    return WHIP_DEG if direction == "right" else -WHIP_DEG


def sweeps(plan: ReelPlan, first_last: dict[str, tuple[Pose, Pose]], src_fps: dict[str, float],
           trs: list[Resolved], out_fps: Fraction | float) -> dict[str, Sweep]:
    """Per clip id: the head/tail sweep its reframe applies (first_last: its unswept first and last pose)."""
    out: dict[str, Sweep] = {}
    for r in trs:
        if r.type != "whip" and r.base != "whip":
            continue
        a, b = plan.clips[r.clip - 1], plan.clips[r.clip]
        total = sweep_total(first_last[a.id][1].yaw, first_last[b.id][0].yaw, r.direction)
        ka = max(1, math.ceil(r.half * src_fps[a.id] / float(out_fps)))
        kb = max(1, math.ceil(r.half * src_fps[b.id] / float(out_fps)))
        sa, sb = out.get(a.id, Sweep()), out.get(b.id, Sweep())
        out[a.id] = Sweep(sa.head, sa.head_deg, ka, total / 2)
        out[b.id] = Sweep(kb, -total / 2, sb.tail, sb.tail_deg)
    return out


def apply_sweep(poses: list[Pose], sw: Sweep | None) -> list[Pose]:
    """The poses with the sweep's yaw added: quadratic ease (fast at the cut, still at the far end)."""
    if sw is None or not poses:
        return poses
    n, out = len(poses), list(poses)
    for j in range(min(sw.tail, n)):  # j = 0 at the last frame
        u = (min(sw.tail, n) - j) / min(sw.tail, n)  # 1 at the last frame
        k = n - 1 - j
        out[k] = Pose(round(wrap_yaw(out[k].yaw + sw.tail_deg * u * u), 4), out[k].pitch, out[k].fov, out[k].roll)
    for j in range(min(sw.head, n)):
        u = 1 - j / min(sw.head, n)  # 1 at the first frame
        out[j] = Pose(round(wrap_yaw(out[j].yaw + sw.head_deg * u * u), 4), out[j].pitch, out[j].fov, out[j].roll)
    return out
