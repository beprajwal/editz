"""Camera paths -> one pose per frame -> a v360 sendcmd script, and the matching projection maths.

Checked against ffmpeg 9.0.1:
- v360's yaw, pitch, roll and d_fov are runtime commands (`T` flag). With `reset_rot=1` each command sets an
  ABSOLUTE angle and the others keep their values; with the default (0) commands add up as relative rotations.
- One `d_fov` command sets the zoom: v360 derives h_fov and v_fov from it and the output aspect, so a pose
  change costs at most four commands (yaw, pitch, roll, d_fov) and only changed values are sent.
- Every command rebuilds v360's remap table (about 22 / 29 / 41 ms for line / cubic / lanczos at 1080x1920 on an
  M4 Pro), so unchanged values are never re-sent.
- sendcmd fires a command on the first frame whose time is >= the command's time. Commands for frame k are
  timed (k - 0.5) / fps, half a frame early, so float rounding can never move them to the wrong frame.
- Roll is applied last, in the camera: +roll turns the picture anticlockwise (a point right of centre moves up).

Output formats (Plan 5). A keyframe's `fov` is the horizontal field of view of a 9:16 frame. Every other format
keeps that frame's VERTICAL field of view (so a subject is as tall in the frame as in 9:16) and widens or narrows
horizontally with its aspect: h_fov = 2 atan(tan(v_fov / 2) * W / H) (lens()). Wide formats would get very wide
(16:9 at fov 70 -> 131 degrees, stretched at the edges), so h_fov is capped at MAX_H_FOV = 120 degrees, the
widest 9:16 shot a keyframe may ask for; a capped frame keeps its aspect by zooming in (its vertical field
narrows: 16:9 at fov 70 shows 88.5 instead of 102.4 degrees) and is counted and reported. One `d_fov` command
still sets the zoom (v360 derives h_fov and v_fov from it and the output aspect; checked against renders with
explicit h_fov/v_fov). A 9:16 frame takes exactly the pre-Plan-5 formulas, so 9:16 output is unchanged.

Little planet (#89). A keyframe's `projection` "planet" (or a clip's `planet` intro) gives the pose a planet
weight 0..1, interpolated like any channel. A clip with any weight is rendered through two v360s (split): the
flat one as always, and a stereographic (`sg`) one whose view goes from straight down at PLANET_D_FOV (weight 1)
to the flat pose's own direction and field (weight PLANET_MIX); `blend@mix` shows the planet branch at full
opacity down to PLANET_MIX, then crossfades to the flat branch (two near-identical views by then). All three are driven by sendcmd.

Interpolation between keyframes follows each keyframe's `ease`: "linear"; "hold" (jump at the next keyframe);
"ease" (smoothstep: stops at every keyframe); "smooth" (monotone cubic Hermite, Fritsch-Carlson slopes: passes
through every keyframe without overshooting, so a pan never swings past its target). Yaw is unwrapped first so
a move from 170 to -170 goes the short way, through 180. Then each channel is smoothed with a zero-phase,
critically damped low-pass (two one-pole filters run forwards and backwards, time constant `smoothing_s`):
jitter from dense, tracked keyframes goes, and nothing lags behind the action.
"""
import math
from collections.abc import Sequence
from dataclasses import dataclass, replace

import numpy as np

from editz.edit import CameraPath
from editz.views import View, angles_to_flat, wrap_yaw

TARGET = "v360@cam"
PLANET_TARGET = "v360@planet"
MIX_TARGET = "blend@mix"
PLANET_D_FOV = 260.0  # diagonal field of the planet view (stereographic): the ground closes into a small globe
PLANET_MIX = 0.2  # below this planet weight the stereographic view crossfades to the flat one
MAX_H_FOV = 120.0  # degrees: no format looks wider than the widest 9:16 shot (Keyframe.fov's maximum)


@dataclass(frozen=True)
class Lens:
    """What a keyframe fov shows in one frame size: horizontal, vertical and diagonal fields of view."""

    h_fov: float
    v_fov: float
    d_fov: float
    capped: bool  # h_fov hit MAX_H_FOV (the vertical field narrowed to keep the aspect)


