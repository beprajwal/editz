import json

import pytest

from editz.agents.cuts import SourceInfo, check_reel, snap_plan
from editz.beats import BeatInfo
from editz.config import AgentsConfig, Config
from editz.edit import ReelPlan

# 120 BPM: beats every 0.5 s from 0.25, bars (downbeats) every 2 s, phrases every 8 s.
INFO = BeatInfo(sha256="0" * 64, duration_s=40.0, bpm=120.0, beats=[0.25 + 0.5 * k for k in range(80)],
                downbeats=[0.25 + 2 * k for k in range(20)], phrases=[0.25 + 8 * k for k in range(5)], drops=[16.25],
                energy=[0.5] * 400, energy_mean=0.5)
SOURCES = {"S1": SourceInfo(25.0, 25 * 60)}  # 60 s at 25 fps: output frames (30 fps) don't divide evenly
CFG = Config(agents=AgentsConfig(length_tolerance_s=2.0))


def plan(clips, start=0.27, cues=None) -> ReelPlan:
    return ReelPlan.model_validate_json(json.dumps({"version": 1,
        "clips": [{"id": f"c{i}", "source": "S1", "in_s": a, "out_s": b, **extra}
                  for i, (a, b, *rest) in enumerate(clips) for extra in [rest[0] if rest else {}]],
        "cues": cues if cues is not None else [{"role": "hook", "text": "GO", "start_s": 0, "end_s": 1.5}],
        "fps": 30, "music": {"track": "t", "start_s": start}, "fonts": {"display": "A", "body": "B"}}))


def test_snaps_start_and_cuts_onto_the_grid():
    p, errors = snap_plan(plan([(1.0, 3.07), (10.0, 11.93), (20.0, 23.9)]), INFO, SOURCES, CFG)
    assert errors == [] and p.music.start_s == 0.25
    rc = check_reel(p, INFO, SOURCES, CFG, 8.0, 180)
    assert rc.cuts_ok and all(abs(o) <= 1 for o in rc.cut_offsets)
    assert rc.length_s == pytest.approx(8.0, abs=1 / 30)  # the end lands on the phrase boundary at 8.25
    assert p.clips[0].in_s == 1.0 and p.clips[0].out_s * 25 == round(p.clips[0].out_s * 25)  # whole frames


def test_speed_segments_follow_the_new_out_point():
    p, errors = snap_plan(plan([(1.0, 3.0), (10.0, 12.2, {"speed": [{"from_s": 11.0, "to_s": 12.2, "speed": 0.5}]})]),
                          INFO, SOURCES, CFG)
    assert errors == []
    seg = p.clips[1].speed[0]
    assert seg.to_s <= p.clips[1].out_s and seg.speed == 0.5
    assert check_reel(p, INFO, SOURCES, CFG, 6.0, 180).cuts_ok


def test_what_snapping_cannot_fix():
    _, errors = snap_plan(plan([(1.0, 3.25)], start=1.0), INFO, SOURCES, CFG)
    assert any("music.start_s 1 is not on a downbeat" in e for e in errors)
    _, errors = snap_plan(plan([(59.7, 60.0)]), INFO, SOURCES, CFG)  # the beat it needs is past the source's end
    assert errors == ["clip c0: no out point within 0.35s puts its cut on the beat at reel 0.00s (source has 60.00s)"]
    _, errors = snap_plan(plan([(1.0, 2.2), (3.0, 4.0)]), INFO, SOURCES, Config(agents=AgentsConfig(max_snap_s=0.1)))
    assert errors == ["clip c0: ends at reel 1.20s, more than 0.1s from any beat; make it a whole number of beats",
                      "clip c1: ends at reel 2.20s, more than 0.1s from any beat; make it a whole number of beats"]
    _, errors = snap_plan(plan([(1.0, 3.0)]).model_copy(update={"clips": [
        plan([(1.0, 3.0)]).clips[0].model_copy(update={"source": "S9"})]}), INFO, SOURCES, CFG)
    assert errors == ["clip c0: unknown source 'S9'"]


def test_reel_checks():
    p, _ = snap_plan(plan([(1.0, 3.0), (5.0, 7.0)], cues=[{"role": "hook", "text": "GO", "start_s": 0.5,
                                                           "end_s": 3.0}]), INFO, SOURCES, CFG)
    rc = check_reel(p, INFO, SOURCES, CFG, 30.0, 3.5)
    assert not rc.hook_ok and not rc.length_ok and not rc.fits_cap and rc.cuts_ok and not rc.ok


def test_source_frame_rate_plans_snap_too():
    """Plan 2d: fps "source" keeps the footage's own rate (25 here); snapping uses the same exact rate."""
    p = plan([(1.0, 3.07), (10.0, 11.93)]).model_copy(update={"fps": "source"})
    snapped, errors = snap_plan(p, INFO, SOURCES, CFG)
    assert errors == [] and check_reel(snapped, INFO, SOURCES, CFG, 6.0, 180).cuts_ok
