import json
from pathlib import Path

import pytest

from editz.config import SdkConfig
from editz.fsutil import read_json, write_json
from editz.probe import ProbeFile, SourceProbe
from editz.project import create_project
from editz.stitch import StitchError, StitchJob, StitchParams, run_stitch_jobs

VIDEO = "VID_20261012_101500_00_007.insv"
SID = "VID_20261012_101500_007"


def _project(tmp_path: Path, probed: bool = True):
    (tmp_path / "card").mkdir()
    (tmp_path / "card" / VIDEO).write_bytes(b"0123456789")
    project, _ = create_project(tmp_path / "projects", "trip", [tmp_path / "card"])
    if probed:
        probe = ProbeFile(sources={SID: SourceProbe(id=SID, kind="video", ok=True, width=7680, height=3840,
                                                    fps=30.0, duration_ms=10000, frame_count=300,
                                                    inputs=[VIDEO])})
        write_json(project.probe_path, probe.model_dump(mode="json"))
    return project


class FakeStream:
    """Pretends to be ins-stitch-frames: reads the shim job via the host path, writes N frames."""

    def __init__(self, project, frames_written=None, code=0, final=None, ranges=False):
        self.project, self.frames_written, self.code, self.final = project, frames_written, code, final
        self.ranges = ranges
        self.cmds: list[list[str]] = []

    def __call__(self, cmd, on_line):
        self.cmds.append(cmd)
        host = lambda g: self.project.root / Path(g).relative_to("/project")  # noqa: E731
        shim_job = read_json(host(cmd[-1]))
        out = host(shim_job["output_dir"])
        start, end = shim_job["frame_ranges"][0]
        if self.ranges:
            wanted = [f for s, e in shim_job["frame_ranges"] for f in range(s, e)]
            n = len(wanted)
            for f in wanted:
                (out / f"{f}.jpg").write_bytes(b"jpg")
        else:
            n = self.frames_written if self.frames_written is not None else end - start
            for i in range(n):
                (out / f"{start + i}.jpg").write_bytes(b"jpg")
        on_line("[1/6] Fetching image")
        on_line(json.dumps({"progress": 50}))
        on_line(json.dumps(self.final or {"ok": True, "frames": n, "features": {"flowstate": "on"}, "seconds": 1.5}))
        return self.code


def test_stitch_writes_cache_and_result(tmp_path: Path):
    project = _project(tmp_path)
    fake = FakeStream(project)
    progress = []
    (result,) = run_stitch_jobs(project, SdkConfig(), [StitchJob(source=SID, in_s=1.0, out_s=2.0)], stream=fake,
                                on_progress=lambda k, p: progress.append(p))
    key = result["key"]
    assert (result["ok"], result["frames"], result["frame_range"]) == (True, 30, [30, 60])
    assert result["features"] == {"flowstate": "on"}
    assert progress == [50]
    cache = project.stitched_dir / key
    assert sorted(p.name for p in cache.iterdir()) == ["frames", "job.json", "result.json", "shim-job.json"]
    shim_job = read_json(cache / "shim-job.json")
    assert shim_job["inputs"] == [f"/src/0/{VIDEO}"]
    assert shim_job["output_dir"] == f"/project/stitched/{key}/frames"
    cmd = fake.cmds[0]
    assert cmd[-3:] == ["ins-stitch-frames", "--job", f"/project/stitched/{key}/shim-job.json"]


def test_stitch_cache_hit_skips_container(tmp_path: Path):
    project = _project(tmp_path)
    job = StitchJob(source=SID, in_s=1.0, out_s=2.0)
    run_stitch_jobs(project, SdkConfig(), [job], stream=FakeStream(project))
    fake = FakeStream(project)
    (result,) = run_stitch_jobs(project, SdkConfig(), [job], stream=fake)
    assert result["cached"] is True and fake.cmds == []
    run_stitch_jobs(project, SdkConfig(), [job], force=True, stream=fake)
    assert len(fake.cmds) == 1


def test_stitch_different_params_different_cache(tmp_path: Path):
    project = _project(tmp_path)
    a = run_stitch_jobs(project, SdkConfig(), [StitchJob(source=SID, in_s=1, out_s=2)], stream=FakeStream(project))
    b = run_stitch_jobs(project, SdkConfig(), [StitchJob(source=SID, in_s=1, out_s=2,
                        params=StitchParams(stitch_type="template"))], stream=FakeStream(project))
    assert a[0]["key"] != b[0]["key"]


def test_stitch_requires_probe(tmp_path: Path):
    project = _project(tmp_path, probed=False)
    with pytest.raises(StitchError, match="editz probe"):
        run_stitch_jobs(project, SdkConfig(), [StitchJob(source=SID, in_s=1, out_s=2)], stream=FakeStream(project))