def _is_9x16(width: int, height: int) -> bool:
    return width * 16 == height * 9


def lens(fov: float, width: int, height: int) -> Lens:
    """Keep the vertical field of view of a 9:16 frame `fov` degrees wide; cap the horizontal one."""
    if _is_9x16(width, height):  # the reference format: exactly the pre-Plan-5 maths
        half = math.tan(math.radians(fov) / 2)
        v = math.degrees(2 * math.atan(half * height / width))
        d = math.degrees(2 * math.atan(half * math.hypot(1, height / width)))
        return Lens(fov, v, d, False)
    tv = math.tan(math.radians(fov) / 2) * 16 / 9
    th = tv * width / height
    cap = math.tan(math.radians(MAX_H_FOV) / 2)
    capped = th > cap + 1e-12
    if capped:
        th, tv = cap, cap * height / width
    deg = lambda x: math.degrees(2 * math.atan(x))  # noqa: E731
    return Lens(deg(th), deg(tv), deg(math.hypot(th, tv)), capped)


def path_for(path: CameraPath, aspect: str) -> CameraPath:
    """The path one format follows: its `overrides` keyframes when it has some, else the shared ones."""
    kfs = path.overrides.get(aspect)
    return path if kfs is None else path.model_copy(update={"keyframes": kfs})


def capped_frames(poses: Sequence["Pose"], width: int, height: int) -> int:
    return sum(lens(p.fov, width, height).capped for p in poses)


@dataclass(frozen=True)
class Pose:
    yaw: float
    pitch: float
    fov: float  # horizontal, degrees, of a 9:16 frame (lens() gives what another format shows)
    roll: float = 0.0
    planet: float = 0.0  # little-planet weight (#89): 1 = planet view, 0 = flat


def unwrap(yaws: Sequence[float]) -> list[float]:
    """Shift each yaw by whole turns so it is within 180 degrees of the previous one."""
    out: list[float] = []
    for y in yaws:
        if out:
            y = out[-1] + wrap_yaw(y - out[-1])
            if y - out[-1] == 180.0:  # exactly opposite: keep turning the way the numbers go
                y = out[-1] + 180.0
        out.append(float(y))
    return out


