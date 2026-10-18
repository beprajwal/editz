"""Dynamic caption placement: score candidate spots inside the safe area over a cue's frames, pick one.

Candidates: the cue's text block laid out (editz.ass.layout, largest footprint: the box style) at `rows`
heights inside the safe area, centred, plus left- and right-aligned columns when the block is narrow. A CTA
only gets the centre and the lower middle (the spec's default spots for it).

Each spot's cost, over frames sampled from the textless graded video during the cue (lower is better):
  w_subject  x  share of the box covered by a tracked subject (worst frame), mapped into the 9:16 frame
                through the clip's camera path (editz.camera.frame_point)
+ w_edges    x  edge density behind the box (mean luma gradient, 0.1 per pixel counts as fully busy)
+ w_contrast x  (1 - min(contrast ratio, 7) / 7) for plain (unboxed) text, judged on the worst background
+ w_centre   x  distance from the frame's middle (a gentle tie-break)
The hook takes its best spot. A caption keeps the previous caption's spot unless a spot is better by more
than `hysteresis` (or the old spot now covers a subject), so captions don't jump around.
"""
import math
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from editz.camera import Pose, frame_point
from editz.config import PlacementConfig
from editz.contrast import pick
from editz.platforms import SafeRect
from editz.track import SubjectTrack
from editz.views import wrap_yaw

Box = tuple[float, float, float, float]  # x0, y0, x1, y1 in output pixels
LUMA = np.array([0.2126, 0.7152, 0.0722])
BUSY_GRADIENT = 0.1  # mean |gradient| (0..1 luma per pixel) that counts as fully busy


@dataclass(frozen=True)
class Sample:
    """One sampled frame of the reel: RGB 0..1 at analysis size, and subject boxes in output pixels."""

    t: float
    rgb: np.ndarray
    subjects: tuple[Box, ...]


@dataclass(frozen=True)
class Spot:
    x: float  # centre of the block, fraction of the frame width
    y: float  # centre, fraction of the frame height
    align: str
    box: Box

    @property
    def key(self) -> tuple[float, float, str]:
        return round(self.x, 4), round(self.y, 4), self.align


@dataclass(frozen=True)
class Scored:
    spot: Spot
    cost: float
    parts: dict


def spots(lay: Callable[[tuple[float, float], str], Box], rect: SafeRect, frame: tuple[int, int], role: str,
          rows: int, align: str) -> list[Spot]:
    """Candidate spots. lay((x, y) fractions, align) -> the laid-out box there (ass.layout clamps into rect)."""
    w, h = frame
    probe = lay((0.5, 0.5), "center")
    half_h = (probe[3] - probe[1]) / 2
    lo, hi = rect.y0 + half_h, rect.y1 - half_h
    if role == "cta":
        ys = [(rect.y0 + rect.y1) / 2, rect.y0 + rect.height * 2 / 3]
    else:
        ys = [lo + (hi - lo) * i / (rows - 1) for i in range(rows)] if hi > lo else [(rect.y0 + rect.y1) / 2]
    cols = [(0.5, align)]
    if probe[2] - probe[0] <= 0.6 * rect.width and role != "cta":
        cols = [(0.5, "center"), (0.0, "left"), (1.0, "right")]
    out, seen = [], set()
    for cy in ys:
        for fx, al in cols:
            box = lay((fx, cy / h), al)
            spot = Spot(((box[0] + box[2]) / 2) / w, ((box[1] + box[3]) / 2) / h, al, box)
            if spot.key not in seen:
                seen.add(spot.key)
                out.append(spot)
    return out


def crop_region(rgb: np.ndarray, box: Box, scale: float) -> np.ndarray:
    hh, ww = rgb.shape[:2]
    x0, y0 = max(0, int(box[0] * scale)), max(0, int(box[1] * scale))
    x1, y1 = min(ww, max(x0 + 1, math.ceil(box[2] * scale))), min(hh, max(y0 + 1, math.ceil(box[3] * scale)))
    return rgb[y0:y1, x0:x1]


def edge_density(region: np.ndarray) -> float:
    luma = region @ LUMA
    gx = np.abs(np.diff(luma, axis=1)).mean() if luma.shape[1] > 1 else 0.0
    gy = np.abs(np.diff(luma, axis=0)).mean() if luma.shape[0] > 1 else 0.0
    return min(1.0, float(gx + gy) / BUSY_GRADIENT)


