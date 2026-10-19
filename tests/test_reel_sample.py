"""Opt-in: a whole reel from a real Insta360 .insv (local only; the file is never committed).

EDITZ_SAMPLE_INSV=~/Movies/editz/samples/downloaded/VID_20250416_143628_00_005.insv uv run pytest \
    tests/test_reel_sample.py -v
(X5, two 3840x3840 HEVC streams in one file, 611 frames @ 25 fps.)

- test_real_reel_from_ffmpeg_frames: (at the source rate, 25 fps, and converted to 30) stands in for the stitch with ffmpeg (Plan 2b's two-stream dfisheye
  projection), written as a Plan 2a frames entry with three ranges, then reframe -> compose -> export x3.
- test_real_reel_in_three_formats (Plan 5): the same ffmpeg-stitched frames, one edit -> 9:16 + 16:9 + 4:5
  reframed, composed (with captions when libass is there) and exported for every platform of each format.
- test_real_reel_from_mediasdk_frames: the real path, Plan 2a's stitch-frames in the container (also needs
  EDITZ_CONTAINER_TESTS=1 and `editz build-image`); slow: the SDK decodes every frame up to the last one asked.
"""
import os
import subprocess
from pathlib import Path

import pytest
from fontfix import make_font
from media import click_track, needs_ffmpeg
from reelfix import KEY_A, camera_dict, write_reel

from editz.compose import run_compose_all
from editz.config import Config, PathsConfig
from editz.export import run_export
from editz.fonts import add_font
from editz.fsutil import write_json
from editz.probe import SourceProbe, load_probe, run_probe
from editz.project import create_project
from editz.reframe import run_reframe, run_reframe_all
from editz.stitch import StitchJob, StitchParams, run_stitch_jobs
from editz.textpreview import TextError, libass_ffmpeg

INSV = os.environ.get("EDITZ_SAMPLE_INSV")
RANGES = [(25, 75), (150, 200), (275, 325)]  # three 2 s clips at 25 fps
pytestmark = [pytest.mark.needs_video, pytest.mark.skipif(not INSV, reason="set EDITZ_SAMPLE_INSV"), needs_ffmpeg]


def _project(tmp_path: Path):
    src = Path(INSV).expanduser()
    card = tmp_path / "card"
    card.mkdir()
    (card / src.name).symlink_to(src)
    project, _ = create_project(tmp_path / "projects", "real", [card])
    return project, project.manifest.sources[0].id


def _cfg(tmp_path: Path) -> Config:
    return Config(paths=PathsConfig(music_dir=tmp_path / "music", fonts_dir=tmp_path / "fonts",
                                    luts_dir=tmp_path / "luts"))


def _reel(tmp_path: Path, project, sid: str, key: str, fps: int | str = "source", formats: list[str] | None = None) -> dict:
    """Plan three clips on the beat, pan the camera, reframe, compose and export for all three platforms."""
    (tmp_path / "music").mkdir(exist_ok=True)
    click_track(tmp_path / "music" / "click.mp3", seconds=16)
    clips = [{"id": f"c{i}", "source": sid, "stitched": key, "frames": list(r)} for i, r in enumerate(RANGES)]
    plan = {"version": 1, "reel": 1, "fps": fps, "clips": clips, "music": {"track": "click.mp3",
                                                "fade_out_s": 0.5}, "formats": formats or []}
    try:
        libass_ffmpeg(None)
        has_text = True
    except TextError:
        has_text = False
    if has_text:  # synthetic block fonts: the point is placement and libass, not typography
        fonts = tmp_path / "fonts"
        add_font(fonts, make_font(tmp_path / "D.ttf", family="Test Display"), ["bold"], ["display"])
        add_font(fonts, make_font(tmp_path / "B.ttf", family="Test Body", advance=500), ["calm"], ["body"])
        plan["fonts"] = {"display": "Test Display", "body": "Test Body"}
        plan["cues"] = [{"role": "hook", "text": "RIDE ON", "start_s": 0.0, "end_s": 2.0},
                        {"role": "caption", "text": "spring roads", "start_s": 2.0, "end_s": 6.0}]
    pan = {f"c{i}": [{"t": a / 25, "yaw": -30.0 + 40 * i, "pitch": -5.0, "fov": 75.0, "ease": "ease"},
                     {"t": (b - 1) / 25, "yaw": 0.0 + 40 * i, "pitch": 0.0, "fov": 65.0}]
           for i, (a, b) in enumerate(RANGES)}
    write_reel(project, plan, camera_dict(pan, sid=sid, smoothing_s=0.25))
    cfg = _cfg(tmp_path)
    for clips_out in run_reframe_all(project, 1, cfg).values():
        assert [c.frames for c in clips_out] == [50, 50, 50]
    rate = 25 if fps == "source" else fps  # the X5 records 25 fps; "source" keeps it, an integer converts
    for report in run_compose_all(project, 1, cfg, no_text=not has_text).values():
        assert (report["fps"], report["frames"], report["duration_s"], report["beats"]["ok"]) == (
            rate, 6 * rate, 6.0, True)
        assert all(c["inside_safe_zone"] for c in report["captions"])
    result = run_export(project, 1, cfg)
    for name, entry in result["platforms"].items():
        assert entry["checks"]["file"]["fps"]["got"] == f"{rate}/1"
        for which in ("file", "silent"):
            assert all(c["ok"] for c in entry["checks"][which].values()), (name, which, entry["checks"][which])
    return result


