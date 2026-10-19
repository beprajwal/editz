"""Plan 5: compose every output format of one edit, each from its own frames, zones and subjects."""
import json
import shutil
from pathlib import Path

import pytest
from fontfix import make_font
from media import SID, click_track, equirect_clip, needs_ffmpeg
from reelfix import KEY_A, camera_dict, frames_entry, plan_dict, project_with_probe, write_reel

from editz.camera import Pose, frame_point
from editz.captions import subject_lookup
from editz.compose import compose_base, load_draft, run_compose, run_compose_all
from editz.config import Config, OutputConfig, PathsConfig, PlacementConfig, ReframeConfig
from editz.edit import CameraFile, ClipPlan, load_plan
from editz.ffprobe import probe_file
from editz.fonts import add_font
from editz.platforms import safe_rect, safe_zone_for
from editz.project import Project
from editz.reel import ClipInput
from editz.reframe import run_reframe_all
from editz.textpreview import FFMPEG_FULL, has_ass_filter
from editz.timeline import reel_timeline

SIZES = {"9:16": "216x384", "16:9": "384x216", "4:5": "216x270", "1:1": "216x216"}
KF = [{"t": 0.0, "yaw": 0.0, "pitch": 0.0, "fov": 70.0}]
CLIPS = [{"id": "a", "source": SID, "frames": [0, 20]}, {"id": "b", "source": SID, "frames": [40, 60]}]
LONG = ("a long lower third that has to wrap onto several lines in every format, landscape or portrait, "
        "and still stay clear of the platform buttons")
TEXT = {"cues": [{"role": "hook", "text": "WATCH THIS", "start_s": 0.0, "end_s": 2.0},
                 {"role": "caption", "text": LONG, "start_s": 2.0, "end_s": 4.0}],
        "fonts": {"display": "Test Display", "body": "Test Body"}}
TRACK = {"version": 2, "space": "stitched", "input": "k", "input_fingerprint": "k", "stabilization": {},
         "source": SID, "from_s": 0.0, "to_s": 12.0, "fps": 5.0, "model": "fake", "views": [], "primary": 1,
         "tracks": [{"id": 1, "label": "rider", "score": 1.0, "samples": [
             {"t": t / 5, "yaw": 20.0, "pitch": 0.0, "w_deg": 10.0, "h_deg": 30.0, "conf": 0.9} for t in range(60)]},
             {"id": 2, "label": "kite", "score": 1.0, "samples": [
                 {"t": t / 5, "yaw": -5.0, "pitch": 47.0, "w_deg": 4.0, "h_deg": 4.0, "conf": 0.9}
                 for t in range(60)]}]}


def _libass() -> str | None:
    for c in (str(FFMPEG_FULL), "ffmpeg"):
        if shutil.which(c) and has_ass_filter(c):
            return c
    return None


def cfg_for(tmp_path: Path, sizes: dict = SIZES) -> Config:
    return Config(paths=PathsConfig(music_dir=tmp_path / "music", luts_dir=tmp_path / "luts",
                                    fonts_dir=tmp_path / "fonts"),
                  output=OutputConfig(sizes=sizes), reframe=ReframeConfig(interp="line", preset="ultrafast"),
                  placement=PlacementConfig(analysis_width=108))


def reel(tmp_path: Path, formats: list[str], camera: dict | None = None, **plan_over) -> Project:
    project = project_with_probe(tmp_path, fps=10.0, duration_s=12.0)
    frames_entry(project, KEY_A, equirect_clip(tmp_path / "eq.mp4"), [(0, 120)])
    (tmp_path / "music").mkdir(exist_ok=True)
    click_track(tmp_path / "music" / "click.mp3", bpm=120, seconds=16)
    plan = plan_dict(CLIPS, fps=30, formats=formats, **plan_over)
    plan["music"]["track"] = "click.mp3"
    write_reel(project, plan, camera or camera_dict({"a": KF, "b": KF}))
    return project


