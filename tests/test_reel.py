import json
from pathlib import Path

import pytest
from media import SID, equirect_clip, needs_ffmpeg
from reelfix import KEY_A, KEY_B, camera_dict, frames_entry, plan_dict, project_with_probe, video_entry, write_reel

from editz.edit import CameraFile
from editz.probe import load_probe
from editz.reel import ReelError, check_stabilization, load_reel, reel_dir, resolve_clip, resolve_reel
from editz.stitch import StitchParams

KF = [{"t": 0.0, "yaw": 0.0, "pitch": 0.0}]


def _write(project, clips, paths=None, **cam):
    write_reel(project, plan_dict(clips), camera_dict(paths or {c["id"]: KF for c in clips}, **cam))
    return load_reel(project, 1)


@needs_ffmpeg
def test_resolve_frames_entry_by_key_and_by_search(tmp_path: Path):
    project = project_with_probe(tmp_path)
    frames_entry(project, KEY_A, equirect_clip(tmp_path / "eq.mp4"), [(10, 30), (50, 60)])
    plan, camera = _write(project, [{"id": "a", "source": SID, "in_s": 1.0, "out_s": 2.0},
                                    {"id": "b", "source": SID, "stitched": KEY_A, "frames": [52, 58]}])
    a, b = resolve_reel(project, plan, camera)
    assert (a.key, a.kind, a.f0, a.f1, a.frames, a.fps) == (KEY_A, "frames", 10, 20, 10, 10.0)
    assert a.files[0].name == "10.jpg" and len(a.files) == 10 and b.files[-1].name == "57.jpg"
    assert a.stabilization == {"by": "mediasdk", "stitch_type": "dynamicstitch", "flowstate": True,
                               "direction_lock": False}
    assert len(a.stamp) == 16


@needs_ffmpeg
def test_gaps_ambiguity_and_missing_entries(tmp_path: Path):
    project = project_with_probe(tmp_path)
    clip = equirect_clip(tmp_path / "eq.mp4")
    frames_entry(project, KEY_A, clip, [(10, 30), (50, 60)])
    probe = load_probe(project)
    plan, _ = _write(project, [{"id": "a", "source": SID, "stitched": KEY_A, "frames": [25, 55]}])
    with pytest.raises(ReelError, match="lacks source frames 30-49"):
        resolve_clip(project, plan.clips[0], probe)
    plan, _ = _write(project, [{"id": "a", "source": SID, "in_s": 7.0, "out_s": 8.0}])
    with pytest.raises(ReelError, match="no stitched entry of .* covers frames 70-80"):
        resolve_clip(project, plan.clips[0], probe)
    frames_entry(project, KEY_B, clip, [(10, 20)], params=StitchParams(output_width=480, output_height=240,
                                                                       stitch_type="template"))
    plan, _ = _write(project, [{"id": "a", "source": SID, "in_s": 1.0, "out_s": 1.5}])
    with pytest.raises(ReelError, match=f"several stitched entries .*{KEY_A}, {KEY_B}"):
        resolve_clip(project, plan.clips[0], probe)


@needs_ffmpeg
def test_resolve_imported_clip(tmp_path: Path):
    project = project_with_probe(tmp_path)
    video_entry(project, KEY_A, equirect_clip(tmp_path / "eq.mp4"), (20, 60), 10.0)
    plan, camera = _write(project, [{"id": "a", "source": SID, "in_s": 3.0, "out_s": 4.0}])
    (a,) = resolve_reel(project, plan, camera)
    assert (a.kind, a.video.name, a.video_offset, a.frames) == ("video", "clip.mp4", 10, 10)
    assert a.stabilization["by"] == "import-stitched"
    plan, _ = _write(project, [{"id": "a", "source": SID, "stitched": KEY_A, "in_s": 5.5, "out_s": 6.5}])
    with pytest.raises(ReelError, match="covers frames 20-60, not 55-65"):
        resolve_clip(project, plan.clips[0], load_probe(project))


def test_load_reel_checks_the_pair(tmp_path: Path):
    project = project_with_probe(tmp_path)
    with pytest.raises(ReelError, match="no plan"):
        load_reel(project, 1)
    write_reel(project, plan_dict([{"id": "a", "source": SID, "in_s": 0.0, "out_s": 1.0}]), camera_dict({}))
    with pytest.raises(ReelError, match="no camera path for clip a"):
        load_reel(project, 1)
    write_reel(project, plan_dict([{"id": "a", "source": SID, "in_s": 0.0, "out_s": 1.0}]),
               camera_dict({"a": KF}, sid="VID_20261012_101500_008"))
    with pytest.raises(ReelError, match="is for source VID_20261012_101500_008"):
        load_reel(project, 1)
    write_reel(project, plan_dict([{"id": "a", "source": SID, "in_s": 0.0, "out_s": 1.0}], reel=2),
               camera_dict({"a": KF}))
    with pytest.raises(ReelError, match="says reel 2"):
        load_reel(project, 1)
    with pytest.raises(ReelError, match="reel numbers start at 1"):
        reel_dir(project, 0)


@needs_ffmpeg
def test_stabilization_must_match(tmp_path: Path):
    project = project_with_probe(tmp_path)
    frames_entry(project, KEY_A, equirect_clip(tmp_path / "eq.mp4"), [(10, 30)])
    plan, camera = _write(project, [{"id": "a", "source": SID, "in_s": 1.0, "out_s": 2.0}],
                          stabilization={"by": "mediasdk", "flowstate": False})
    inp = resolve_clip(project, plan.clips[0], load_probe(project))
    with pytest.raises(ReelError, match="flowstate=False .* flowstate=True"):
        check_stabilization("a", camera.clips["a"], inp)
    with pytest.raises(ReelError, match="flowstate=False"):
        resolve_reel(project, plan, camera)
    ok = camera.model_dump(mode="json")
    ok["clips"]["a"]["stabilization"] = {"by": "mediasdk", "flowstate": True, "note": "low-res preview"}
    check_stabilization("a", CameraFile.model_validate_json(json.dumps(ok)).clips["a"], inp)
