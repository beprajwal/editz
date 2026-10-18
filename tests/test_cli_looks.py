import json
from pathlib import Path

from images import clip, needs_ffmpeg, still
from typer.testing import CliRunner

import editz.config as config_mod
from editz.cli import app
from editz.raster import image_size

runner = CliRunner()
WARM = {"name": "warm-film", "tags": ["warm", "film"],
        "colour": {"eq": {"contrast": 1.1, "saturation": 1.15}, "colorbalance": {"highlights": {"r": 0.05}}},
        "finish": {"grain": 8, "vignette": 0.4}}


def _look_file(tmp_path: Path, data: dict, name: str = "look.json") -> Path:
    p = tmp_path / name
    p.write_text(json.dumps(data))
    return p


def _luts() -> Path:
    return config_mod.REPO_ROOT / "luts"


@needs_ffmpeg
def test_bake_list_and_thumb(tmp_path: Path):
    result = runner.invoke(app, ["bake-lut", str(_look_file(tmp_path, WARM)), "--project", "trip", "--reel", "1"])
    assert result.exit_code == 0, result.output
    assert result.output.startswith("baked warm-film: ")
    assert sorted(p.name for p in _luts().iterdir()) == [".lock", "warm-film.cube", "warm-film.json",
                                                         "warm-film.thumb.png"]
    entry = json.loads((_luts() / "warm-film.json").read_text())
    assert entry["look"]["source"] == {"project": "trip", "reel": 1}
    assert entry["look"]["created_at"]
    listed = json.loads(runner.invoke(app, ["looks", "--json"]).output)
    assert [(r["name"], r["tags"], r["grain"]) for r in listed["looks"]] == [("warm-film", ["warm", "film"], 8)]
    assert listed["looks"][0]["thumbnail"].endswith("warm-film.thumb.png")
    human = runner.invoke(app, ["looks"])
    assert "warm-film" in human.output and "[warm, film]" in human.output
    (_luts() / "warm-film.thumb.png").unlink()
    result = runner.invoke(app, ["looks", "thumb", "warm-film"])
    assert result.exit_code == 0, result.output
    assert image_size(_luts() / "warm-film.thumb.png") == (320, 180)


@needs_ffmpeg
def test_bake_reuses_near_duplicate_and_refuses_taken_names(tmp_path: Path):
    assert runner.invoke(app, ["bake-lut", str(_look_file(tmp_path, WARM))]).exit_code == 0
    near = {**WARM, "colour": {**WARM["colour"], "eq": {"contrast": 1.105, "saturation": 1.15}}}
    result = runner.invoke(app, ["bake-lut", str(_look_file(tmp_path, near)), "--name", "warm-2", "--json"])
    out = json.loads(result.output)
    assert (out["name"], out["reused"]) == ("warm-film", True) and out["distance"] < 1.0
    other = {**WARM, "colour": {"curves": {"preset": "vintage"}}}
    result = runner.invoke(app, ["bake-lut", str(_look_file(tmp_path, other))])
    assert result.exit_code == 1 and "already exists" in result.output
    result = runner.invoke(app, ["bake-lut", str(_look_file(tmp_path, other)), "--replace"])
    assert result.exit_code == 0, result.output


def test_bake_rejects_bad_look_files(tmp_path: Path):
    result = runner.invoke(app, ["bake-lut", str(_look_file(tmp_path, {**WARM, "name": "../evil"}))])
    assert result.exit_code == 1 and "invalid look file" in result.output and "name" in result.output
    result = runner.invoke(app, ["bake-lut", str(_look_file(tmp_path, {**WARM, "colour": {"eq": {"contrast": 9}}}))])
    assert result.exit_code == 1 and "colour.eq.contrast" in result.output
    result = runner.invoke(app, ["bake-lut", str(tmp_path / "missing.json")])
    assert result.exit_code == 1 and "cannot read look file" in result.output


def test_looks_empty_and_unknown(tmp_path: Path):
    assert "no looks in" in runner.invoke(app, ["looks"]).output
    result = runner.invoke(app, ["looks", "thumb", "nope"])
    assert result.exit_code == 1 and "no look 'nope'" in result.output


@needs_ffmpeg
def test_grade_preview_cli(tmp_path: Path):
    src = still(tmp_path / "s.png")
    base = tmp_path / "base.json"
    base.write_text(json.dumps({"exposure": 20, "warmth": 30}))
    result = runner.invoke(app, ["grade-preview", str(src), "--out", str(tmp_path / "p.png"), "--base", str(base),
                                 "--look-file", str(_look_file(tmp_path, WARM)), "--view", "0,0,90",
                                 "--size", "90x160"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["look"] == "warm-film" and report["base_approximation"] is True
    assert image_size(tmp_path / "p.png") == (90, 160)
    assert not list(tmp_path.glob("**/look.cube"))  # the temporary cube is gone
    result = runner.invoke(app, ["grade-preview", str(src), "--view", "0,0,200"])
    assert result.exit_code == 2 and "fov" in result.output


def test_grade_preview_needs_a_source():
    result = runner.invoke(app, ["grade-preview"])
    assert result.exit_code == 1 and "give an IMAGE" in result.output
    result = runner.invoke(app, ["grade-preview", "x.png", "--project", "trip", "--stitched", "k"])
    assert result.exit_code == 1 and "no IMAGE argument" in result.output


@needs_ffmpeg
def test_grade_cli(tmp_path: Path):
    assert runner.invoke(app, ["bake-lut", str(_look_file(tmp_path, WARM))]).exit_code == 0
    src = clip(tmp_path / "in.mp4")
    result = runner.invoke(app, ["grade", str(src), "--look", "warm-film", "--out", str(tmp_path / "o.mp4")])
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["look"] == "warm-film" and report["seed"] >= 0 and "lut3d=file=" in report["filter"]
    assert image_size(tmp_path / "o.mp4") == (160, 90)
    result = runner.invoke(app, ["grade", str(src), "--out", str(tmp_path / "o.mp4")])
    assert result.exit_code == 1 and "--look" in result.output