def test_subject_boxes_are_projected_in_each_formats_own_frame(tmp_path: Path):
    """Caption avoidance in 16:9 uses the 16:9 lens and the 16:9 override, never a stretched 9:16 box."""
    project = Project(tmp_path, None)
    (tmp_path / "tracks" / SID).mkdir(parents=True)
    (tmp_path / "tracks" / SID / "s.json").write_text(json.dumps(TRACK))
    path = {"space": "stitched", "source": SID, "keyframes": KF, "smoothing_s": 0.0, "track": f"tracks/{SID}/s.json",
            "subjects": [1], "overrides": {"16:9": [{"t": 0.0, "yaw": 20.0, "pitch": 0.0, "fov": 70.0}]}}
    camera = CameraFile.model_validate_json(json.dumps({"version": 1, "clips": {"a": path}}))
    clip = ClipPlan.model_validate_json(json.dumps({"id": "a", "source": SID, "frames": [0, 30]}))
    inp = ClipInput(clip, "k", "frames", 10.0, 0, 30, tuple(Path(f"{i}.jpg") for i in range(30)), None, 0, {}, "s")
    timings = reel_timeline([(clip, 10.0, 0, 30)], 30, "none", "blend")
    (portrait,) = subject_lookup(project, camera, [inp], timings, (1080, 1920), aspect="9:16")(1.0)
    (landscape,) = subject_lookup(project, camera, [inp], timings, (1920, 1080), aspect="16:9")(1.0)
    assert (portrait[0] + portrait[2]) / 2 == pytest.approx(frame_point(Pose(0, 0, 70), 1080, 1920, 20, 0)[0], abs=5)
    assert (landscape[0] + landscape[2]) / 2 == pytest.approx(960, abs=5)  # the override looks at the rider
    assert landscape[3] <= 1080 and portrait[3] <= 1920


@needs_ffmpeg
@pytest.mark.libass
@pytest.mark.skipif(_libass() is None, reason="no ffmpeg with libass (brew install ffmpeg-full)")
def test_every_format_gets_its_own_draft_and_caption_layout(tmp_path: Path):
    root = tmp_path / "fonts"
    add_font(root, make_font(tmp_path / "D.ttf", family="Test Display", advance=600), ["bold"], ["display"])
    add_font(root, make_font(tmp_path / "B.ttf", family="Test Body", advance=500), ["calm"], ["body"])
    cfg = cfg_for(tmp_path)
    project = reel(tmp_path, ["16:9", "4:5"], **TEXT)
    run_reframe_all(project, 1, cfg)
    reports = run_compose_all(project, 1, cfg)
    assert list(reports) == ["9:16", "16:9", "4:5"]
    plan = load_plan(project.root / "reels/1/plan.json")
    for aspect, report in reports.items():
        w, h = cfg.output.size(aspect)
        draft = Path(report["draft"])
        assert draft.parent.parent == compose_base(project, 1, aspect) and report["aspect"] == aspect
        info = probe_file(draft)
        assert (info.width, info.height, report["frames"], report["text"]) == (w, h, 120, "rendered")
        rect = safe_rect(safe_zone_for(cfg, report["platforms"], aspect), w, h)
        assert report["safe_rect"] == [rect.x0, rect.y0, rect.x1, rect.y1]
        assert f"PlayResX: {w}\nPlayResY: {h}" in (draft.parent / "text.ass").read_text()
        for item in report["captions"]:  # the long caption wraps, and stays inside this format's safe zone
            x0, y0, x1, y1 = item["box"]
            assert item["inside_safe_zone"] and rect.contains(x0, y0, x1, y1)
        assert len(report["captions"][1]["lines"]) >= 2
        placed = plan.placed_in(plan.cues[1], aspect)
        assert placed is not None and placed.x == pytest.approx(report["captions"][1]["x"], abs=1e-3)
    assert reports["16:9"]["platforms"] == ["youtube"] and reports["4:5"]["platforms"] == ["feed"]
    assert set(plan.cues[0].placements) == {"16:9", "4:5"}
    again = run_compose_all(project, 1, cfg)
    assert all(r.get("cached") for r in again.values())  # write-backs don't count as changes
    assert load_draft(project, 1, "4:5")[1]["fingerprint"] == reports["4:5"]["fingerprint"]


