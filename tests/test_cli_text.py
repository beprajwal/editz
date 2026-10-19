import json
from pathlib import Path

import pytest
from fontfix import make_font
from images import needs_ffmpeg, split
from typer.testing import CliRunner

import editz.cli as cli
import editz.config as config_mod
from editz.cli import app
from editz.config import Config
from editz.doctor import text_checks
from editz.fonts import SyncReport

runner = CliRunner()


def _fonts() -> Path:
    return config_mod.REPO_ROOT / "fonts"


def _add(tmp_path: Path, family: str, *args: str):
    font = make_font(tmp_path / f"{family}.ttf", family=family)
    return runner.invoke(app, ["fonts", "add", str(font), *args])


def test_fonts_add_and_list(tmp_path: Path):
    result = _add(tmp_path, "Brand Sans", "--tags", "bold,energetic", "--role", "display")
    assert result.exit_code == 0, result.output
    assert result.output.strip() == "added Brand Sans (brand-sans): 1 file(s), tags [bold, energetic], roles [display]"
    assert (_fonts() / "user" / "brand-sans" / "Brand_Sans.ttf").is_file()
    listed = runner.invoke(app, ["fonts", "list"])
    assert "Brand Sans" in listed.output and "user-supplied" in listed.output
    data = json.loads(runner.invoke(app, ["fonts", "list", "--json"]).output)
    assert data["families"][0]["license"] == "user-supplied"
    bad = _add(tmp_path, "Other", "--tags", "spooky")
    assert bad.exit_code == 1 and "invalid --tags/--role: 'spooky'" in bad.output


def test_fonts_list_empty():
    assert "run `editz fonts sync`" in runner.invoke(app, ["fonts", "list"]).output


def test_fonts_sync_cli(monkeypatch):
    seen = {}

    def fake_sync(root, force=False):
        seen["root"], seen["force"] = root, force
        return SyncReport(installed=["anton"], unchanged=["inter"])

    monkeypatch.setattr(cli, "sync_fonts", fake_sync)
    result = runner.invoke(app, ["fonts", "sync", "--force"])
    assert result.exit_code == 0, result.output
    assert "  + anton" in result.output and "1 installed, 1 already up to date (google/fonts @ 47d54ca1ebb1)" in result.output
    assert seen == {"root": _fonts(), "force": True}


@needs_ffmpeg
def test_text_preview_no_render(tmp_path: Path):
    _add(tmp_path, "Hook Face", "--role", "display")
    _add(tmp_path, "Body Face", "--role", "body")
    still = split(tmp_path / "s.png", "white", "black", 216, 384)
    result = runner.invoke(app, ["text-preview", str(still), "--font", "Hook Face,Body Face", "--hook", "go now",
                                 "--uppercase-hook", "--hook-position", "top", "--caption", "the trail",
                                 "--size", "216x384", "--platform", "tiktok", "--no-render",
                                 "--ass-out", str(tmp_path / "t.ass")])
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["platforms"] == ["tiktok"] and report["out"] is None
    hook, cap = report["items"]
    assert (hook["text"], hook["family"], hook["contrast"]["text"]) == ("GO NOW", "Hook Face", "#101010")
    assert (cap["family"], cap["contrast"]["text"]) == ("Body Face", "#FFFFFF")
    assert (tmp_path / "t.ass").read_text().startswith("[Script Info]")


@pytest.mark.parametrize(("args", "message"), [
    (["--font", "Nope", "--hook", "x"], "no font family 'Nope'"),
    (["--font", "Hook Face", "--hook", "x", "--platform", "snapchat"], "unknown platform"),
    (["--font", "Hook Face"], "nothing to render"),
])
@needs_ffmpeg
def test_text_preview_errors(tmp_path: Path, args, message):
    _add(tmp_path, "Hook Face", "--role", "display")
    still = split(tmp_path / "s.png", "white", "black")
    result = runner.invoke(app, ["text-preview", str(still), "--no-render", *args])
    assert result.exit_code == 1 and message in result.output


def test_text_preview_bad_position(tmp_path: Path):
    _add(tmp_path, "Hook Face", "--role", "display")
    result = runner.invoke(app, ["text-preview", "s.png", "--font", "Hook Face", "--hook", "x",
                                 "--hook-position", "2,2"])
    assert result.exit_code == 2 and "fractions" in result.output


def test_doctor_text_checks(tmp_path: Path, monkeypatch):
    import types

    import editz.textpreview as tp

    monkeypatch.setattr(tp, "sys", types.SimpleNamespace(platform="darwin"))
    def run(cmd, timeout, stdin):
        return 0, b" T.C ass  V->V  Render ASS subtitles\n", ""

    checks = text_checks(Config(), run=run, is_file=lambda p: False)
    assert [(c.name, c.ok) for c in checks][:2] == [("ffmpeg with libass", True), ("font library", False)]
    assert [c.name for c in checks[2:]] == ["SVG renderer (resvg)", "graphic templates"]
    assert "editz fonts sync" in checks[1].detail
    none = text_checks(Config(), run=lambda cmd, t, i: (0, b"", ""), is_file=lambda p: False)
    assert not none[0].ok and "brew install ffmpeg-full" in none[0].detail


def test_doctor_graphics_checks(tmp_path: Path):
    from editz.config import PathsConfig
    from editz.doctor import graphics_checks

    (tmp_path / "bad.json").write_text("{}")
    (tmp_path / "bad.svg").write_text("<svg/>")
    cfg = Config(paths=PathsConfig(graphics_dir=tmp_path))
    ok, lib = graphics_checks(cfg)
    assert ok.ok and ok.detail.startswith("resvg-py ")
    assert not lib.ok and "bad.json" in lib.detail and "6 built-in" in lib.detail
    missing, _ = graphics_checks(cfg, version=lambda: None)
    assert not missing.ok and "uv sync" in missing.detail
