import json
import subprocess
from pathlib import Path

import pytest
from fontfix import make_font
from media import SID, needs_ffmpeg

from editz.captions import CaptionError, build_captions, load_tracks, sample_times, subject_lookup
from editz.config import Config, PlacementConfig, SafeZone
from editz.edit import CameraFile, ClipPlan, ReelPlan
from editz.fonts import add_font
from editz.platforms import safe_rect
from editz.timeline import reel_timeline

FRAME = (216, 384)
ZONE = SafeZone(top=0.14, bottom=0.22, left=0.06, right=0.15)
RECT = safe_rect(ZONE, *FRAME)
CFG = Config(placement=PlacementConfig(analysis_width=108))


@pytest.fixture
def fonts(tmp_path: Path) -> Path:
    root = tmp_path / "fonts"
    add_font(root, make_font(tmp_path / "D.ttf", family="Test Display", advance=600), ["bold"], ["display"])
    add_font(root, make_font(tmp_path / "B.ttf", family="Test Body", advance=500), ["calm"], ["body"])
    return root


def busy_top_video(path: Path, seconds: int = 3) -> Path:
    """Top half testsrc2 (busy), bottom half flat black: calm text belongs at the bottom."""
    w, h = FRAME
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s={w}x{h // 2}:r=30:d={seconds}",
                    "-f", "lavfi", "-i", f"color=c=black:s={w}x{h // 2}:r=30:d={seconds}",
                    "-filter_complex", "[0][1]vstack,format=yuv420p", "-c:v", "libx264", "-preset", "ultrafast",
                    str(path)], check=True)
    return path


def plan(cues: list[dict], **over) -> ReelPlan:
    data = {"version": 1, "clips": [{"id": "a", "source": SID, "in_s": 0.0, "out_s": 3.0}], "cues": cues,
            "music": {"track": "x"}, "fonts": {"display": "Test Display", "body": "Test Body"}}
    data.update(over)
    return ReelPlan.model_validate_json(json.dumps(data))


CUES = [{"role": "hook", "text": "WAIT FOR IT", "start_s": 0.0, "end_s": 1.0},
        {"role": "caption", "text": "first", "start_s": 1.0, "end_s": 2.0},
        {"role": "caption", "text": "second", "start_s": 2.0, "end_s": 3.0},
        {"role": "cta", "text": "Follow", "start_s": 2.5, "end_s": 3.0, "position": "top"}]


def _build(p, fonts, video, **kw):
    return build_captions(p, CFG, fonts, video, "v" * 16, 3.0, RECT, FRAME, lambda t: (), **kw)


def test_sample_times():
    assert sample_times(0.0, 1.0, PlacementConfig()) == [0.167, 0.5, 0.833]
    assert len(sample_times(0.0, 20.0, PlacementConfig())) == 12


@needs_ffmpeg
def test_auto_places_text_on_the_calm_half_and_writes_back(tmp_path: Path, fonts):
    video = busy_top_video(tmp_path / "v.mp4")
    caps = _build(plan(CUES), fonts, video)
    hook, first, second, cta = caps.items
    assert hook["mode"] == "auto" and hook["y"] > 0.5 and hook["parts"]["edges"] < 0.05
    assert first["y"] > 0.5 and (second["x"], second["y"], second["align"]) == (first["x"], first["y"], first["align"])
    assert cta["mode"] == "top" and cta["cost"] is None and cta["y"] < 0.5
    assert all(i["inside_safe_zone"] and not i["overflow"] for i in caps.items)
    assert hook["style"] == "outline-heavy" and hook["contrast"]["text"] == "#FFFFFF"  # white on the black half
    assert sorted(caps.placed) == [0, 1, 2]  # the three auto cues
    assert "Style: hook0,Test Display," in caps.ass and r"\fscx70" in caps.ass  # hook's pop animation
    assert "Style: caption1,Test Body," in caps.ass and r"\fad(240,0)" in caps.ass
    assert len(caps.fonts) == 2


