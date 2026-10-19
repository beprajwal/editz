import json
from pathlib import Path

from media import click_track, needs_ffmpeg
from typer.testing import CliRunner

import editz.cli as cli
import editz.config as config_mod
from editz.cli import app

runner = CliRunner()


@needs_ffmpeg
def test_music_scan_add_and_beats(tmp_path: Path):
    music = config_mod.REPO_ROOT / "music"
    src = tmp_path / "Beat.mp3"
    click_track(src, bpm=120, seconds=8)
    result = runner.invoke(app, ["music", "add", str(src), "--trending", "--mood", "upbeat, happy",
                                 "--platforms", "shorts,tiktok"])
    assert result.exit_code == 0, result.output
    assert result.output.startswith("+ beat: ") and "[trending, upbeat, happy] on shorts, tiktok" in result.output
    assert (music / "trending" / "Beat.mp3").exists()
    result = runner.invoke(app, ["music", "scan"])
    assert result.exit_code == 0 and f"1 track(s) in {music / 'music.json'}" in result.output
    result = runner.invoke(app, ["beats", "beat"])
    assert result.exit_code == 0, result.output
    assert abs(json.loads(result.output)["bpm"] - 120) <= 2



def test_music_fetch_needs_client_id():
    result = runner.invoke(app, ["music", "fetch", "--mood", "chill"])
    assert result.exit_code == 1 and "jamendo_client_id" in result.output


def test_music_fetch_passes_config(monkeypatch, tmp_path: Path):
    cfg = tmp_path / "config.toml"
    cfg.write_text('[music]\njamendo_client_id = "KEY"\n')
    monkeypatch.setenv("EDITZ_CONFIG", str(cfg))
    seen = {}

    def fake(music_dir, client_id, mood, limit, bpm, max_pages, max_bytes, analyse):
        seen.update(analyse=analyse.keywords, client_id=client_id, mood=mood, limit=limit, bpm=bpm, pages=max_pages, mb=max_bytes >> 20)
        return [], ["X: download not allowed"]

    monkeypatch.setattr(cli, "jamendo_fetch", fake)
    result = runner.invoke(app, ["music", "fetch", "--mood", "epic", "--bpm", "90-110", "--limit", "2"])
    assert result.exit_code == 0, result.output
    assert seen == {"analyse": {"backend": "auto"}, "client_id": "KEY", "mood": "epic", "limit": 2, "bpm": (90.0, 110.0), "pages": 5, "mb": 50}
    assert "skipped X: download not allowed" in result.output


def test_beats_unknown_track():
    result = runner.invoke(app, ["beats", "nope"])
    assert result.exit_code == 1 and "no track 'nope'" in result.output


def test_music_list_shows_licence(monkeypatch):
    from editz.music import Catalog, Track, save_catalog
    music = config_mod.REPO_ROOT / "music"
    t = Track(id="a", path="jamendo/a.mp3", title="A", tags=["no-copyright"], source="jamendo", sha256="x",
              duration_s=1, bpm=100, energy_mean=0.5, license_url="http://creativecommons.org/licenses/by-nc-sa/3.0/")
    save_catalog(music, Catalog(tracks=[t]))
    result = runner.invoke(app, ["music", "list"])
    assert result.exit_code == 0 and "CC BY-NC-SA 3.0" in result.output and "1 track(s)" in result.output