def _ffmpeg_frames(tmp_path: Path):
    project, sid = _project(tmp_path)
    probe = load_probe(project)
    probe.sources[sid] = SourceProbe(id=sid, kind="video", ok=True, width=7680, height=3840, fps=25.0,
                                     duration_ms=24440, frame_count=611, inputs=sorted(project.source(sid).files))
    write_json(project.probe_path, probe.model_dump(mode="json"))
    entry = project.root / "stitched" / KEY_A
    (entry / "frames").mkdir(parents=True)
    for a, b in RANGES:  # Plan 2b's projection of the two lens streams, frames named by source index like the SDK
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(Path(INSV).expanduser()), "-filter_complex",
                        f"[0:v:0][0:v:1]hstack,v360=input=dfisheye:output=e:ih_fov=193:iv_fov=193:w=1920:h=960,"
                        f"trim=start_frame={a}:end_frame={b}", "-q:v", "3", "-start_number", str(a),
                        str(entry / "frames" / "%d.jpg")], check=True)
    indices = [i for a, b in RANGES for i in range(a, b)]
    params = StitchParams(output_width=1920, output_height=960)
    write_json(entry / "job.json", {"job": {"source": sid, "frame_ranges": [list(r) for r in RANGES],
                                            "params": params.model_dump(mode="json")}, "key": KEY_A})
    write_json(entry / "result.json", {"ok": True, "kind": "frames", "key": KEY_A, "source": sid,
                                       "frame_range": [RANGES[0][0], RANGES[-1][1]],
                                       "frame_ranges": [list(r) for r in RANGES], "frames": len(indices),
                                       "files": [f"{i}.jpg" for i in indices],
                                       "frame_map": [{"file": f"{i}.jpg", "frame": i} for i in indices]})
    return project, sid


@pytest.mark.parametrize("fps", ["source", 30])
def test_real_reel_from_ffmpeg_frames(tmp_path: Path, fps):
    project, sid = _ffmpeg_frames(tmp_path)
    _reel(tmp_path, project, sid, KEY_A, fps)


def test_real_reel_in_three_formats(tmp_path: Path):
    """One edit of the real clip -> 9:16 + 16:9 + 4:5 at full size, every platform of each format.
    EDITZ_SAMPLE_OUT=<folder> keeps the exports there to look at (never inside the repo)."""
    import shutil
    project, sid = _ffmpeg_frames(tmp_path)
    result = _reel(tmp_path, project, sid, KEY_A, formats=["16:9", "4:5"])
    assert result["outputs"] == {"9:16": ["reels", "shorts", "tiktok"], "16:9": ["youtube"], "4:5": ["feed"]}
    sizes = {k: e["checks"]["file"]["size"]["got"] for k, e in result["platforms"].items()}
    assert sizes == {"reels": "1080x1920", "shorts": "1080x1920", "tiktok": "1080x1920", "youtube": "1920x1080",
                     "feed": "1080x1350"}
    keep = os.environ.get("EDITZ_SAMPLE_OUT")
    if keep:
        out = Path(keep).expanduser()
        out.mkdir(parents=True, exist_ok=True)
        for k, e in result["platforms"].items():
            shutil.copy(Path(result["dir"]) / e["file"], out / e["file"])


@pytest.mark.container
@pytest.mark.skipif(os.environ.get("EDITZ_CONTAINER_TESTS") != "1", reason="set EDITZ_CONTAINER_TESTS=1")
def test_real_reel_from_mediasdk_frames(tmp_path: Path):
    project, sid = _project(tmp_path)
    cfg = _cfg(tmp_path)
    run_probe(project, cfg.sdk)
    job = StitchJob(source=sid, frame_ranges=RANGES, params=StitchParams(output_width=1920, output_height=960))
    (result,) = run_stitch_jobs(project, cfg.sdk, [job])
    assert result["frames"] == 150 and [m["frame"] for m in result["frame_map"]][:2] == [25, 26]
    _reel(tmp_path, project, sid, result["key"])


