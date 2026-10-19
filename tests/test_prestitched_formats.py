"""Plan 5 x pre-stitched sources: an EAC-sourced stitched entry (ffmpeg v360, stabilization method "none", no
FlowState) is reframed and composed in two output formats from one camera path."""
import json
from pathlib import Path

from media import SID, click_track, eac_clip, equirect_clip, needs_ffmpeg, new_project
from reelfix import camera_dict, plan_dict, write_reel
from test_prestitched import _capture

from editz.compose import run_compose_all
from editz.config import Config, OutputConfig, PathsConfig, PlacementConfig, ReframeConfig, SdkConfig
from editz.ffprobe import probe_file
from editz.probe import run_probe
from editz.reframe import run_reframe_all
from editz.stitch import StitchJob, run_stitch_jobs

KF = [{"t": 4.5, "yaw": 0.0, "pitch": 0.0, "fov": 70.0}]


@needs_ffmpeg
def test_an_eac_sourced_entry_renders_in_two_formats(tmp_path: Path):
    eq = equirect_clip(tmp_path / "eq.mp4", width=960)
    project = new_project(tmp_path, insv=eac_clip(eq, tmp_path / "eac.mp4", face=240))
    run_probe(project, SdkConfig(), capture=_capture)
    (r,) = run_stitch_jobs(project, SdkConfig(), [StitchJob(source=SID, frame_ranges=[(45, 65)],
                                                            params={"output_width": 960, "output_height": 480})])
    assert r["stabilization"]["method"] == "none"
    (tmp_path / "music").mkdir()
    click_track(tmp_path / "music" / "click.mp3", bpm=120, seconds=16)
    plan = plan_dict([{"id": "a", "source": SID, "frames": [45, 65], "stitched": r["key"]}], fps=30,
                     formats=["16:9"])
    plan["music"]["track"] = "click.mp3"
    write_reel(project, plan, camera_dict({"a": KF}, stabilization={"flowstate": False, "direction_lock": False}))
    cfg = Config(paths=PathsConfig(music_dir=tmp_path / "music", luts_dir=tmp_path / "luts",
                                   fonts_dir=tmp_path / "fonts"),
                 output=OutputConfig(sizes={"9:16": "216x384", "16:9": "384x216"}),
                 reframe=ReframeConfig(interp="line", preset="ultrafast"), placement=PlacementConfig(analysis_width=108))
    run_reframe_all(project, 1, cfg)
    reports = run_compose_all(project, 1, cfg)
    assert list(reports) == ["9:16", "16:9"]
    for aspect, report in reports.items():
        info = probe_file(Path(report["draft"]))
        assert (info.width, info.height) == cfg.output.size(aspect), json.dumps(report)[:200]
