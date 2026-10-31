import json
import subprocess
from pathlib import Path

import numpy as np
import pytest
from fontfix import make_font
from media import SID, click_track, equirect_clip, needs_ffmpeg
from reelfix import KEY_A, camera_dict, frames_entry, plan_dict, project_with_probe, write_reel

from editz import generations
from editz.audio import loudness
from editz.compose import ComposeError, clip_graph, load_draft, rate_filter, run_compose, video_graph
from editz.config import Config, OutputConfig, PathsConfig, PlacementConfig, ReframeConfig
from editz.edit import ClipPlan, load_plan
from editz.ffprobe import probe_file
from editz.fonts import add_font
from editz.library import bake_look
from editz.looks import Colour, Eq, Look
from editz.mediainfo import count_frames
from editz.raster import run_bytes
from editz.reframe import run_reframe
from editz.textpreview import FFMPEG_FULL, has_ass_filter
from editz.timeline import reel_timeline

KF = [{"t": 0.0, "yaw": 0.0, "pitch": 0.0, "fov": 80.0}]
FILTERS = b" T.C ass               V->V       Render ASS subtitles onto input video using the libass library.\n"


def cfg_for(tmp_path: Path, **kw) -> Config:
    return Config(paths=PathsConfig(music_dir=tmp_path / "music", luts_dir=tmp_path / "luts",
                                    fonts_dir=tmp_path / "fonts"),
                  output=OutputConfig(sizes={"9:16": "216x384"}),
                  reframe=ReframeConfig(interp="line", preset="ultrafast"),
                  placement=PlacementConfig(analysis_width=108), **kw)


def test_graphs():
    a = ClipPlan.model_validate_json(json.dumps({"id": "a", "source": SID, "frames": [0, 20]}))
    b = ClipPlan.model_validate_json(json.dumps({"id": "b", "source": SID, "frames": [40, 60],
                                                 "speed": [{"from_s": 4.0, "to_s": 5.0, "speed": 0.5}]}))
    ta, tb = reel_timeline([(a, 10.0, 0, 20), (b, 10.0, 40, 60)], 30, "none", "blend")
    assert clip_graph(0, ta) == ("[0:v]trim=start_frame=0:end_frame=20,setpts=(PTS-STARTPTS)/1,fps=30[q0_0];"
                                 "[q0_0]trim=end_frame=60,tpad=stop_mode=clone:stop=60,trim=end_frame=60,"
                                 "setpts=N/(30*TB)[c0]")
    assert clip_graph(1, tb).startswith("[1:v]split=2[p1_0][p1_1];[p1_0]trim=start_frame=0:end_frame=10,"
                                        "setpts=(PTS-STARTPTS)/0.5,framerate=fps=30[q1_0];")
    assert "[q1_0][q1_1]concat=n=2:v=1:a=0,trim=end_frame=90," in clip_graph(1, tb)
    assert video_graph([ta, tb], "lut3d=file=/l/x.cube").endswith(
        "[c0][c1]concat=n=2:v=1:a=0,lut3d=file=/l/x.cube,format=yuv420p[v]")
    assert video_graph([ta], "").endswith(";[c0]format=yuv420p[v]")
    assert rate_filter("mci", 30).startswith("minterpolate=fps=30:mi_mode=mci")


def reel(tmp_path: Path, clips: list[dict], cfg: Config, **plan_over) -> tuple:
    project = project_with_probe(tmp_path, fps=10.0, duration_s=12.0)
    frames_entry(project, KEY_A, equirect_clip(tmp_path / "eq.mp4"), [(0, 120)])
    (tmp_path / "music").mkdir(exist_ok=True)
    track = click_track(tmp_path / "music" / "click.mp3", bpm=120, seconds=16)
    plan = plan_dict(clips, **{"fps": 30, **plan_over})  # 10 fps footage -> 30 fps draft (the conversion option)
    plan["music"]["track"] = "click.mp3"
    write_reel(project, plan, camera_dict({c["id"]: KF for c in clips}))
    run_reframe(project, 1, cfg)
    return project, track


CLIPS = [{"id": "a", "source": SID, "frames": [0, 20]},
         {"id": "b", "source": SID, "frames": [40, 60], "speed": [{"from_s": 4.0, "to_s": 5.0, "speed": 0.5}]}]