def _slopes(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Fritsch-Carlson monotone slopes at inner keyframes (0 where the data turns), and 0 at the first and last
    keyframe, where the path joins the constant hold before and after it."""
    n = len(x)
    m = np.zeros(n)
    d = np.diff(y) / np.diff(x)
    h = np.diff(x)
    for i in range(1, n - 1):
        if d[i - 1] * d[i] > 0:
            w1, w2 = 2 * h[i] + h[i - 1], h[i] + 2 * h[i - 1]
            m[i] = (w1 + w2) / (w1 / d[i - 1] + w2 / d[i])
    return m


def channel(times: Sequence[float], values: Sequence[float], eases: Sequence[str], t: np.ndarray) -> np.ndarray:
    """Interpolate one channel at times t (held constant before the first and after the last keyframe)."""
    x = np.asarray(times, dtype=float)
    y = np.asarray(values, dtype=float)
    t = np.asarray(t, dtype=float)
    if len(x) == 1:
        return np.full(t.shape, y[0])
    m = _slopes(x, y)
    out = np.empty(t.shape)
    for n, tq in enumerate(t):
        if tq <= x[0]:
            out[n] = y[0]
            continue
        if tq >= x[-1]:
            out[n] = y[-1]
            continue
        i = int(np.searchsorted(x, tq, side="right") - 1)
        h = x[i + 1] - x[i]
        u = (tq - x[i]) / h
        ease = eases[i]
        if ease == "hold":
            out[n] = y[i]
        elif ease == "linear":
            out[n] = y[i] + (y[i + 1] - y[i]) * u
        elif ease == "ease":
            out[n] = y[i] + (y[i + 1] - y[i]) * (u * u * (3 - 2 * u))
        else:  # smooth: cubic Hermite with monotone slopes
            h00, h10 = 2 * u**3 - 3 * u**2 + 1, u**3 - 2 * u**2 + u
            h01, h11 = -2 * u**3 + 3 * u**2, u**3 - u**2
            out[n] = h00 * y[i] + h10 * h * m[i] + h01 * y[i + 1] + h11 * h * m[i + 1]
    return out


def smooth(values: np.ndarray, fps: float, tau: float) -> np.ndarray:
    """Zero-phase critically damped low-pass: two one-pole filters, forwards then backwards, edges held."""
    v = np.asarray(values, dtype=float)
    if tau <= 0 or len(v) < 2:
        return v.copy()
    a = 1.0 - math.exp(-1.0 / (fps * tau))
    pad = int(math.ceil(6 * tau * fps))
    x = np.concatenate([np.full(pad, v[0]), v, np.full(pad, v[-1])])

    def one_pole(seq: np.ndarray) -> np.ndarray:
        out = np.empty_like(seq)
        acc = seq[0]
        for i, s in enumerate(seq):
            acc += a * (s - acc)
            out[i] = acc
        return out

    for _ in range(2):  # forwards + backwards, twice = critically damped (second order), no phase shift
        x = one_pole(x)
        x = one_pole(x[::-1])[::-1]
    return x[pad:pad + len(v)]


def poses_for(path: CameraPath, times: Sequence[float], fps: float | None = None, step: float = 0.01) -> list[Pose]:
    """One pose per time (source seconds). `fps` (the frame rate of `times`) enables smoothing."""
    kt = [k.t for k in path.keyframes]
    eases = [k.ease for k in path.keyframes]
    t = np.asarray(times, dtype=float)
    chans = {
        "yaw": channel(kt, unwrap([k.yaw for k in path.keyframes]), eases, t),
        "pitch": channel(kt, [k.pitch for k in path.keyframes], eases, t),
        "fov": channel(kt, [k.fov for k in path.keyframes], eases, t),
        "roll": channel(kt, [k.roll for k in path.keyframes], eases, t),
    }
    planet = any(k.projection == "planet" for k in path.keyframes)
    if planet:
        chans["planet"] = channel(kt, [float(k.projection == "planet") for k in path.keyframes], eases, t)
    if fps and path.smoothing_s > 0:
        chans = {k: smooth(v, fps, path.smoothing_s) for k, v in chans.items()}
    r = lambda x: round(round(float(x) / step) * step, 4) + 0.0  # noqa: E731  (+0.0 turns -0.0 into 0.0)
    weights = [round(min(1.0, max(0.0, float(w))), 3) + 0.0 for w in chans["planet"]] if planet else [0.0] * len(t)
    return [Pose(r(wrap_yaw(y)), r(min(90.0, max(-90.0, p))), r(min(120.0, max(20.0, f))), r(ro), w)
            for y, p, f, ro, w in zip(chans["yaw"], chans["pitch"], chans["fov"], chans["roll"], weights)]


def apply_planet(poses: Sequence[Pose], times: Sequence[float], hold_s: float, unroll_s: float) -> list[Pose]:
    """A clip's planet intro: weight 1 for `hold_s` after the first frame's time, then a smoothstep to 0 over
    `unroll_s` (times are the frames' source seconds). Keyframe planet weights are kept where they are higher."""
    if not poses:
        return []
    t0 = times[0]
    out = []
    for p, t in zip(poses, times):
        u = min(1.0, max(0.0, (t - t0 - hold_s) / unroll_s))
        w = 1.0 - u * u * (3 - 2 * u)
        out.append(replace(p, planet=max(p.planet, round(w, 3) + 0.0)))
    return out


def planet_pose(pose: Pose, width: int, height: int) -> tuple[float, float, float, float]:
    """(pitch, d_fov, roll, mix) of the stereographic branch: straight down at PLANET_D_FOV for weight 1, the flat
    pose's direction and diagonal field for weight 0; `mix` is the planet branch's opacity."""
    w = pose.planet
    # the stereographic view reaches the flat pose's direction and field by PLANET_MIX, then fades out under it,
    # so the crossfade only ever mixes two near-identical views
    g = min(1.0, max(0.0, (w - PLANET_MIX) / (1 - PLANET_MIX)))
    g = g * g * (3 - 2 * g)
    # the stereographic field whose centre scale equals the flat view's: 2 tan(D'/4) = tan(D/2)
    flat = math.degrees(4 * math.atan(math.tan(math.radians(d_fov(pose.fov, width, height)) / 2) / 2))
    pitch = pose.pitch + (-90.0 - pose.pitch) * g
    fov = flat + (PLANET_D_FOV - flat) * g
    m = min(1.0, w / PLANET_MIX)
    mix = m * m * (3 - 2 * m)
    return round(pitch, 3) + 0.0, round(fov, 3), round(pose.roll * (1 - g), 3) + 0.0, round(mix, 3)


def has_planet(poses: Sequence[Pose]) -> bool:
    return any(p.planet > 0 for p in poses)


def d_fov(fov: float, width: int, height: int) -> float:
    """The diagonal field of view of a width x height frame at keyframe fov `fov` (what v360's d_fov expects)."""
    return lens(fov, width, height).d_fov


def v360_filter(pose: Pose, width: int, height: int, interp: str) -> str:
    """The named v360 filter, starting at `pose`; sendcmd moves it from there."""
    return (f"{TARGET}=e:flat:yaw={pose.yaw:g}:pitch={pose.pitch:g}:roll={pose.roll:g}:"
            f"d_fov={d_fov(pose.fov, width, height):.4f}:w={width}:h={height}:reset_rot=1:interp={interp}")


def planet_filter(pose: Pose, width: int, height: int, interp: str) -> str:
    """The flat v360 and the stereographic one side by side, mixed by `blend@mix` (one input, one output)."""
    pitch, fov, roll, mix = planet_pose(pose, width, height)
    sg = (f"{PLANET_TARGET}=e:sg:yaw={pose.yaw:g}:pitch={pitch:g}:roll={roll:g}:d_fov={fov:.4f}:w={width}:"
          f"h={height}:reset_rot=1:interp={interp}")
    return (f"split[pl_a][pl_b];[pl_a]{sg}[pl_p];[pl_b]{v360_filter(pose, width, height, interp)}[pl_f];"
            f"[pl_p][pl_f]{MIX_TARGET}=all_mode=normal:all_opacity={mix:g}")


def sendcmd_script(poses: Sequence[Pose], fps: float, width: int, height: int) -> str:
    """sendcmd lines for frames 1.. (frame 0's pose is in the filter's options); only changed values are sent.
    With a planet weight anywhere in the clip, the planet branch and the mix get their own commands."""
    lines = []
    planet = has_planet(poses)
    for k in range(1, len(poses)):
        prev, cur = poses[k - 1], poses[k]
        cmds = [f"{TARGET} {name} {getattr(cur, name):g}" for name in ("yaw", "pitch", "roll")
                if getattr(cur, name) != getattr(prev, name)]
        if cur.fov != prev.fov:
            cmds.append(f"{TARGET} d_fov {d_fov(cur.fov, width, height):.4f}")
        if planet:
            before, after = planet_pose(prev, width, height), planet_pose(cur, width, height)
            if cur.yaw != prev.yaw:
                cmds.append(f"{PLANET_TARGET} yaw {cur.yaw:g}")
            for i, name in enumerate(("pitch", "d_fov", "roll")):
                if after[i] != before[i]:
                    cmds.append(f"{PLANET_TARGET} {name} {after[i]:g}")
            if after[3] != before[3]:
                cmds.append(f"{MIX_TARGET} all_opacity {after[3]:g}")
        if cmds:
            lines.append(f"{(k - 0.5) / fps:.6f} {', '.join(cmds)};")
    return "\n".join(lines) + ("\n" if lines else "")


def frame_point(pose: Pose, width: int, height: int, yaw: float, pitch: float) -> tuple[float, float] | None:
    """Where a direction (yaw, pitch) appears in the reframed frame, or None when it is behind the camera."""
    p = angles_to_flat(View(pose.yaw, pose.pitch, lens(pose.fov, width, height).h_fov, width, height), yaw, pitch)
    if p is None or pose.roll == 0:
        return p
    r = math.radians(pose.roll)
    dx, dy = p[0] - width / 2, height / 2 - p[1]  # dy points up
    return width / 2 + dx * math.cos(r) - dy * math.sin(r), height / 2 - (dx * math.sin(r) + dy * math.cos(r))
