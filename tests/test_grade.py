import json
from pathlib import Path

import numpy as np
import pytest
from images import clip, flat, frames, needs_ffmpeg, still

from editz.fsutil import write_json
from editz.grade import (
    AppliedLook, GradeError, cover_filter, flat_view_filter, grade, grade_preview, look_filter, sequence_files,
    stitched_still, thumbnail,
)
from editz.looks import Colour, Eq, Finish, colour_filter
from editz.lut import bake_table, cube_text
from editz.project import create_project
from editz.raster import ffmpeg_argv, image_size, read_rgb, run_ff
from editz.stitch import ColorParams


def _cube(tmp_path: Path, colour: Colour) -> Path:
    path = tmp_path / "look.cube"
    path.write_text(cube_text(bake_table(colour_filter(colour)), "look"))
    return path


def _project_with_entry(tmp_path: Path, kind: str = "frames"):
    card = tmp_path / "card"
    card.mkdir()
    (card / "VID_20261012_101500_00_007.insv").write_bytes(b"x")
    project, _ = create_project(tmp_path / "projects", "trip", [card])
    entry = project.stitched_dir / "abc123"
    if kind == "frames":
        frames(entry / "frames", count=3)
        files = ["frame_1.jpg", "frame_2.jpg", "frame_3.jpg"]
        write_json(entry / "result.json", {"ok": True, "kind": "frames", "key": "abc123", "frames": 3, "files": files,
                                           "frame_map": [{"file": f, "frame": 50 + i} for i, f in enumerate(files)]})
    else:
        entry.mkdir(parents=True)
        clip(entry / "clip.mp4")
        write_json(entry / "result.json", {"ok": True, "kind": "video", "key": "abc123", "file": "clip.mp4"})
    return project


def test_filters():
    assert flat_view_filter(10, -5, 90, 640, 360) == "v360=e:flat:yaw=10:pitch=-5:h_fov=90:v_fov=58.7155:w=640:h=360"
    assert cover_filter(1080, 1920) == ("scale=1080:1920:force_original_aspect_ratio=increase:flags=lanczos,"
                                        "crop=1080:1920")
    look = AppliedLook("warm", Path("/l/warm.cube"), Finish(grain=8), seed=3)
    assert look_filter(look) == "lut3d=file=/l/warm.cube,format=yuv444p,noise=c0s=8:c0f=t+u:all_seed=3"
    assert look_filter(None) == ""


@needs_ffmpeg
def test_stitched_still_frames(tmp_path: Path):
    project = _project_with_entry(tmp_path)
    path, seek = stitched_still(project, "abc123")
    assert (path.name, seek) == ("frame_1.jpg", None)
    assert stitched_still(project, "abc123", frame=52)[0].name == "frame_3.jpg"
    with pytest.raises(GradeError, match="no source frame 7 \\(have 50..52\\)"):
        stitched_still(project, "abc123", frame=7)
    with pytest.raises(GradeError, match="--frame"):
        stitched_still(project, "abc123", at=1.0)
    with pytest.raises(GradeError, match="no complete stitched entry"):
        stitched_still(project, "nope")


@needs_ffmpeg
def test_stitched_still_imported_clip(tmp_path: Path):
    path, seek = stitched_still(_project_with_entry(tmp_path, "video"), "abc123", at=0.5)
    assert (path.name, seek) == ("clip.mp4", 0.5)


@needs_ffmpeg
def test_grade_preview_look_matches_grade(tmp_path: Path):
    """preview == final: the preview of a still is exactly what grade writes for that still."""
    src = still(tmp_path / "s.png")
    look = AppliedLook("punchy", _cube(tmp_path, Colour(eq=Eq(contrast=1.3))), Finish(grain=10, vignette=0.4), seed=5)
    report = grade_preview(src, tmp_path / "p.png", look=look)
    assert report["look"] == "punchy" and report["base_approximation"] is False and "note" not in report
    grade(src, tmp_path / "g.png", look)
    a, b = read_rgb(tmp_path / "p.png", 320, 180), read_rgb(tmp_path / "g.png", 320, 180)
    assert np.array_equal(a, b)
    assert np.abs(a - read_rgb(src, 320, 180)).mean() > 0.02