@needs_ffmpeg
def test_compose_draft_frames_cuts_and_loudness(tmp_path: Path):
    cfg = cfg_for(tmp_path)
    project, _ = reel(tmp_path, CLIPS, cfg)
    report = run_compose(project, 1, cfg)
    draft = Path(report["draft"])
    assert (report["frames"], report["duration_s"], report["text"]) == (150, 5.0, "none")
    assert [c["frames"] for c in report["clips"]] == [60, 90]
    assert report["beats"]["ok"] and report["beats"]["cuts"][0]["t"] == 2.0
    assert abs(report["beats"]["cuts"][0]["off_frames"]) <= 1
    assert count_frames(draft) == 150
    info = probe_file(draft)
    assert (info.width, info.height, info.fps) == (216, 384, 30.0)
    assert info.duration_s == pytest.approx(5.0, abs=0.05)
    assert loudness(draft)["lufs"] == pytest.approx(-14.0, abs=1.0) == report["music"]["draft_lufs"]
    assert report["fits"] == {"reels": True, "shorts": True, "tiktok": True}
    assert load_draft(project, 1)[0] == draft.parent


@needs_ffmpeg
def test_compose_keeps_the_source_frame_rate_by_default(tmp_path: Path):
    cfg = cfg_for(tmp_path)
    project, _ = reel(tmp_path, CLIPS, cfg, fps="source")  # the footage here is 10 fps (an X5 clip is 25)
    report = run_compose(project, 1, cfg, allow_off_beat=True)
    assert report["fps"] == 10 and report["frames"] == 20 + (10 + 20) and report["duration_s"] == 5.0
    assert probe_file(Path(report["draft"])).fps == 10.0 and count_frames(Path(report["draft"])) == 50


@needs_ffmpeg
def test_compose_reuses_and_refuses_off_beat_cuts(tmp_path: Path):
    cfg = cfg_for(tmp_path)
    project, track = reel(tmp_path, CLIPS, cfg)
    first = run_compose(project, 1, cfg)
    calls = []
    again = run_compose(project, 1, cfg, run=lambda c, t, i=None: calls.append(c) or run_bytes(c, t, i))
    assert again["cached"] and calls == [] and again["draft"] == first["draft"]
    plan = json.loads((project.root / "reels/1/plan.json").read_text())
    plan["clips"][0]["frames"] = [0, 21]  # 2.1 s: ~3 frames past the beat at 2.0 s
    (project.root / "reels/1/plan.json").write_text(json.dumps(plan))
    plan_cam = json.loads((project.root / "reels/1/camera.json").read_text())
    run_reframe(project, 1, cfg)
    with pytest.raises(ComposeError, match=r"cuts off the beat grid of click.mp3 .*: 2\.1s \(\+(2\.\d+|3\.0+) frames\)"):
        run_compose(project, 1, cfg)
    assert run_compose(project, 1, cfg, allow_off_beat=True)["beats"]["ok"] is False
    assert plan_cam["clips"]["a"]["keyframes"] == KF


@needs_ffmpeg
def test_compose_needs_a_fresh_reframe(tmp_path: Path):
    cfg = cfg_for(tmp_path)
    project, _ = reel(tmp_path, CLIPS, cfg)
    cam = json.loads((project.root / "reels/1/camera.json").read_text())
    cam["clips"]["b"]["keyframes"][0]["yaw"] = 45.0
    (project.root / "reels/1/camera.json").write_text(json.dumps(cam))
    with pytest.raises(ComposeError, match="clip b changed since it was reframed"):
        run_compose(project, 1, cfg)


def _mean_luma(path: Path) -> float:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-frames:v", "1", "-vf", "format=gray",
                          "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    return float(np.frombuffer(raw, np.uint8).mean())


def _set_look(project, name):
    path = project.root / "reels/1/plan.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "look": name}))


@needs_ffmpeg
def test_compose_applies_the_look(tmp_path: Path):
    cfg = cfg_for(tmp_path)
    bake_look(tmp_path / "luts", Look(name="dark", colour=Colour(eq=Eq(brightness=-0.3))), 1.0)
    project, _ = reel(tmp_path, [{"id": "a", "source": SID, "frames": [40, 60]}], cfg)  # the testsrc2 shot
    plain = run_compose(project, 1, cfg)
    plain_luma = _mean_luma(Path(plain["draft"]))
    _set_look(project, "dark")
    graded = run_compose(project, 1, cfg)
    assert graded["look"] == "dark" and graded["fingerprint"] != plain["fingerprint"]
    assert _mean_luma(Path(graded["draft"])) < plain_luma - 20
    _set_look(project, "nope")
    with pytest.raises(ComposeError, match="no look 'nope'"):
        run_compose(project, 1, cfg)


