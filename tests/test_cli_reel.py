import json
from pathlib import Path

import pytest
from media import SID, cli_new, click_track, equirect_clip, needs_ffmpeg, write_probe
from reelfix import KEY_A, camera_dict, frames_entry, plan_dict, write_reel
from typer.testing import CliRunner

import editz.config as config_mod
from editz.cli import app
from editz.cli_reel import parse_captions
from editz.edit import Point
from editz.project import load_project

runner = CliRunner()
KF = [{"t": 0.0, "yaw": 0.0, "pitch": 0.0, "fov": 80.0}]


def test_schema_command(tmp_path: Path):
    r = runner.invoke(app, ["schema", "plan"])
    assert r.exit_code == 0 and json.loads(r.output)["properties"]["version"]["const"] == 1
    r = runner.invoke(app, ["schema", "camera", "--out", str(tmp_path / "c.json")])
    assert r.exit_code == 0 and "CameraPath" in json.loads((tmp_path / "c.json").read_text())["$defs"]
    r = runner.invoke(app, ["schema", "nope"])
    assert r.exit_code == 1 and "unknown schema 'nope'" in r.output


def test_parse_captions():
    assert parse_captions("top") == "top" and parse_captions(None) is None
    assert parse_captions("0.5,0.25") == Point.model_validate_json('{"x": 0.5, "y": 0.25}')
    with pytest.raises(Exception):
        parse_captions("left")


def test_stage_errors_are_one_line(tmp_path: Path):
    cli_new(tmp_path)
    r = runner.invoke(app, ["reframe", "trip"])
    assert r.exit_code == 1 and "no plan for reel 1" in r.output
    r = runner.invoke(app, ["compose", "trip", "--reel", "2"])
    assert r.exit_code == 1 and "no plan for reel 2" in r.output
    status = json.loads((config_mod.REPO_ROOT / "projects/trip/status/2/compose.status.json").read_text())
    assert status["status"] == "failed"


@needs_ffmpeg
def test_reframe_compose_export_through_the_cli(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # ./config.toml (the repo's) would win over the test's
    root = cli_new(tmp_path)
    config_mod.REPO_ROOT.joinpath("config.toml").write_text(
        f'[paths]\nmusic_dir = "{tmp_path / "music"}"\nfonts_dir = "{tmp_path / "fonts"}"\n'
        '[output.sizes]\n"9:16" = "216x384"\n[reframe]\ninterp = "line"\npreset = "ultrafast"\n')
    project = load_project(root.parent, "trip")
    write_probe(project, fps=10.0, duration_s=12.0)
    frames_entry(project, KEY_A, equirect_clip(tmp_path / "eq.mp4"), [(0, 120)])
    plan = plan_dict([{"id": "a", "source": SID, "frames": [0, 20]}, {"id": "b", "source": SID, "frames": [40, 60]}],
                     fps=30)  # 10 fps footage -> 30 fps (the conversion option)
    (tmp_path / "music").mkdir(exist_ok=True)
    click_track(tmp_path / "music" / "click.mp3", seconds=16)
    plan["music"]["track"] = "click.mp3"
    write_reel(project, plan, camera_dict({"a": KF, "b": KF}))
    r = runner.invoke(app, ["reframe", "trip"])
    assert r.exit_code == 0, r.output
    assert "a: 20 frames @ 10 fps (fixed view) -> " in r.output
    r = runner.invoke(app, ["compose", "trip"])
    assert r.exit_code == 0, r.output
    assert "2 clip(s), 120 frames, 4 s @ 30 fps; 1 cut(s) on the beat; music " in r.output
    r = runner.invoke(app, ["export", "trip", "--platforms", "reels,tiktok"])
    assert r.exit_code == 0, r.output
    assert "reels: " in r.output and "tiktok: " in r.output and "shorts" not in r.output
    r = runner.invoke(app, ["export", "trip", "--platforms", "reels,tiktok"])
    status = json.loads((root / "status/1/export.status.json").read_text())
    assert r.exit_code == 0 and status["status"] == "skipped"
