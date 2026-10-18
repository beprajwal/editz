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
    {"id": "101", "name": "Morning Glow", "duration": 30, "artist_name": "Ann", "audiodownload": "https://prod-1.storage.jamendo.com/?trackid=101",
     "audiodownload_allowed": True, "license_ccurl": "http://creativecommons.org/licenses/by/3.0/",
     "musicinfo": {"tags": {"genres": ["pop"], "vartags": ["happy"]}}},
    {"id": "102", "name": "Locked", "audiodownload": "", "audiodownload_allowed": False},
    {"id": "103", "name": "Too Slow", "audiodownload": "https://prod-1.storage.jamendo.com/?trackid=103", "audiodownload_allowed": True},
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
    assert files == ["https://prod-1.storage.jamendo.com/?trackid=101", "https://prod-1.storage.jamendo.com/?trackid=103"]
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


def _results(*rows):
    return json.dumps({"headers": {"status": "success"}, "results": list(rows)}).encode()


def _row(jid, url="https://prod-1.storage.jamendo.com/?trackid=1", name="Song"):
    return {"id": jid, "name": name, "audiodownload": url, "audiodownload_allowed": True}


def test_malicious_ids_and_urls_are_rejected(tmp_path: Path):
    music = tmp_path / "music"
    called = []
    rows = [_row("../../../escaped"), _row("201", "file:///etc/hosts"), _row("202", "https://evil.example.com/a.mp3"),
            _row("203", "https://notjamendo.com/a.mp3"), _row("204", "http://prod.jamendo.com/a.mp3")]
    added, skipped = fetch(music, "KEY", "chill", 5, get=lambda u: _results(*rows),
                           fetch_file=lambda u, d: called.append(u), analyse=fake_analyse())
    assert added == [] and called == [] and len(skipped) == 5
    assert "invalid track id" in skipped[0] and not (tmp_path / "escaped").exists()
    assert not any((music / "jamendo").glob("*")) 


def test_download_enforces_host_and_cleans_part(tmp_path: Path, monkeypatch):
    from editz import jamendo
    assert jamendo.allowed_download_url("https://storage.jamendo.com/x") and jamendo.allowed_download_url("https://jamendo.com/x")
    assert not jamendo.allowed_download_url("https://jamendo.com.evil.io/x")
    dest = tmp_path / "a.mp3"
    for bad in ("file:///etc/hosts", "https://evil.example.com/a.mp3"):
        with pytest.raises(MusicError):
            jamendo.download(bad, dest)

    class Resp:
        def __init__(self, n):
            self.left = n
        def read(self, k):
            n = min(k, self.left)
            self.left -= n
            return b"x" * n
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False

    class Opener:
        def __init__(self, resp):
            self.resp = resp
        def open(self, url, timeout=0):
            return self.resp

    monkeypatch.setattr(jamendo.urllib.request, "build_opener", lambda *h: Opener(Resp(300_000)))
    with pytest.raises(MusicError, match="limit"):
        jamendo.download("https://x.jamendo.com/a", dest, max_bytes=100_000)
    assert not dest.exists() and not list(tmp_path.glob("*.part"))
    jamendo.download("https://x.jamendo.com/a", dest, max_bytes=1_000_000)
    assert dest.stat().st_size == 300_000 and not list(tmp_path.glob("*.part"))


def test_fetch_paginates_and_survives_a_bad_track(tmp_path: Path):
    from editz.beats import BeatsError
    music = tmp_path / "music"
    pages = {0: [_row("301", name="One"), _row("302", name="Broken"), {"id": "305", "name": "Locked"}], 3: [_row("303", name="Three"), _row("304", name="Four")]}
    urls = []

    def get(url):
        urls.append(url)
        off = int(url.split("offset=")[1].split("&")[0]) if "offset=" in url else 0
        return _results(*pages.get(off, []))

    def analyse(path, cache):
        if "302" in path.name:
            raise BeatsError("cannot decode")
        return fake_analyse()(path, cache)

    added, skipped = fetch(music, "KEY", "chill", 3, get=get, analyse=analyse, max_pages=5,
                           fetch_file=lambda u, d: d.write_bytes(b"a"))
    assert [t.jamendo_id for t in added] == ["301", "303", "304"] and len(urls) == 2
    assert any("Broken: cannot analyse" in s for s in skipped) and not (music / "jamendo" / "302-broken.mp3").exists()
    from editz.music import load_catalog
    assert len(load_catalog(music).tracks) == 3
    urls.clear()
    fetch(music, "KEY", "chill", 50, get=lambda u: (urls.append(u), _results(_row(str(900 + len(urls)))))[1],
          fetch_file=lambda u, d: d.write_bytes(b"a"), analyse=fake_analyse(), max_pages=2)
    assert len(urls) == 1  # a short page ends the search


def test_fetch_keeps_earlier_tracks_when_a_later_one_explodes(tmp_path: Path):
    music = tmp_path / "music"

    def fetch_file(url, dest):
        if "999" in dest.name:
            raise KeyboardInterrupt
        dest.write_bytes(b"a")

    with pytest.raises(KeyboardInterrupt):
        fetch(music, "KEY", "chill", 5, get=lambda u: _results(_row("401"), _row("999")), fetch_file=fetch_file,
              analyse=fake_analyse())
    from editz.music import load_catalog
    assert [t.jamendo_id for t in load_catalog(music).tracks] == ["401"]


@pytest.mark.parametrize("musicinfo", [None, [], "x", {"tags": None}, {"tags": []}])
def test_odd_musicinfo_is_tolerated(tmp_path: Path, musicinfo):
    row = _row("501") | {"musicinfo": musicinfo}
    added, _ = fetch(tmp_path / "music", "KEY", "chill", 1, get=lambda u: _results(row),
                     fetch_file=lambda u, d: d.write_bytes(b"a"), analyse=fake_analyse())
    assert [t.genre for t in added] == [[]]
