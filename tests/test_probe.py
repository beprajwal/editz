import json
from pathlib import Path

import pytest

from editz.config import SdkConfig
from editz.ffprobe import VideoInfo
from editz.probe import ProbeError, frame_count, load_probe, run_probe
from editz.project import create_project

VIDEO = "VID_20261012_101500_00_007.insv"
PHOTO = "IMG_20250709_164528_00_005.insp"


def _project(tmp_path: Path, *names: str):
    (tmp_path / "card").mkdir()
    for n in names:
        (tmp_path / "card" / n).write_bytes(b"x")
    project, _ = create_project(tmp_path / "projects", "trip", [tmp_path / "card"])
    return project


def _video_result(inputs):
    return {"inputs": inputs, "ok": True, "media_type": {"name": "VIDEO_NORMAL", "value": 0}, "width": 7680,
            "height": 3840, "fps": 29.97, "bitrate": 120000000, "duration_ms": 10010, "empty": False}


def _photo_result(inputs):
    return {"inputs": inputs, "ok": True, "media_type": {"name": "VIDEO_NORMAL", "value": 0}, "width": 0,
            "height": 0, "fps": 0.0, "bitrate": 0, "duration_ms": 0, "empty": True}


class FakeCapture:
    def __init__(self, make_results, code=0):
        self.make_results = make_results
        self.code = code
        self.cmds: list[list[str]] = []

    def __call__(self, cmd, timeout):
        self.cmds.append(cmd)
        args = cmd[cmd.index("ins-probe") + 1:]
        results = [self.make_results(a.split(",")) for a in args]
        out = "[1/6] Fetching image\n" + json.dumps({"ok": all(r["ok"] for r in results), "results": results})
        return self.code, out + "\n", "log line\n"


def no_ffprobe(path):
    raise AssertionError("ffprobe should not be called")


def test_frame_count():
    assert frame_count(29.97, 10010) == 300
    assert frame_count(30.0, 1000) == 30
    assert frame_count(0.0, 1000) == 0


def test_probe_video_writes_probe_json(tmp_path: Path):
    project = _project(tmp_path, VIDEO)
    fake = FakeCapture(_video_result)
    probe, probed = run_probe(project, SdkConfig(), capture=fake, ffprobe=no_ffprobe)
    assert probed == ["VID_20261012_101500_007"]
    (cmd,) = fake.cmds
    assert cmd[-2:] == ["ins-probe", f"/src/0/{VIDEO}"]
    assert f"type=bind,source={project.root},target=/project" in cmd
    p = load_probe(project).sources["VID_20261012_101500_007"]
    assert (p.ok, p.width, p.fps, p.frame_count, p.via) == (True, 7680, 29.97, 300, "sdk")
    assert p.media_type.name == "VIDEO_NORMAL"
    assert probe.sources["VID_20261012_101500_007"] == p


def test_probe_photo_falls_back_to_ffprobe(tmp_path: Path):
    project = _project(tmp_path, PHOTO)
    seen = []

    def ffprobe(path):
        seen.append(path)
        return VideoInfo(codec="mjpeg", width=11904, height=5952, fps=25.0)

    run_probe(project, SdkConfig(), capture=FakeCapture(_photo_result), ffprobe=ffprobe)
    p = load_probe(project).sources["IMG_20250709_164528_005"]
    assert (p.ok, p.kind, p.width, p.height, p.frame_count, p.via, p.media_type) == (
        True, "photo", 11904, 5952, 1, "sdk+ffprobe", None)
    assert seen == [(tmp_path / "card" / PHOTO).resolve()]


def test_probe_is_incremental_and_force_reprobes(tmp_path: Path):
    project = _project(tmp_path, VIDEO)
    run_probe(project, SdkConfig(), capture=FakeCapture(_video_result), ffprobe=no_ffprobe)
    again = FakeCapture(_video_result)
    _, probed = run_probe(project, SdkConfig(), capture=again, ffprobe=no_ffprobe)
    assert probed == [] and again.cmds == []
    _, probed = run_probe(project, SdkConfig(), force=True, capture=again, ffprobe=no_ffprobe)
    assert probed == ["VID_20261012_101500_007"]


def test_probe_dual_stream_joined_with_comma(tmp_path: Path):
    project = _project(tmp_path, VIDEO, "VID_20261012_101500_10_007.insv")
    fake = FakeCapture(_video_result)
    run_probe(project, SdkConfig(), capture=fake, ffprobe=no_ffprobe)
    assert fake.cmds[0][-1] == f"/src/0/{VIDEO},/src/0/VID_20261012_101500_10_007.insv"


def test_probe_failure_per_source_is_recorded(tmp_path: Path):
    project = _project(tmp_path, VIDEO)
    fake = FakeCapture(lambda inputs: {"inputs": inputs, "ok": False, "error": "E_PARSE_METADATA", "message": "x"}, 1)
    run_probe(project, SdkConfig(), capture=fake, ffprobe=no_ffprobe)
    p = load_probe(project).sources["VID_20261012_101500_007"]
    assert p.ok is False and p.error == "E_PARSE_METADATA: x"


def test_probe_without_result_raises(tmp_path: Path):
    project = _project(tmp_path, VIDEO)
    with pytest.raises(ProbeError, match="exit 137"):
        run_probe(project, SdkConfig(), capture=lambda c, t: (137, "", "Killed"), ffprobe=no_ffprobe)
    assert not project.probe_path.exists()


def test_probe_ffprobe_failure_is_per_source(tmp_path: Path):
    project = _project(tmp_path, PHOTO, VIDEO)

    def ffprobe(path):
        raise ValueError("ffprobe failed on x: Invalid data")

    def results(inputs):
        return _photo_result(inputs) if inputs[0].endswith(".insp") else _video_result(inputs)

    probe, _ = run_probe(project, SdkConfig(), capture=FakeCapture(results), ffprobe=ffprobe)
    bad = probe.sources["IMG_20250709_164528_005"]
    assert bad.ok is False and "Invalid data" in bad.error
    assert probe.sources["VID_20261012_101500_007"].ok is True
    assert load_probe(project).sources["VID_20261012_101500_007"].frame_count == 300  # probe.json was written


def test_probe_reruns_a_source_that_gained_streams(tmp_path: Path):
    from editz.project import add_sources

    project = _project(tmp_path, VIDEO)
    run_probe(project, SdkConfig(), capture=FakeCapture(_video_result), ffprobe=no_ffprobe)
    (tmp_path / "card" / "VID_20261012_101500_10_007.insv").write_bytes(b"x")
    assert add_sources(project, [tmp_path / "card"]).extended == ["VID_20261012_101500_007"]
    fake = FakeCapture(_video_result)
    _, probed = run_probe(project, SdkConfig(), capture=fake, ffprobe=no_ffprobe)
    assert probed == ["VID_20261012_101500_007"]
    assert fake.cmds[0][-1].count(",") == 1
    assert load_probe(project).sources["VID_20261012_101500_007"].inputs == [
        "VID_20261012_101500_00_007.insv", "VID_20261012_101500_10_007.insv"]
    assert run_probe(project, SdkConfig(), capture=fake, ffprobe=no_ffprobe)[1] == []