@needs_ffmpeg
def test_grade_preview_base_view_and_size(tmp_path: Path):
    src = still(tmp_path / "eq.png", width=512, height=256)
    report = grade_preview(src, tmp_path / "v.png", base=ColorParams(exposure=-60), view=(30, 0, 90), size=(90, 160))
    assert report["base_approximation"] is True and "approximation" in report["note"]
    assert image_size(tmp_path / "v.png") == (90, 160)
    grade_preview(src, tmp_path / "c.png", size=(90, 160))
    assert read_rgb(tmp_path / "v.png", 9, 16).mean() < read_rgb(tmp_path / "c.png", 9, 16).mean()


@needs_ffmpeg
def test_thumbnail_on_card_and_reference(tmp_path: Path):
    look = AppliedLook("x", _cube(tmp_path, Colour(eq=Eq(brightness=0.2))), Finish(), seed=1)
    assert image_size(thumbnail(look, tmp_path / "t.png")) == (320, 180)
    ref = flat(tmp_path / "ref.png", "0x404040", 64, 36)
    thumbnail(look, tmp_path / "r.png", reference=ref)
    assert read_rgb(tmp_path / "r.png", 4, 4).mean() > 0.3  # brighter than the 0x40 reference


@needs_ffmpeg
def test_grade_video_is_deterministic(tmp_path: Path):
    src = clip(tmp_path / "in.mp4")
    look = AppliedLook("g", _cube(tmp_path, Colour(eq=Eq(saturation=0.5))), Finish(grain=20), seed=11)
    grade(src, tmp_path / "a.mp4", look)
    grade(src, tmp_path / "b.mp4", look)
    md5 = lambda p: run_ff(ffmpeg_argv("-i", str(p), "-f", "framemd5", "-"))  # noqa: E731
    assert md5(tmp_path / "a.mp4") == md5(tmp_path / "b.mp4")
    other = AppliedLook("g", look.cube, look.finish, seed=12)
    grade(src, tmp_path / "c.mp4", other)
    assert md5(tmp_path / "a.mp4") != md5(tmp_path / "c.mp4")


@needs_ffmpeg
def test_grade_frame_sequence(tmp_path: Path):
    project = _project_with_entry(tmp_path)
    entry = project.stitched_dir / "abc123"
    assert [p.name for p in sequence_files(entry)] == ["frame_1.jpg", "frame_2.jpg", "frame_3.jpg"]
    look = AppliedLook("g", _cube(tmp_path, Colour()), Finish(), seed=1)
    report = grade(entry, tmp_path / "seq.mp4", look, fps=10)
    assert report["frames"] == 3
    probe = run_ff(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries",
                    "stream=nb_read_frames,width,height", "-of", "json", str(tmp_path / "seq.mp4")])
    stream = json.loads(probe)["streams"][0]
    assert (stream["width"], stream["height"], stream["nb_read_frames"]) == (128, 64, "3")


def test_grade_rejects_bad_targets(tmp_path: Path):
    look = AppliedLook("g", Path("/x.cube"), Finish(), seed=1)
    (tmp_path / "frames").mkdir()
    with pytest.raises(GradeError, match="must be .mp4"):
        grade(tmp_path / "in.mp4", tmp_path / "out.gif", look)
    with pytest.raises(GradeError, match="grades to a video"):
        grade(tmp_path / "frames", tmp_path / "out.png", look)
    with pytest.raises(GradeError, match="no image frames"):
        grade(tmp_path / "frames", tmp_path / "out.mp4", look)
    with pytest.raises(GradeError, match="not an image"):
        grade(tmp_path / "notes.txt", tmp_path / "out.mp4", look)


@needs_ffmpeg
def test_grade_video_is_tagged_bt709(tmp_path: Path):
    src = clip(tmp_path / "in.mp4")
    look = AppliedLook("g", _cube(tmp_path, Colour()), Finish(), seed=1)
    grade(src, tmp_path / "o.mp4", look)
    probe = run_ff(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                    "stream=color_space,color_primaries,color_transfer", "-of", "json", str(tmp_path / "o.mp4")])
    stream = json.loads(probe)["streams"][0]
    assert (stream["color_space"], stream["color_primaries"], stream["color_transfer"]) == ("bt709",) * 3
    head = (tmp_path / "o.mp4").read_bytes()[:64]
    assert b"ftyp" in head and b"moov" in (tmp_path / "o.mp4").read_bytes()[:4096]  # +faststart