@pytest.mark.container
@pytest.mark.skipif(os.environ.get("EDITZ_CONTAINER_TESTS") != "1", reason="set EDITZ_CONTAINER_TESTS=1")
def test_coordinate_contract_a_tracked_subject_stays_framed(tmp_path: Path):
    """Plan 2b's contract, end to end on the real clip: stitch a short range (FlowState on), track the subject on the
    stitched frames, steer a camera path along the primary track's yaw/pitch, reframe, then find the subject in the
    reframed 9:16 frames with the same detector: it must stay near the middle of the frame.

    Needs `uv sync --extra vision`; the weights come from the real repo's models/ folder.
    """
    pytest.importorskip("ultralytics")
    import numpy as np

    from editz.config import OutputConfig, ReframeConfig
    from editz.track import run_track, stitched_input
    from editz.vision import YoloDetector

    a, b = 150, 200
    project, sid = _project(tmp_path)
    models = Path(__file__).resolve().parent.parent / "models"
    cfg = Config(paths=PathsConfig(music_dir=tmp_path / "music", fonts_dir=tmp_path / "fonts",
                                   luts_dir=tmp_path / "luts", models_dir=models),
                 output=OutputConfig(sizes={"9:16": "540x960"}), reframe=ReframeConfig(preset="ultrafast"))
    run_probe(project, cfg.sdk)
    (result,) = run_stitch_jobs(project, cfg.sdk, [StitchJob(source=sid, frame_ranges=[(a, b)],
                                                               params=StitchParams(output_width=1920,
                                                                                   output_height=960))])
    assert result["frames"] == b - a
    track_file, track_path = run_track(project, stitched_input(project, result["key"]), cfg)
    assert track_file.space == "stitched" and track_file.stabilization["flowstate"] is True
    # The file's `primary` can be the rider wearing the camera (a 100-degree-wide box filling the view: centred by
    # construction), so pick the best-scoring subject that is a real object in the scene (under 75 degrees).
    cands = [t for t in track_file.tracks if len(t.samples) >= 5 and
             max(max(s.w_deg, s.h_deg) for s in t.samples) <= 75.0]
    assert cands, "no subject of a usable size was tracked in the range"
    primary = max(cands, key=lambda t: (t.label == "person", t.score))  # a person: what the detector finds best

    music = tmp_path / "music"
    music.mkdir()
    click_track(music / "click.mp3", seconds=16)
    rel_track = str(track_path.relative_to(project.root))
    detector = YoloDetector(models / cfg.track.model, cfg.track.conf, 640)

    def reframed_offsets(reel: int, yaw_shift: float) -> list[float]:
        """Reframe following the subject (optionally with the camera turned away by yaw_shift) and measure where
        the same kind of object lands horizontally, as a fraction of the frame width from the centre."""
        keys = [{"t": s.t, "yaw": ((s.yaw + yaw_shift + 180.0) % 360.0) - 180.0,
                 "pitch": max(-60.0, min(60.0, s.pitch)), "fov": 70.0} for s in primary.samples]
        plan = {"version": 1, "reel": reel, "clips": [{"id": "c0", "source": sid, "stitched": result["key"],
                                                         "frames": [a, b]}], "music": {"track": "click.mp3"}}
        camera = camera_dict({"c0": keys}, sid=sid, smoothing_s=0.2, stabilization=track_file.stabilization,
                             track=rel_track)
        camera["reel"] = reel
        write_reel(project, plan, camera, reel=reel)
        (clip,) = run_reframe(project, reel, cfg)
        assert clip.frames == b - a
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(clip.file), "-f", "rawvideo", "-pix_fmt", "bgr24",
                              "-"], capture_output=True, check=True).stdout
        frames = np.frombuffer(raw, np.uint8).reshape(-1, 960, 540, 3)
        out = []
        for s in primary.samples:
            k = round(s.t * clip.fps) - a
            if 0 <= k < len(frames):
                rows = [r for r in detector([frames[k]])[0] if detector.names[int(r[5])] == primary.label]
                if rows:
                    big = max(rows, key=lambda r: r[2] * r[3])
                    out.append(float(big[0]) / 540 - 0.5)
        return out

    following = reframed_offsets(1, 0.0)
    away = reframed_offsets(2, 35.0)  # negative control: a camera turned 35 degrees off must NOT find it centred
    print(f"coordinate contract: subject {primary.label} #{primary.id} (yaw {primary.samples[0].yaw:.1f}, pitch "
          f"{primary.samples[0].pitch:.1f}, {len(primary.samples)} samples); following: found in {len(following)}, "
          f"offsets {[round(o, 3) for o in following]}; turned 35 degrees: found in {len(away)}, "
          f"offsets {[round(o, 3) for o in away]}")
    assert len(following) >= 0.7 * len(primary.samples), "the subject was lost in the reframed frames"
    inside = [abs(o) <= 0.15 for o in following]  # the central 30% of the width
    assert sum(inside) >= 0.8 * len(following) and abs(float(np.median(following))) <= 0.1, following
    # the measurement can tell the difference: turned away, the subject is rarely in the central band
    assert sum(abs(o) <= 0.15 for o in away) < 0.5 * len(following), away
