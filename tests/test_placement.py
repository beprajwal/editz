import json

import numpy as np
import pytest

from editz.camera import Pose
from editz.config import PlacementConfig, SafeZone
from editz.placement import Sample, choose, edge_density, overlap, score, spots, subject_boxes
from editz.platforms import safe_rect
from editz.track import SubjectTrack

FRAME = (1080, 1920)
RECT = safe_rect(SafeZone(top=0.14, bottom=0.22, left=0.06, right=0.15), *FRAME)  # x 65..918, y 269..1498
CFG = PlacementConfig()


def lay_fn(w=400.0, h=120.0):
    """A stand-in for ass.layout: a w x h block centred at the position, clamped into the safe rect."""
    def lay(pos, align):
        cx = min(max(pos[0] * FRAME[0], RECT.x0 + w / 2), RECT.x1 - w / 2)
        cy = min(max(pos[1] * FRAME[1], RECT.y0 + h / 2), RECT.y1 - h / 2)
        return (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)
    return lay


def frame_with(top_busy: bool = True, bottom_busy: bool = False, w: int = 270, h: int = 480) -> np.ndarray:
    rng = np.random.default_rng(1)
    img = np.full((h, w, 3), 0.1)
    if top_busy:
        img[: h // 2] = rng.random((h // 2, w, 3))
    if bottom_busy:
        img[h // 2:] = rng.random((h - h // 2, w, 3))
    return img


def test_spots_rows_columns_and_cta():
    s = spots(lay_fn(), RECT, FRAME, "caption", 9, "center")
    assert len(s) == 27 and {x.align for x in s} == {"center", "left", "right"}
    assert min(x.box[1] for x in s) == pytest.approx(RECT.y0) and max(x.box[3] for x in s) == pytest.approx(RECT.y1)
    wide = spots(lay_fn(w=800), RECT, FRAME, "hook", 9, "center")
    assert len(wide) == 9 and {x.align for x in wide} == {"center"}
    cta = spots(lay_fn(), RECT, FRAME, "cta", 9, "center")
    assert [round(c.y * 1920) for c in cta] == [884, 1088]  # the middle and two thirds down the safe area


def test_edge_density_and_overlap():
    assert edge_density(np.full((20, 20, 3), 0.5)) == 0
    assert edge_density(np.random.default_rng(0).random((20, 20, 3))) == 1.0
    assert overlap((0, 0, 10, 10), ((5, 0, 20, 10),)) == 0.5
    assert overlap((0, 0, 10, 10), ((20, 20, 30, 30),)) == 0
    assert overlap((0, 0, 10, 10), ((0, 0, 10, 10), (0, 0, 10, 10))) == 1.0


def test_calm_area_wins():
    samples = [Sample(0.0, frame_with(top_busy=True), ())]
    best = choose(spots(lay_fn(), RECT, FRAME, "hook", 9, "center"), samples, FRAME, CFG, "hook")
    assert best.spot.y > 0.5 and best.parts["edges"] == 0
    samples = [Sample(0.0, frame_with(top_busy=False, bottom_busy=True), ())]
    assert choose(spots(lay_fn(), RECT, FRAME, "hook", 9, "center"), samples, FRAME, CFG, "hook").spot.y < 0.5


def test_subject_is_avoided_even_on_a_calm_frame():
    calm = frame_with(top_busy=False)
    subject = ((0.0, 900.0, 1080.0, 1500.0),)  # covers the lower part of the safe area
    best = choose(spots(lay_fn(), RECT, FRAME, "hook", 9, "center"), [Sample(0.0, calm, subject)], FRAME, CFG, "hook")
    assert best.parts["subject"] == 0 and best.spot.box[3] <= 900


def test_captions_stay_put_unless_clearly_better():
    cands = spots(lay_fn(), RECT, FRAME, "caption", 9, "center")
    flat = [Sample(0.0, frame_with(top_busy=False), ())]
    first = choose(cands, flat, FRAME, CFG, "caption")
    prev = next(c for c in cands if c.key != first.spot.key and c.align == "center")
    kept = choose(cands, flat, FRAME, CFG, "caption", previous=prev)
    assert kept.spot.key == prev.key  # only the small centre tie-break separates them
    moved = choose(cands, flat, FRAME, PlacementConfig(hysteresis=0.0), "caption", previous=prev)
    assert moved.spot.key == first.spot.key
    blocked = [Sample(0.0, frame_with(top_busy=False), (prev.box,))]
    assert choose(cands, blocked, FRAME, CFG, "caption", previous=prev).spot.key != prev.key


def test_contrast_counts():
    grey = [Sample(0.0, np.full((480, 270, 3), 0.47), ())]
    black = [Sample(0.0, np.zeros((480, 270, 3)), ())]
    spot = spots(lay_fn(), RECT, FRAME, "hook", 9, "center")[4]
    assert score(spot, grey, FRAME, CFG).cost > score(spot, black, FRAME, CFG).cost


def _track(samples) -> SubjectTrack:
    return SubjectTrack.model_validate_json(json.dumps({"id": 1, "label": "person", "score": 1.0, "samples": [
        {"t": t, "yaw": y, "pitch": p, "w_deg": 10.0, "h_deg": 20.0, "conf": 0.9} for t, y, p in samples]}))


def test_subject_boxes_follow_the_camera():
    tr = _track([(1.0, 0.0, 0.0), (1.2, 10.0, 0.0)])
    (box,) = subject_boxes([tr], 1.0, Pose(0.0, 0.0, 70.0), FRAME, 5.0)
    assert (box[0] + box[2]) / 2 == pytest.approx(540, abs=1) and (box[1] + box[3]) / 2 == pytest.approx(960, abs=1)
    (mid,) = subject_boxes([tr], 1.1, Pose(0.0, 0.0, 70.0), FRAME, 5.0)  # interpolated: yaw 5, right of centre
    assert (mid[0] + mid[2]) / 2 > 560
    assert subject_boxes([tr], 1.0, Pose(180.0, 0.0, 70.0), FRAME, 5.0) == ()  # behind the camera
    assert subject_boxes([tr], 3.0, Pose(0.0, 0.0, 70.0), FRAME, 5.0) == ()  # no sample near t
