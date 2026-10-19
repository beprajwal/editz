"""Plan 5: export one file per (platform, format); never a silent subset."""
import json
from pathlib import Path

import pytest
from media import SID, click_track, equirect_clip, needs_ffmpeg
from reelfix import KEY_A, camera_dict, frames_entry, plan_dict, project_with_probe, write_reel

from editz.compose import run_compose_all
from editz.config import Config, OutputConfig, PathsConfig, PlacementConfig, ReframeConfig
from editz.export import ExportError, export_current, run_export
from editz.mediainfo import count_frames, ffprobe_json
from editz.raster import run_bytes
from editz.reframe import run_reframe_all

SIZES = {"9:16": "216x384", "16:9": "384x216", "4:5": "216x270", "1:1": "216x216", "4:3": "288x216"}
KF = [{"t": 0.0, "yaw": 0.0, "pitch": 0.0, "fov": 70.0}]


def _cfg(tmp_path: Path) -> Config:
    return Config(paths=PathsConfig(music_dir=tmp_path / "music", luts_dir=tmp_path / "luts",
                                    fonts_dir=tmp_path / "fonts"),
                  output=OutputConfig(sizes=SIZES), reframe=ReframeConfig(interp="line", preset="ultrafast"),
                  placement=PlacementConfig(analysis_width=108))


def _drafted(tmp_path: Path, formats: list[str]):
    cfg = _cfg(tmp_path)
    project = project_with_probe(tmp_path, fps=10.0, duration_s=12.0)
    frames_entry(project, KEY_A, equirect_clip(tmp_path / "eq.mp4"), [(0, 120)])
    (tmp_path / "music").mkdir(exist_ok=True)
    click_track(tmp_path / "music" / "click.mp3", bpm=120, seconds=16)
    plan = plan_dict([{"id": "a", "source": SID, "frames": [0, 20]}, {"id": "b", "source": SID, "frames": [40, 60]}],
                     fps=30, formats=formats)
    plan["music"]["track"] = "click.mp3"
    write_reel(project, plan, camera_dict({"a": KF, "b": KF}))
    run_reframe_all(project, 1, cfg)
    run_compose_all(project, 1, cfg)
    return project, cfg


def _set_formats(project, formats):
    path = project.root / "reels/1/plan.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "formats": formats}))


def _size(path: Path) -> tuple[int, int]:
    v = next(s for s in ffprobe_json(path)["streams"] if s["codec_type"] == "video")
    return v["width"], v["height"]


@needs_ffmpeg
def test_every_platform_and_format_conforms(tmp_path: Path):
    project, cfg = _drafted(tmp_path, ["16:9", "4:5", "1:1"])
    result = run_export(project, 1, cfg)
    gen = Path(result["dir"])
    assert result["aspects"] == ["9:16", "16:9", "4:5", "1:1"]
    assert result["outputs"] == {"9:16": ["reels", "shorts", "tiktok"], "16:9": ["youtube"], "4:5": ["feed"],
                                 "1:1": ["feed-1x1"]}
    for key, entry in result["platforms"].items():
        w, h = cfg.output.size(entry["aspect"])
        assert entry["file"] == f"{key}.mp4" and entry["silent"] == f"{key}_silent.mp4"
        for which in ("file", "silent"):
            assert all(c["ok"] for c in entry["checks"][which].values()), (key, which, entry["checks"][which])
        assert entry["checks"]["file"]["size"]["got"] == f"{w}x{h}" and _size(gen / entry["file"]) == (w, h)
        assert count_frames(gen / entry["file"]) == 120
        assert entry["checks"]["file"]["loudness"]["got"] == pytest.approx(-14.0, abs=1.0)
    assert export_current(project, 1, cfg) is not None


@needs_ffmpeg
def test_platforms_and_formats_must_fit_together(tmp_path: Path):
    project, cfg = _drafted(tmp_path, ["16:9"])
    with pytest.raises(ExportError, match="shorts takes 9:16: none of the formats 16:9"):
        run_export(project, 1, cfg, platforms="shorts,youtube", aspects=["16:9"])
    with pytest.raises(ExportError, match="no selected platform takes 16:9"):
        run_export(project, 1, cfg, platforms="reels")
    with pytest.raises(ExportError, match="made in 9:16, 16:9, not 4:5"):
        run_export(project, 1, cfg, aspects=["4:5"])
    only = run_export(project, 1, cfg, platforms="youtube", aspects=["16:9"])
    assert list(only["platforms"]) == ["youtube"]
    assert run_export(project, 1, cfg, platforms="reels,master")["outputs"] == {
        "9:16": ["reels", "master-9x16"], "16:9": ["master-16x9"]}


@needs_ffmpeg
def test_adding_a_format_or_losing_a_file_redoes_only_that_file(tmp_path: Path):
    project, cfg = _drafted(tmp_path, [])
    first = run_export(project, 1, cfg)
    reels = Path(first["dir"]) / "reels.mp4"
    _set_formats(project, ["4:5", "1:1"])
    run_reframe_all(project, 1, cfg)
    run_compose_all(project, 1, cfg)
    assert export_current(project, 1, cfg) is None  # the new formats are missing: not done
    calls = []

    def run(cmd, timeout, stdin=None):
        calls.append(cmd)
        return run_bytes(cmd, timeout, stdin)

    second = run_export(project, 1, cfg, run=run)
    gen = Path(second["dir"])
    assert [k for k, e in second["platforms"].items() if e.get("reused")] == ["reels", "shorts", "tiktok"]
    assert (gen / "reels.mp4").stat().st_ino == reels.stat().st_ino
    (gen / "feed-1x1.mp4").unlink()
    assert export_current(project, 1, cfg) is None
    calls.clear()
    third = run_export(project, 1, cfg, run=run)
    assert [k for k, e in third["platforms"].items() if not e.get("reused")] == ["feed-1x1"]
    assert sorted(third["platforms"]) == ["feed", "feed-1x1", "reels", "shorts", "tiktok"]
    encodes = [c for c in calls if "-c:v" in c and "libx264" in c]
    assert len(encodes) == 1 and encodes[0][-1].endswith(".mp4")
    assert export_current(project, 1, cfg)["fingerprint"] == third["fingerprint"]


@needs_ffmpeg
def test_a_format_without_a_draft_fails_the_whole_export(tmp_path: Path):
    project, cfg = _drafted(tmp_path, ["16:9"])
    done = run_export(project, 1, cfg)
    _set_formats(project, ["16:9", "4:3"])  # 4:3 added to the plan but never reframed or composed
    with pytest.raises(ExportError, match=r"no 4:3 draft; run `editz compose trip --reel 1 --aspects 4:3`"):
        run_export(project, 1, cfg)
    assert export_current(project, 1, cfg) is None
    assert json.loads((Path(done["dir"]) / "export.json").read_text())["aspects"] == ["9:16", "16:9"]  # untouched


@needs_ffmpeg
def test_a_draft_of_an_old_size_is_never_upscaled(tmp_path: Path):
    project, cfg = _drafted(tmp_path, ["16:9"])
    bigger = cfg.model_copy(update={"output": OutputConfig(sizes={**SIZES, "16:9": "768x432"})})
    with pytest.raises(ExportError, match=r"the 16:9 draft is 384x216, but 16:9 is now 768x432"):
        run_export(project, 1, bigger)
    run_reframe_all(project, 1, bigger)
    run_compose_all(project, 1, bigger)
    assert run_export(project, 1, bigger)["platforms"]["youtube"]["checks"]["file"]["size"]["got"] == "768x432"