def _fonts(tmp_path: Path) -> None:
    root = tmp_path / "fonts"
    add_font(root, make_font(tmp_path / "D.ttf", family="Test Display", advance=600), ["bold"], ["display"])
    add_font(root, make_font(tmp_path / "B.ttf", family="Test Body", advance=500), ["calm"], ["body"])


TEXT = {"cues": [{"role": "hook", "text": "WATCH THIS", "start_s": 0.0, "end_s": 2.0},
                 {"role": "caption", "text": "slow it down", "start_s": 2.0, "end_s": 5.0}],
        "fonts": {"display": "Test Display", "body": "Test Body"}}


def fake_libass(cmd, timeout, stdin=None):
    """Pretend /opt/libass/ffmpeg has libass: run the real ffmpeg with the ass filter swapped for `null`."""
    if cmd[0] != "/opt/libass/ffmpeg":
        return run_bytes(cmd, timeout, stdin)
    if "-filters" in cmd:
        return 0, FILTERS, ""
    cmd = ["ffmpeg", *cmd[1:]]
    if "-vf" in cmd:
        i = cmd.index("-vf") + 1
        assert cmd[i].startswith("ass=filename=") and ":fontsdir=" in cmd[i]
        cmd[i] = "null"
    return run_bytes(cmd, timeout, stdin)


@needs_ffmpeg
def test_compose_places_text_and_writes_it_back(tmp_path: Path):
    _fonts(tmp_path)
    cfg = cfg_for(tmp_path).model_copy(update={"text": cfg_for(tmp_path).text.model_copy(
        update={"ffmpeg": Path("/opt/libass/ffmpeg")})})
    project, _ = reel(tmp_path, CLIPS, cfg, **TEXT)
    report = run_compose(project, 1, cfg, run=fake_libass)
    assert report["text"] == "rendered" and report["renderer"] == "/opt/libass/ffmpeg"
    hook, cap = report["captions"]
    assert hook["mode"] == cap["mode"] == "auto" and hook["inside_safe_zone"] and cap["inside_safe_zone"]
    ass_text = (Path(report["draft"]).parent / "text.ass").read_text()
    assert "PlayResX: 216" in ass_text and "Style: hook0,Test Display," in ass_text
    plan = load_plan(project.root / "reels/1/plan.json")
    assert plan.cues[0].placed is not None and plan.cues[0].placed.x == pytest.approx(hook["x"], abs=1e-3)
    again = run_compose(project, 1, cfg, run=fake_libass)
    assert again["cached"]  # the write-back doesn't count as a change
    redo = run_compose(project, 1, cfg, replace_text=True, run=fake_libass)
    assert not redo.get("cached") and [c["reused"] for c in redo["captions"]] == [False, False]
    top = run_compose(project, 1, cfg, mode="top", run=fake_libass)
    assert [c["mode"] for c in top["captions"]] == ["top", "top"]


@needs_ffmpeg
def test_write_back_keeps_edits_made_while_composing(tmp_path: Path):
    _fonts(tmp_path)
    cfg = cfg_for(tmp_path).model_copy(update={"text": cfg_for(tmp_path).text.model_copy(
        update={"ffmpeg": Path("/opt/libass/ffmpeg")})})
    project, _ = reel(tmp_path, CLIPS, cfg, **TEXT)
    path = project.root / "reels/1/plan.json"
    edited = []

    def run(cmd, timeout, stdin=None):
        if not edited and cmd[0] == "/opt/libass/ffmpeg" and "-vf" in cmd:  # while the draft renders
            plan = json.loads(path.read_text())
            plan["notes"] = "edited meanwhile"
            plan["cues"][1]["text"] = "a different caption"  # this cue is no longer the one that was placed
            path.write_text(json.dumps(plan))
            edited.append(1)
        return fake_libass(cmd, timeout, stdin)

    run_compose(project, 1, cfg, run=run)
    plan = load_plan(path)
    assert edited and plan.notes == "edited meanwhile" and plan.cues[1].text == "a different caption"
    assert plan.cues[0].placed is not None and plan.cues[1].placed is None


@needs_ffmpeg
def test_compose_without_libass_says_how(tmp_path: Path):
    _fonts(tmp_path)
    cfg = cfg_for(tmp_path).model_copy(update={"text": cfg_for(tmp_path).text.model_copy(
        update={"ffmpeg": Path("/nowhere/ffmpeg")})})
    project, _ = reel(tmp_path, CLIPS, cfg, **TEXT)
    with pytest.raises(ComposeError, match="libass.*--no-text"):
        run_compose(project, 1, cfg)
    report = run_compose(project, 1, cfg, no_text=True)
    assert report["text"] == "skipped" and report["captions"] == []


