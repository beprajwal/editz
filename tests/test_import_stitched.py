from pathlib import Path

import pytest

from editz.ffprobe import VideoInfo
from editz.fsutil import read_json, write_json
from editz.import_stitched import import_stitched
from editz.probe import ProbeFile, SourceProbe
from editz.project import create_project
from editz.stitch import StitchError, StitchJob, resolve_job

VIDEO = "VID_20261012_101500_00_007.insv"
SID = "VID_20261012_101500_007"
EQUI = VideoInfo(codec="h264", width=3840, height=1920, fps=29.97, duration_s=2.0)


def _project(tmp_path: Path):
    (tmp_path / "card").mkdir()
    (tmp_path / "card" / VIDEO).write_bytes(b"0123456789")
    project, _ = create_project(tmp_path / "projects", "trip", [tmp_path / "card"])
    probe = ProbeFile(sources={SID: SourceProbe(id=SID, kind="video", ok=True, fps=30.0, duration_ms=10000,
                                                frame_count=300, inputs=[VIDEO])})
    write_json(project.probe_path, probe.model_dump(mode="json"))
    return project


def _mp4(tmp_path: Path, name: str = "studio.mp4") -> Path:
    p = tmp_path / "exports" / name
    p.parent.mkdir(exist_ok=True)
    p.write_bytes(b"mp4")
    return p


def test_import_without_job_goes_to_imported(tmp_path: Path):
    project = _project(tmp_path)
    (r,) = import_stitched(project, [_mp4(tmp_path)], probe=lambda p: EQUI)
    dest = project.stitched_dir / "imported" / "studio.mp4"
    assert dest.read_bytes() == b"mp4"
    assert read_json(project.stitched_dir / "imported" / "studio.json")["video"]["width"] == 3840
    assert r["path"] == str(dest)


def test_import_with_job_fills_cache_entry(tmp_path: Path):
    project = _project(tmp_path)
    job = StitchJob(source=SID, in_s=1, out_s=3)
    (r,) = import_stitched(project, [_mp4(tmp_path)], jobs=[job], probe=lambda p: EQUI)
    _, frames, key = resolve_job(project, ProbeFile.model_validate(read_json(project.probe_path)), job)
    assert r["key"] == key and r["frame_range"] == [30, 90]
    assert (project.stitched_dir / key / "clip.mp4").is_file()
    meta = read_json(project.stitched_dir / key / "result.json")
    assert meta["ok"] is True and meta["imported"] is True


def test_import_rejects_non_equirect(tmp_path: Path):
    project = _project(tmp_path)
    flat = VideoInfo(codec="h264", width=1080, height=1920)
    with pytest.raises(StitchError, match="not equirectangular"):
        import_stitched(project, [_mp4(tmp_path)], probe=lambda p: flat)


def test_import_job_count_must_match(tmp_path: Path):
    project = _project(tmp_path)
    with pytest.raises(StitchError, match="one video per job"):
        import_stitched(project, [_mp4(tmp_path)], jobs=[], probe=lambda p: EQUI)


def test_import_refuses_overwrite_without_force(tmp_path: Path):
    project = _project(tmp_path)
    mp4 = _mp4(tmp_path)
    import_stitched(project, [mp4], probe=lambda p: EQUI)
    with pytest.raises(StitchError, match="--force"):
        import_stitched(project, [mp4], probe=lambda p: EQUI)
    import_stitched(project, [mp4], force=True, probe=lambda p: EQUI)


def test_import_rejects_wrong_extension(tmp_path: Path):
    project = _project(tmp_path)
    with pytest.raises(StitchError, match="mp4"):
        import_stitched(project, [_mp4(tmp_path, "x.avi")], probe=lambda p: EQUI)