@needs_ffmpeg
def test_written_back_spots_are_reused_until_replaced(tmp_path: Path, fonts):
    video = busy_top_video(tmp_path / "v.mp4")
    p = plan(CUES)
    first = _build(p, fonts, video)
    for i, pl in first.placed.items():
        p.cues[i].placed = pl
    again = _build(p, fonts, video)
    assert again.placed == {} and [i["reused"] for i in again.items] == [True, True, True, False]
    assert [(i["x"], i["y"]) for i in again.items] == [(i["x"], i["y"]) for i in first.items]
    changed = _build(p, fonts, video, track_shas={"a": "0" * 16})  # a subject track file changed
    assert sorted(changed.placed) == [0, 1, 2]
    redo = _build(p, fonts, video, replace=True)
    assert sorted(redo.placed) == [0, 1, 2]
    moved = build_captions(p, CFG, fonts, video, "w" * 16, 3.0, RECT, FRAME, lambda t: ())  # the video changed
    assert sorted(moved.placed) == [0, 1, 2]


@needs_ffmpeg
def test_mode_override_and_subjects(tmp_path: Path, fonts):
    video = busy_top_video(tmp_path / "v.mp4")
    caps = _build(plan(CUES[:1]), fonts, video, mode="middle")
    assert caps.items[0]["mode"] == "middle" and caps.placed == {}
    blocked = (0.0, 192.0, 216.0, 240.0)  # a subject over the upper part of the calm half
    small = plan(CUES[:1], styles={"hook": {"font": "display", "size": 96}})  # the pre-#55 size: fits under it
    caps = build_captions(small, CFG, fonts, video, "v" * 16, 3.0, RECT, FRAME, lambda t: (blocked,))
    assert caps.items[0]["subject_overlap"] == 0 and caps.items[0]["box"][1] >= 240


@needs_ffmpeg
def test_caption_errors(tmp_path: Path, fonts):
    video = busy_top_video(tmp_path / "v.mp4")
    with pytest.raises(CaptionError, match="after the reel ends"):
        _build(plan([{"role": "hook", "text": "x", "start_s": 3.5, "end_s": 4.0}]), fonts, video)
    with pytest.raises(CaptionError, match="at least 14 px"):
        _build(plan(CUES[:1], styles={"hook": {"font": "display", "size": 10}}), fonts, video)
    with pytest.raises(CaptionError, match="no font family 'Nope'"):
        _build(plan(CUES[:1], fonts={"display": "Nope", "body": "Test Body"}), fonts, video)
    assert _build(plan([]), fonts, video).items == []


def _camera(track: str | None) -> CameraFile:
    path = {"space": "stitched", "source": SID, "keyframes": [{"t": 0.0, "yaw": 0.0, "pitch": 0.0, "fov": 70.0}],
            "smoothing_s": 0.0}
    if track:
        path["track"] = track
    return CameraFile.model_validate_json(json.dumps({"version": 1, "clips": {"a": path}}))


def test_tracks_must_be_stitched_and_lookup_maps_them(tmp_path: Path):
    from editz.reel import ClipInput
    from editz.project import Project
    project = Project(tmp_path, None)  # only .root is used here
    folder = tmp_path / "tracks" / SID
    folder.mkdir(parents=True)
    track = {"version": 2, "space": "stitched", "input": "k", "input_fingerprint": "k", "stabilization": {},
             "source": SID, "from_s": 0.0, "to_s": 3.0, "fps": 5.0, "model": "fake", "views": [], "primary": 1,
             "tracks": [{"id": 1, "label": "person", "score": 1.0, "samples": [
                 {"t": t / 5, "yaw": 0.0, "pitch": 0.0, "w_deg": 10.0, "h_deg": 30.0, "conf": 0.9}
                 for t in range(15)]}]}
    (folder / "s.json").write_text(json.dumps(track))
    (folder / "p.json").write_text(json.dumps({**track, "space": "proxy"}))
    with pytest.raises(CaptionError, match="proxy-space track"):
        load_tracks(project, _camera(f"tracks/{SID}/p.json").clips["a"])
    camera = _camera(f"tracks/{SID}/s.json")
    clip = ClipPlan.model_validate_json(json.dumps({"id": "a", "source": SID, "frames": [0, 30]}))
    inp = ClipInput(clip, "k", "frames", 10.0, 0, 30, tuple(Path(f"{i}.jpg") for i in range(30)), None, 0, {}, "s")
    timings = reel_timeline([(clip, 10.0, 0, 30)], 30, "none", "blend")
    at = subject_lookup(project, camera, [inp], timings, (1080, 1920))
    (box,) = at(1.0)
    assert (box[0] + box[2]) / 2 == pytest.approx(540, abs=1) and box[3] - box[1] > 300
    assert at(5.0) == ()
    assert subject_lookup(project, _camera(None), [inp], timings, (1080, 1920))(1.0) == ()


