"""Shot variety for a reel's camera paths (issue #54) and the hook's opening move (issue #57): deterministic
checks the Cameraman's submit_result runs, so a reel can't be twelve copies of the same handlebar view.

360 footage can look anywhere, but stitched yaw 0 is not "forward": FlowState without direction lock turns with
the camera, so the direction of travel sits at a different stitched yaw in every clip. The Cameraman states it
per clip (`forward_yaw`, read off the overview: where the road ahead is), and every angle here is relative to it.

Each clip gets an angle class from its keyframes (sampled over the clip, no smoothing):
- "move": the view turns >= MOVE_YAW_DEG (or tilts >= MOVE_PITCH_DEG, or zooms >= MOVE_FOV_DEG) within the clip:
  a reveal, a yaw sweep, a push-in;
- else "up"/"down" when it looks >= TILT_DEG above/below the horizon (overhead trees, the road rushing past);
- else by the mean yaw relative to forward: "forward" (within 35 degrees), "back" (the rider, 145+), or
  "side-left"/"side-right".
The checks (reels of VARIETY_MIN_CLIPS clips or more; shorter ones are too small to judge):
- every clip states forward_yaw;
- at least min_classes(n) different classes (4 for 10+ clips);
- at most MAX_FORWARD_SHARE of the clips are a static forward view, and at least one clip is a "move";
- two consecutive static clips must differ by SAME_YAW_DEG in relative yaw, SAME_PITCH_DEG in pitch or
  SAME_FOV_DEG in fov (a cut between two near-identical views reads as a jump cut);
- a static clip in a 9:16 reel is no wider than MAX_STATIC_FOV (wider looks fisheye at the edges);
- the hook clip (the first) moves in its first HOOK_MOVE_S: >= HOOK_MOVE_DEG of yaw/pitch or HOOK_ZOOM_DEG of fov.
"""
import math
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from editz.camera import poses_for
from editz.edit import CameraPath
from editz.views import wrap_yaw

VARIETY_MIN_CLIPS = 4
MOVE_YAW_DEG = 35.0
MOVE_PITCH_DEG = 20.0
MOVE_FOV_DEG = 20.0
TILT_DEG = 25.0
FORWARD_DEG = 35.0
BACK_DEG = 145.0
SAME_YAW_DEG = 25.0
SAME_PITCH_DEG = 12.0
SAME_FOV_DEG = 12.0
MAX_FORWARD_SHARE = 0.5
MAX_FORWARD_SHARE_RIDER = 0.7  # with the rider kept out of frame, the road ahead is most of what is left (#65)
MAX_STATIC_FOV = 80.0
HOOK_MOVE_S = 1.0
HOOK_MOVE_DEG = 12.0
HOOK_ZOOM_DEG = 8.0
SAMPLES = 24

# forward: a fixed stitched yaw, or the measured bike forward as a function of source times (editz.heading)
Forward = float | Callable[[np.ndarray], np.ndarray]


@dataclass(frozen=True)
class Shot:
    clip: str
    kind: str  # move / up / down / forward / back / side-left / side-right
    rel_yaw: float  # mean yaw relative to forward (static clips)
    pitch: float
    fov: float
    yaw_span: float


def min_classes(n: int) -> int:
    return min(4, max(2, math.ceil(n / 3)))


def _poses(path: CameraPath, t0: float, t1: float, n: int = SAMPLES):
    times = np.linspace(t0, max(t0, t1), n)
    return poses_for(path.model_copy(update={"smoothing_s": 0.0}), list(times))


def _span(values: list[float]) -> float:
    return max(values) - min(values) if values else 0.0


def classify(clip: str, path: CameraPath, t0: float, t1: float, forward_yaw: Forward) -> Shot:
    poses = _poses(path, t0, t1)
    times = np.linspace(t0, max(t0, t1), SAMPLES)
    fwd = forward_yaw(times) if callable(forward_yaw) else np.full(SAMPLES, forward_yaw)
    rel = np.unwrap(np.radians([wrap_yaw(p.yaw - f) for p, f in zip(poses, fwd)]))
    rel_deg = [math.degrees(r) for r in rel]
    pitches, fovs = [p.pitch for p in poses], [p.fov for p in poses]
    yaw_span = _span(rel_deg)
    mean_rel = wrap_yaw(float(np.mean(rel_deg)))
    pitch, fov = float(np.mean(pitches)), float(np.mean(fovs))
    if yaw_span >= MOVE_YAW_DEG or _span(pitches) >= MOVE_PITCH_DEG or _span(fovs) >= MOVE_FOV_DEG:
        kind = "move"
    elif pitch >= TILT_DEG:
        kind = "up"
    elif pitch <= -TILT_DEG:
        kind = "down"
    elif abs(mean_rel) <= FORWARD_DEG:
        kind = "forward"
    elif abs(mean_rel) >= BACK_DEG:
        kind = "back"
    else:
        kind = "side-right" if mean_rel > 0 else "side-left"
    return Shot(clip, kind, round(mean_rel, 1), round(pitch, 1), round(fov, 1), round(yaw_span, 1))