def test_stitch_shim_error_is_reported_and_not_cached(tmp_path: Path):
    project = _project(tmp_path)
    fake = FakeStream(project, frames_written=0, code=1,
                      final={"ok": False, "error": "E_CREATE_OFFSCREEN", "message": "no GL"})
    with pytest.raises(StitchError, match="E_CREATE_OFFSCREEN: no GL"):
        run_stitch_jobs(project, SdkConfig(), [StitchJob(source=SID, in_s=1, out_s=2)], stream=fake)
    assert not list(project.stitched_dir.glob("*/result.json"))


def test_stitch_oom_hint(tmp_path: Path):
    project = _project(tmp_path)

    def killed(cmd, on_line):
        return 137

    with pytest.raises(StitchError, match="memory"):
        run_stitch_jobs(project, SdkConfig(), [StitchJob(source=SID, in_s=1, out_s=2)], stream=killed)


def test_stitch_frame_count_mismatch_fails(tmp_path: Path):
    project = _project(tmp_path)
    with pytest.raises(StitchError, match="expected 30 frames, found 29"):
        run_stitch_jobs(project, SdkConfig(), [StitchJob(source=SID, in_s=1, out_s=2)],
                        stream=FakeStream(project, frames_written=29))


def test_stitch_disjoint_ranges_record_frame_map(tmp_path: Path):
    project = _project(tmp_path)
    job = StitchJob(source=SID, frame_ranges=[(50, 54), (100, 102)])
    (result,) = run_stitch_jobs(project, SdkConfig(), [job], stream=FakeStream(project, ranges=True))
    assert result["frames"] == 6 and result["mapping"] == "by-name"
    assert [m["frame"] for m in result["frame_map"]] == [50, 51, 52, 53, 100, 101]
    assert result["files"] == [m["file"] for m in result["frame_map"]]
    assert result["frame_ranges"] == [[50, 54], [100, 102]]


def test_stitch_range_past_clip_is_an_error(tmp_path: Path):
    project = _project(tmp_path)
    with pytest.raises(StitchError, match="past the clip"):
        run_stitch_jobs(project, SdkConfig(), [StitchJob(source=SID, frame_ranges=[(290, 301)])],
                        stream=FakeStream(project))


def test_stitch_unexpected_file_names_are_rejected(tmp_path: Path):
    project = _project(tmp_path)

    def stream(cmd, on_line):
        shim = read_json(project.root / Path(cmd[-1]).relative_to("/project"))
        out = project.root / Path(shim["output_dir"]).relative_to("/project")
        for i in range(30):
            (out / f"{9000 + i}.jpg").write_bytes(b"j")
        on_line(json.dumps({"ok": True}))
        return 0

    with pytest.raises(StitchError, match="not the requested frames"):
        run_stitch_jobs(project, SdkConfig(), [StitchJob(source=SID, in_s=1, out_s=2)], stream=stream)


def test_stitch_positional_mapping_when_names_have_no_numbers(tmp_path: Path):
    project = _project(tmp_path)

    def stream(cmd, on_line):
        shim = read_json(project.root / Path(cmd[-1]).relative_to("/project"))
        out = project.root / Path(shim["output_dir"]).relative_to("/project")
        for i in range(30):
            (out / f"frame_{i:03d}x.jpg").write_bytes(b"j")
        on_line(json.dumps({"ok": True}))
        return 0

    (r,) = run_stitch_jobs(project, SdkConfig(), [StitchJob(source=SID, in_s=1, out_s=2)], stream=stream)
    assert r["mapping"] == "positional" and r["frame_map"][0] == {"file": "frame_000x.jpg", "frame": 30}


def test_stitch_sdk_flat_output_fails_loudly(tmp_path: Path):
    import shutil
    import subprocess
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not on PATH")
    project = _project(tmp_path)

    def stream(cmd, on_line):
        shim_job = read_json(project.root / Path(cmd[-1]).relative_to("/project"))
        out = project.root / Path(shim_job["output_dir"]).relative_to("/project")
        for f in range(*shim_job["frame_ranges"][0]):
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "color=c=0x6090c0:s=320x160",
                            "-frames:v", "1", str(out / f"{f}.jpg")], check=True)
        on_line(json.dumps({"ok": True, "frames": 2}))
        return 0

    with pytest.raises(StitchError, match="flat single-colour"):
        run_stitch_jobs(project, SdkConfig(), [StitchJob(source=SID, in_s=1.0, out_s=1.0667)], stream=stream)