def overlap(box: Box, others: tuple[Box, ...]) -> float:
    """Share of `box` covered by the other boxes (summed, capped at 1)."""
    area = max(1e-9, (box[2] - box[0]) * (box[3] - box[1]))
    covered = 0.0
    for o in others:
        iw = min(box[2], o[2]) - max(box[0], o[0])
        ih = min(box[3], o[3]) - max(box[1], o[1])
        if iw > 0 and ih > 0:
            covered += iw * ih
    return min(1.0, covered / area)


def score(spot: Spot, samples: list[Sample], frame: tuple[int, int], cfg: PlacementConfig,
          min_contrast: float = 4.5) -> Scored:
    if not samples:
        raise ValueError("placement needs at least one sampled frame")
    scale = samples[0].rgb.shape[1] / frame[0]
    regions = [crop_region(s.rgb, spot.box, scale) for s in samples]
    edges = float(np.mean([edge_density(r) for r in regions]))
    ratio = pick(np.concatenate([r.reshape(-1, 3) for r in regions]), min_contrast, box=False).contrast_ratio
    subject = max(overlap(spot.box, s.subjects) for s in samples)
    centre = abs(spot.y - 0.5)
    parts = {"subject": round(subject, 4), "edges": round(edges, 4), "contrast_ratio": round(ratio, 3),
             "centre": round(centre, 4)}
    cost = (cfg.w_subject * subject + cfg.w_edges * edges + cfg.w_contrast * (1 - min(ratio, 7.0) / 7.0)
            + cfg.w_centre * centre)
    return Scored(spot, round(cost, 6), parts)


def choose(candidates: list[Spot], samples: list[Sample], frame: tuple[int, int], cfg: PlacementConfig,
           role: str, previous: Spot | None = None, min_contrast: float = 4.5) -> Scored:
    """The best spot; a caption stays on the previous caption's spot unless another is clearly better."""
    scored = [score(s, samples, frame, cfg, min_contrast) for s in candidates]
    best = min(scored, key=lambda s: s.cost)  # min keeps the first of equal costs: deterministic
    if role == "caption" and previous is not None:
        same = next((s for s in scored if s.spot.key == previous.key), None)
        if same is not None and same.parts["subject"] == 0 and same.cost <= best.cost + cfg.hysteresis:
            return same
    return best


def _interp(samples, t: float, max_gap: float):
    """(yaw, pitch, w, h) of a track at source time t, linearly between samples no more than max_gap apart."""
    times = [s.t for s in samples]
    i = int(np.searchsorted(times, t))
    if i < len(samples) and abs(samples[i].t - t) < 1e-6:
        s = samples[i]
        return s.yaw, s.pitch, s.w_deg, s.h_deg
    if i == 0 or i == len(samples) or samples[i].t - samples[i - 1].t > max_gap:
        near = min(samples, key=lambda s: abs(s.t - t))
        if abs(near.t - t) <= max_gap / 2:
            return near.yaw, near.pitch, near.w_deg, near.h_deg
        return None
    a, b = samples[i - 1], samples[i]
    u = (t - a.t) / (b.t - a.t)
    yaw = a.yaw + wrap_yaw(b.yaw - a.yaw) * u
    return (wrap_yaw(yaw), a.pitch + (b.pitch - a.pitch) * u, a.w_deg + (b.w_deg - a.w_deg) * u,
            a.h_deg + (b.h_deg - a.h_deg) * u)


def subject_boxes(tracks: list[SubjectTrack], t_src: float, pose: Pose, frame: tuple[int, int],
                  track_fps: float) -> tuple[Box, ...]:
    """Every tracked subject at source time t_src, as a box in the reframed frame (clipped; off-screen dropped)."""
    w, h = frame
    out = []
    for tr in tracks:
        at = _interp(tr.samples, t_src, 1.5 / track_fps)
        if at is None:
            continue
        yaw, pitch, wd, hd = at
        dyaw = wd / 2 / max(0.05, math.cos(math.radians(pitch)))
        pts = [frame_point(pose, w, h, yaw + sx * dyaw, max(-90, min(90, pitch + sy * hd / 2)))
               for sx in (-1, 0, 1) for sy in (-1, 0, 1)]
        pts = [p for p in pts if p is not None]
        if not pts:
            continue
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        box = (max(0.0, min(xs)), max(0.0, min(ys)), min(float(w), max(xs)), min(float(h), max(ys)))
        if box[2] > box[0] and box[3] > box[1]:
            out.append(tuple(round(v, 1) for v in box))
    return tuple(out)