def hook_moves(path: CameraPath, t0: float, t1: float) -> bool:
    poses = _poses(path, t0, min(t1, t0 + HOOK_MOVE_S), 12)
    rel = [math.degrees(r) for r in np.unwrap(np.radians([p.yaw for p in poses]))]
    return (_span(rel) >= HOOK_MOVE_DEG or _span([p.pitch for p in poses]) >= HOOK_MOVE_DEG
            or _span([p.fov for p in poses]) >= HOOK_ZOOM_DEG)


def variety_problems(clips: list[tuple[str, CameraPath, float, float, Forward | None]], aspect: str = "9:16",
                     rider_ok: bool = True) -> tuple[list[str], list[Shot]]:
    """clips: (id, path, in_s, out_s, forward) in the reel's order. Returns (problems, shots). `rider_ok` False:
    the rider must stay out of frame (editz.rider), so the suggestions don't send the camera to them."""
    n = len(clips)
    if n < VARIETY_MIN_CLIPS:
        return [], []
    missing = [c for c, _, _, _, fwd in clips if fwd is None]
    if missing:
        return [f"give forward_yaw for clips {missing}: the stitched yaw of the direction of travel (the road "
                "ahead) in each clip's overview; it differs from clip to clip, and the shot-variety rules are "
                "relative to it"], []
    shots = [classify(c, p, a, b, fwd) for c, p, a, b, fwd in clips]
    problems = []
    kinds = [s.kind for s in shots]
    need = min_classes(n)
    if len(set(kinds)) < need:
        kinds_hint = ("forward POV, a look back at the rider, side scenery left/right, a reveal or yaw sweep within a "
                      "clip, an occasional look up or down" if rider_ok else
                      "forward POV over the tank, forward diagonals, a look up at the sky/trees ahead, a look down "
                      "at the road and the front wheel, a push-in or small sweep within a clip")
        problems.append(f"shot variety: {n} clips use only {sorted(set(kinds))}; use at least {need} kinds of angle "
                        f"across the reel ({kinds_hint})")
    forward = sum(k == "forward" for k in kinds)
    share = MAX_FORWARD_SHARE if rider_ok else MAX_FORWARD_SHARE_RIDER
    if forward > share * n:
        problems.append(f"{forward} of {n} clips are a static forward view (at most {int(share * n)}): "
                        + ("turn some to the rider, the side scenery or a moving reveal" if rider_ok else
                           "tilt some up to the sky/trees or down to the road, or give them a push-in or a move"))
    if "move" not in kinds:
        problems.append("no clip moves: give at least one clip a reveal " + (
            "(e.g. a smooth yaw sweep of 60-120 degrees from the road to the mountains, or from the rider to the "
            "road)" if rider_ok else "(e.g. a tilt from the sky down to the road, or a push-in of 20+ degrees of fov)")
            + " with 2+ keyframes")
    for a, b in zip(shots, shots[1:]):
        if "move" in (a.kind, b.kind):
            continue
        dy = abs(wrap_yaw(a.rel_yaw - b.rel_yaw))
        if dy < SAME_YAW_DEG and abs(a.pitch - b.pitch) < SAME_PITCH_DEG and abs(a.fov - b.fov) < SAME_FOV_DEG:
            problems.append(f"clips {a.clip} and {b.clip} follow each other with nearly the same view (yaw "
                            f"{a.rel_yaw:g}/{b.rel_yaw:g} from forward, pitch {a.pitch:g}/{b.pitch:g}, fov "
                            f"{a.fov:g}/{b.fov:g}): change the angle by {SAME_YAW_DEG:g}+ degrees, the pitch, or the fov")
    if aspect == "9:16":
        wide = [s.clip for s in shots if s.kind != "move" and s.fov > MAX_STATIC_FOV]
        if wide:
            problems.append(f"clips {wide}: a static 9:16 view wider than {MAX_STATIC_FOV:g} degrees looks fisheye at "
                            "the edges; use 55-70 (62 is a good default), wider only inside a move")
    first, path, t0, t1, _ = clips[0]
    if not hook_moves(path, t0, t1):
        problems.append(f"hook clip {first}: the view must move in its first {HOOK_MOVE_S:g}s (a yaw/pitch sweep of "
                        f"{HOOK_MOVE_DEG:g}+ degrees or a {HOOK_ZOOM_DEG:g}+ degree push-in) so the reel opens on motion")
    return problems, shots