def _libass() -> str | None:
    for c in (str(FFMPEG_FULL), "ffmpeg"):
        if (Path(c).is_file() or c == "ffmpeg") and has_ass_filter(c):
            return c
    return None


@pytest.mark.libass
@pytest.mark.skipif(_libass() is None, reason="no ffmpeg with libass (brew install ffmpeg-full)")
def test_libass_draws_the_text_inside_the_safe_zone(tmp_path: Path):
    _fonts(tmp_path)
    cfg = cfg_for(tmp_path)
    project, _ = reel(tmp_path, CLIPS, cfg, **TEXT)
    report = run_compose(project, 1, cfg)
    gen = Path(report["draft"]).parent
    x0, y0, x1, y1 = report["safe_rect"]

    def frame(path: Path, t: float) -> np.ndarray:
        raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t}", "-i", str(path), "-frames:v", "1",
                              "-vf", "format=gray", "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
        return np.frombuffer(raw, np.uint8).reshape(384, 216).astype(float)

    diff = np.abs(frame(gen / "draft.mp4", 1.0) - frame(gen / "video.mp4", 1.0))  # the hook, after its pop
    changed = diff > 40
    assert changed.sum() > 50  # text was drawn
    outside = changed.copy()
    outside[y0:y1, x0:x1] = False
    assert outside.sum() == 0  # and only inside the safe zone
    bx0, by0, bx1, by1 = (int(v) for v in report["captions"][0]["box"])
    inside_box = changed[max(0, by0 - 2):by1 + 2, max(0, bx0 - 2):bx1 + 2].sum()
    assert inside_box >= 0.95 * changed.sum()  # where the layout said it would be


@needs_ffmpeg
def test_too_short_reels_are_refused(tmp_path: Path):
    cfg = cfg_for(tmp_path)
    project, _ = reel(tmp_path, [{"id": "a", "source": SID, "frames": [0, 3]}], cfg)  # 0.3 s at 10 fps
    with pytest.raises(ComposeError, match="reel too short: 0.30 s"):
        run_compose(project, 1, cfg)


@needs_ffmpeg
def test_a_draft_off_the_loudness_target_fails_clearly(tmp_path: Path, monkeypatch):
    import editz.compose as compose_mod
    cfg = cfg_for(tmp_path)
    project, _ = reel(tmp_path, CLIPS, cfg)
    monkeypatch.setattr(compose_mod, "loudness", lambda p, run=None: {"lufs": -20.3, "true_peak": -3.0})
    with pytest.raises(ComposeError, match=r"measures -20.3 LUFS, more than 1 LU from the target -14"):
        run_compose(project, 1, cfg)
    assert generations.current(project.root / "reels/1/compose") is None  # nothing was published


@needs_ffmpeg
@pytest.mark.parametrize("message, plan_problem", [("the music from 5s for 8s (t.mp3) is silent", True),
                                                   ("ffmpeg failed (exit 1): boom", False)])
def test_only_plan_caused_audio_errors_are_plan_problems(tmp_path: Path, monkeypatch, message, plan_problem):
    import editz.compose as compose_mod
    from editz.audio import AudioError
    from editz.compose import PlanProblem

    def broken(*a, **k):
        raise AudioError(message)

    cfg = cfg_for(tmp_path)
    project, _ = reel(tmp_path, CLIPS, cfg)
    monkeypatch.setattr(compose_mod, "render_bed", broken)
    monkeypatch.setattr(compose_mod, "render_mix", broken)  # clip b's ramp gets an automatic riser
    with pytest.raises(ComposeError) as e:
        run_compose(project, 1, cfg)
    assert isinstance(e.value, PlanProblem) is plan_problem


@needs_ffmpeg
def test_a_changed_subject_track_file_invalidates_the_draft(tmp_path: Path):
    cfg = cfg_for(tmp_path)
    project, _ = reel(tmp_path, CLIPS, cfg)
    cam = json.loads((project.root / "reels/1/camera.json").read_text())
    cam["clips"]["a"]["track"] = f"tracks/{SID}/s.json"
    (project.root / "reels/1/camera.json").write_text(json.dumps(cam))
    (project.root / "tracks" / SID).mkdir(parents=True)
    track = project.root / "tracks" / SID / "s.json"
    track.write_text("{}")
    run_reframe(project, 1, cfg)
    first = run_compose(project, 1, cfg)
    assert run_compose(project, 1, cfg)["cached"]
    track.write_text('{"changed": true}')
    second = run_compose(project, 1, cfg)
    assert not second.get("cached") and second["fingerprint"] != first["fingerprint"]
