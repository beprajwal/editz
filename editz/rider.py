"""Keep the camera's own rider out of frame (issue #65), on top of editz.heading's bike-forward estimate.

- bake_bike_path(): the Cameraman may give a clip's yaws relative to the bike's forward direction
  (`yaw_ref: "bike"`): 0 is straight down the road, +25 a forward diagonal to the right. editz turns them into
  stitched yaws that follow the measured heading, so a view stays on the road while the picture drifts.
- rider_problems(): samples a camera path in every output format and measures how much of each frame looks into
  the rider zone (editz.heading.in_rider_zone), at the estimated forward and at forward +- its uncertainty. A clip
  over [camera] rider_mean on average or rider_peak at any moment is a problem: the Cameraman's submit_result
  refuses it and QA reports it.
- fit_formats(): a wide format (16:9) keeps the 9:16 frame's height and so sees far to the sides, onto the
  rider's arms; when only such a format shows the rider, editz narrows that format's field of view itself (an
  `overrides` entry) rather than sending the agent round again.
"""
from dataclasses import dataclass

import numpy as np

from editz.camera import lens, path_for, poses_for, smooth
from editz.config import Config
from editz.edit import CameraPath, Keyframe
from editz.heading import Heading, rider_share
from editz.views import wrap_yaw

BAKE_STEP_S = 0.25  # baked keyframes every quarter second (plus the agent's own times)
FORWARD_TAU_S = 0.6  # the measured forward is smoothed this much before a view follows it
SAMPLES = 8  # moments sampled per clip and format for the rider share
NARROWING = (0.9, 0.8, 0.7, 0.6, 0.5, 0.4)  # fov factors fit_formats tries for a format that shows the rider
TURN_BACK = (0.0, 0.35, 0.7)  # ... and how far back towards bike forward it turns the view


def rider_mode(cfg: Config, headings: dict[str, Heading | None]) -> bool:
    """True when the rider must stay out of frame."""
    if cfg.camera.rider != "auto":
        return cfg.camera.rider == "avoid"
    return any(h is not None and h.ok for h in headings.values())


def _forward(heading: Heading, times: np.ndarray) -> np.ndarray:
    """The measured forward at `times`, smoothed on a regular grid (unwrapped degrees)."""
    grid = np.arange(times.min() - 1, times.max() + 1 + BAKE_STEP_S, BAKE_STEP_S)
    raw = np.degrees(np.unwrap(np.radians(heading.forward_at(grid))))
    return np.interp(times, grid, smooth(raw, 1 / BAKE_STEP_S, FORWARD_TAU_S))


def bake_keyframes(keyframes: list[Keyframe], heading: Heading, t0: float, t1: float, source: str
                   ) -> list[Keyframe]:
    """Bike-relative keyframes -> stitched keyframes that follow the bike's forward over [t0, t1]."""
    rel = CameraPath(space="stitched", source=source, keyframes=keyframes, smoothing_s=0.0)
    times = sorted({*np.arange(t0, t1, BAKE_STEP_S).round(4).tolist(), round(t1, 4), *(k.t for k in keyframes)})
    times = [t for t in times if keyframes[0].t <= t] or [keyframes[0].t]
    poses = poses_for(rel, times)
    fwd = _forward(heading, np.array(times))
    return [Keyframe(t=t, yaw=round(wrap_yaw(p.yaw + f), 3), pitch=p.pitch, fov=p.fov, roll=p.roll, ease="linear")
            for t, p, f in zip(times, poses, fwd)]


@dataclass(frozen=True)
class RiderProblem:
    clip: str
    aspect: str
    mean: float
    peak: float
    peak_t: float  # source seconds
    forward: float  # stitched forward yaw at the peak

    def as_dict(self) -> dict:
        return {"clip": self.clip, "aspect": self.aspect, "mean": round(self.mean, 3), "peak": round(self.peak, 3),
                "peak_t": round(self.peak_t, 2), "forward": round(self.forward, 1)}

    uncertainty: float = 0.0  # degrees the forward estimate may be off at the peak

    def message(self) -> str:
        unsure = (f"; the bike turns fast there, so its forward is only known to +-{self.uncertainty:.0f} degrees: "
                  "keep that moment centred and narrow, or start the clip after it" if self.uncertainty > 15 else "")
        return (f"clip {self.clip}: the rider (arms, knees, torso: the camera sits on the tank, centimetres away) "
                f"fills {self.mean:.0%} of the {self.aspect} frame on average and {self.peak:.0%} at "
                f"{self.peak_t:.2f}s (bike forward there: stitched yaw {self.forward:.0f}{unsure}). Keep the view "
                "within about 15 degrees of bike forward and no steeper than about 20 degrees down (the knees flank "
                "the tank), look higher to the sides, or narrow the fov" + (f"; give overrides[\"{self.aspect}\"] with a narrower fov if only this format shows the "
                         "rider" if self.aspect != "9:16" else ""))


def rider_problems(clip: str, path: CameraPath, t0: float, t1: float, heading: Heading, formats: list[str],
                   cfg: Config) -> list[RiderProblem]:
    times = np.linspace(t0, t1, SAMPLES)
    fwd = heading.forward_at(times)
    unsure = heading.uncertainty_at(times)
    out = []
    for aspect in formats:
        w, h = cfg.output.size(aspect)
        poses = poses_for(path_for(path, aspect), list(times))
        views = [(p.yaw, p.pitch, lens(p.fov, w, h).h_fov, w, h) for p in poses]
        # the average at the estimate; the peak also at forward +- its uncertainty (in a fast turn the estimate
        # may trail the bike)
        mean = float(np.mean([rider_share(*v, float(f)) for v, f in zip(views, fwd)]))
        shares = [rider_share(*v, float(f), float(u)) for v, f, u in zip(views, fwd, unsure)]
        k = int(np.argmax(shares))
        if mean > cfg.camera.rider_mean or shares[k] > cfg.camera.rider_peak:
            out.append(RiderProblem(clip, aspect, mean, shares[k], float(times[k]), float(fwd[k]), float(unsure[k])))
    return out


def fit_formats(clip: str, path: CameraPath, t0: float, t1: float, heading: Heading, formats: list[str],
                cfg: Config) -> CameraPath:
    """Fit each other format that shows the rider: its keyframes (its own overrides, else the shared ones) with the
    smallest change that keeps the rider out: a narrower fov first, then also turned part of the way back towards
    bike forward (a 16:9 diagonal sees past the 9:16 one, onto the arm). A format nothing fixes is left for the
    check to report."""
    overrides = dict(path.overrides)
    for aspect in formats[1:]:
        if not rider_problems(clip, path, t0, t1, heading, [aspect], cfg):
            continue
        base = overrides.get(aspect, path.keyframes)
        fwd = heading.forward_at(np.array([kf.t for kf in base]))
        for pull in TURN_BACK:
            for k in NARROWING:
                kfs = [kf.model_copy(update={
                    "fov": round(max(20.0, kf.fov * k), 2),
                    "yaw": round(wrap_yaw(f + wrap_yaw(kf.yaw - f) * (1 - pull)), 3)}) for kf, f in zip(base, fwd)]
                trial = path.model_copy(update={"overrides": {**overrides, aspect: kfs}})
                if not rider_problems(clip, trial, t0, t1, heading, [aspect], cfg):
                    overrides[aspect] = kfs
                    break
            if aspect in overrides and overrides[aspect] is not base:
                break
    return path.model_copy(update={"overrides": overrides})