@needs_ffmpeg
def test_adding_or_changing_a_format_leaves_the_others_alone(tmp_path: Path):
    cfg = cfg_for(tmp_path)
    project = reel(tmp_path, [])
    run_reframe_all(project, 1, cfg)
    first = run_compose(project, 1, cfg)
    plan = json.loads((project.root / "reels/1/plan.json").read_text())
    (project.root / "reels/1/plan.json").write_text(json.dumps({**plan, "formats": ["16:9", "4:5"]}))
    run_reframe_all(project, 1, cfg)
    reports = run_compose_all(project, 1, cfg)
    assert reports["9:16"].get("cached") and reports["9:16"]["draft"] == first["draft"]
    assert not reports["16:9"].get("cached") and not reports["4:5"].get("cached")
    resized = cfg_for(tmp_path, {**SIZES, "16:9": "416x234"})
    run_reframe_all(project, 1, resized)
    again = run_compose_all(project, 1, resized)
    assert [bool(r.get("cached")) for r in again.values()] == [True, False, True]
    assert probe_file(Path(again["16:9"]["draft"])).width == 416
    assert again["4:5"]["draft"] == reports["4:5"]["draft"]


@needs_ffmpeg
def test_framing_report_names_subjects_a_format_loses(tmp_path: Path):
    camera = camera_dict({"a": KF, "b": KF}, track=f"tracks/{SID}/s.json")
    project = reel(tmp_path, ["16:9", "4:5"], camera)
    (project.root / "tracks" / SID).mkdir(parents=True)
    (project.root / "tracks" / SID / "s.json").write_text(json.dumps(TRACK))
    cfg = cfg_for(tmp_path)
    run_reframe_all(project, 1, cfg)
    reports = run_compose_all(project, 1, cfg, no_text=True)
    assert reports["9:16"]["framing"] == [] and reports["4:5"]["framing"] == []
    lost = reports["16:9"]["framing"]
    assert {(x["clip"], x["track"], x["label"], x["major"]) for x in lost} == {("a", 2, "kite", True),
                                                                            ("b", 2, "kite", True)}
    assert reports["16:9"]["capped_frames"] == 40 and reports["4:5"]["capped_frames"] == 0


@needs_ffmpeg
def test_resizing_the_main_format_never_changes_another_formats_text(tmp_path: Path):
    """Sizes come from each format's own frame: an explicit style size is px at a 1080 short side. Resizing 9:16
    leaves the 16:9 draft cached, and a forced 16:9 re-render lays the text out exactly as the cached one."""
    from test_compose import fake_libass
    root = tmp_path / "fonts"
    add_font(root, make_font(tmp_path / "D.ttf", family="Test Display", advance=600), ["bold"], ["display"])
    add_font(root, make_font(tmp_path / "B.ttf", family="Test Body", advance=500), ["calm"], ["body"])
    styles = {"caption": {"font": "body", "size": 100}}
    project = reel(tmp_path, ["16:9"], **TEXT, styles=styles)

    def with_libass(cfg):
        return cfg.model_copy(update={"text": cfg.text.model_copy(update={"ffmpeg": Path("/opt/libass/ffmpeg")})})

    cfg = with_libass(cfg_for(tmp_path))
    run_reframe_all(project, 1, cfg)
    first = run_compose_all(project, 1, cfg, run=fake_libass)
    assert first["16:9"]["captions"][1]["requested_size"] == 12  # 100 px at 1080 -> 20 at a 216 short side, x0.6 landscape
    bigger = with_libass(cfg_for(tmp_path, {**SIZES, "9:16": "432x768"}))
    run_reframe_all(project, 1, bigger)
    again = run_compose_all(project, 1, bigger, run=fake_libass)
    assert not again["9:16"].get("cached") and again["9:16"]["captions"][1]["requested_size"] == 40
    assert again["16:9"].get("cached") and again["16:9"]["fingerprint"] == first["16:9"]["fingerprint"]
    forced = run_compose(project, 1, bigger, force=True, run=fake_libass, aspect="16:9")
    assert forced["fingerprint"] == first["16:9"]["fingerprint"]
    assert [(c["size"], c["box"]) for c in forced["captions"]] == [(c["size"], c["box"]) for c in first["16:9"]["captions"]]
