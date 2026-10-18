import json
from pathlib import Path

import pytest
from fakes import fake_analyse

from editz.jamendo import bpm_fits, fetch, parse_bpm_range, search_url, speed_bucket
from editz.music import MusicError


def test_jamendo_helpers():
    assert [speed_bucket(a, b) for a, b in ((60, 70), (90, 95), (100, 130), (125, 140), (150, 170))] == [
        "verylow", "low", "medium", "high", "veryhigh"]
    assert parse_bpm_range("100-130") == (100, 130)
    with pytest.raises(MusicError):
        parse_bpm_range("fast")
    assert bpm_fits(62, 110, 130) and bpm_fits(240, 110, 130) and not bpm_fits(90, 110, 130)
    url = search_url("KEY", "chill", 3, (100, 130))
    assert url.startswith("https://api.jamendo.com/v3.0/tracks/?client_id=KEY&format=json&limit=3")
    assert "fuzzytags=chill" in url and "speed=medium" in url and "audiodlformat=mp32" in url


RESULTS = {"headers": {"status": "success", "code": 0, "error_message": "", "results_count": 3}, "results": [
    {"id": "101", "name": "Morning Glow", "duration": 30, "artist_name": "Ann", "audiodownload": "https://dl/101",
     "audiodownload_allowed": True, "license_ccurl": "http://creativecommons.org/licenses/by/3.0/",
     "musicinfo": {"tags": {"genres": ["pop"], "vartags": ["happy"]}}},
    {"id": "102", "name": "Locked", "audiodownload": "", "audiodownload_allowed": False},
    {"id": "103", "name": "Too Slow", "audiodownload": "https://dl/103", "audiodownload_allowed": True},
]}


def test_fetch_downloads_filters_and_catalogues(tmp_path: Path):
    music = tmp_path / "music"
    urls, files = [], []

    def get(url):
        urls.append(url)
        return json.dumps(RESULTS).encode()

    def fetch_file(url, dest):
        files.append(url)
        dest.write_bytes(url.encode())

    def analyse(path, cache):
        bpm = 70.0 if "103" in path.name else 120.0
        return fake_analyse(bpm=bpm)(path, cache)

    added, skipped = fetch(music, "KEY", "chill", 3, (110, 130), get=get, fetch_file=fetch_file, analyse=analyse)
    (t,) = added
    assert (t.id, t.title, t.artist, t.source, t.jamendo_id, t.genre) == (
        "morning-glow", "Morning Glow", "Ann", "jamendo", "101", ["pop"])
    assert t.tags == ["no-copyright"] and "chill" in t.mood
    assert t.license_url.startswith("http://creativecommons.org")
    assert (music / "jamendo" / "101-morning-glow.mp3").exists()
    assert not (music / "jamendo" / "103-too-slow.mp3").exists()
    assert skipped == ["Locked: download not allowed", "Too Slow: 70 BPM is outside 110-130"]
    assert files == ["https://dl/101", "https://dl/103"]
    added, skipped = fetch(music, "KEY", "chill", 3, None, get=get, fetch_file=fetch_file, analyse=analyse)
    assert "Morning Glow: already in the library" in skipped


def test_fetch_errors(tmp_path: Path):
    with pytest.raises(MusicError, match="jamendo_client_id"):
        fetch(tmp_path, "", "chill")
    bad = json.dumps({"headers": {"status": "failed", "error_message": "Invalid client_id"}, "results": []})
    with pytest.raises(MusicError, match="Invalid client_id"):
        fetch(tmp_path, "KEY", "chill", get=lambda url: bad.encode())

    def offline(url):
        raise OSError("network unreachable")

    with pytest.raises(MusicError, match="network unreachable"):
        fetch(tmp_path, "KEY", "chill", get=offline)