def test_the_cameras_own_rider_and_vehicle_are_not_subjects_to_avoid(tmp_path: Path):
    """Issue #58: on a bike-mounted 360 camera the rider and the bike are tracked as ~95-degree boxes, which project
    over the whole frame (sky included): 10 false 'covers the subject' issues. Such ego tracks are not caption
    obstacles unless the Cameraman names them in `subjects`; normal subjects still are."""
    from editz.captions import is_ego
    from editz.project import Project
    from editz.reel import ClipInput
    from editz.track import SubjectTrack
    project = Project(tmp_path, None)
    folder = tmp_path / "tracks" / SID
    folder.mkdir(parents=True)

    def samples(yaw, pitch, w, h):
        return [{"t": t / 5, "yaw": yaw, "pitch": pitch, "w_deg": w, "h_deg": h, "conf": 0.8} for t in range(15)]

    track = {"version": 2, "space": "stitched", "input": "k", "input_fingerprint": "k", "stabilization": {},
             "source": SID, "from_s": 0.0, "to_s": 3.0, "fps": 5.0, "model": "fake", "views": [], "primary": 8,
             "tracks": [{"id": 8, "label": "motorcycle", "score": 1.0, "samples": samples(0.0, -11.0, 98.0, 88.0)},
                        {"id": 2, "label": "person", "score": 1.0, "samples": samples(5.0, 0.0, 8.0, 20.0)}]}
    (folder / "s.json").write_text(json.dumps(track))
    assert is_ego(SubjectTrack.model_validate(track["tracks"][0]))
    assert not is_ego(SubjectTrack.model_validate(track["tracks"][1]))
    clip = ClipPlan.model_validate_json(json.dumps({"id": "a", "source": SID, "frames": [0, 30]}))
    inp = ClipInput(clip, "k", "frames", 10.0, 0, 30, tuple(Path(f"{i}.jpg") for i in range(30)), None, 0, {}, "s")
    timings = reel_timeline([(clip, 10.0, 0, 30)], 30, "none", "blend")
    camera = _camera(f"tracks/{SID}/s.json")
    (box,) = subject_lookup(project, camera, [inp], timings, (1080, 1920))(1.0)  # only the person
    assert box[2] - box[0] < 300
    sky_caption = (300.0, 350.0, 780.0, 450.0)
    from editz.placement import overlap
    assert overlap(sky_caption, (box,)) == 0.0
    camera.clips["a"].subjects = [8]  # named on purpose (a look-back at the rider): an obstacle again
    assert len(subject_lookup(project, camera, [inp], timings, (1080, 1920))(1.0)) == 1
    assert subject_lookup(project, camera, [inp], timings, (1080, 1920))(1.0)[0][2] - 0 > 900


@needs_ffmpeg
def test_cues_on_screen_together_do_not_overlap(tmp_path: Path, fonts):
    video = busy_top_video(tmp_path / "v.mp4")
    cues = [{"role": "caption", "text": "first", "start_s": 0.0, "end_s": 2.0},
            {"role": "caption", "text": "second", "start_s": 1.0, "end_s": 3.0},
            {"role": "caption", "text": "third", "start_s": 2.5, "end_s": 3.0}]
    caps = _build(plan(cues), fonts, video)
    first, second, third = caps.items
    assert first["cue_overlap"] == 0.0 and second["cue_overlap"] == 0 and third["cue_overlap"] == 0
    def disjoint(a, b):
        return a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1]
    assert disjoint(first["box"], second["box"]) and disjoint(second["box"], third["box"])
    # and without the obstacle rule they would have shared the calm spot: the first two sit apart only because of it
    assert (first["x"], first["y"]) != (second["x"], second["y"])
    p = plan(cues)
    for i, pl in caps.placed.items():
        p.cues[i].placed = pl
    assert _build(p, fonts, video).placed == {}  # the obstacles are part of the basis, and they haven't changed
    p.cues[0].text = "first, but now a much longer line of text that wraps"
    assert 1 in _build(p, fonts, video).placed  # the cue it must avoid changed: placed again
