from pathlib import Path

import pytest
from fakes import fake_analyse
from media import click_track, needs_ffmpeg

from editz.fsutil import read_json, write_json
from editz.music import (
    MusicError, add_track, catalog_path, load_catalog, mood_tags, resolve_track, scan, slug,
)


def _put(music: Path, rel: str, content: bytes = b"audio") -> Path:
    p = music / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(content)
    return p


def test_slug_and_moods():
    assert slug("Sunny Days (Remix)!") == "sunny-days-remix"
    assert slug("???") == "track"
    assert mood_tags(130, [0.6] * 10, 0.6) == ["energetic"]
    assert mood_tags(110, [0.5] * 10, 0.5) == ["upbeat"]
    assert mood_tags(80, [0.2] * 10, 0.2) == ["calm"]
    assert mood_tags(95, [0.0] * 5 + [1.0] * 5, 0.5) == ["chill", "dramatic"]


def test_scan_tags_and_keeps_edits(tmp_path: Path):
    music = tmp_path / "music"
    _put(music, "Sunny Days.mp3")
    _put(music, "trending/Hit Song.m4a")
    _put(music, ".cache/beats/x.mp3")  # never scanned
    _put(music, "notes.txt")
    catalog, report = scan(music, fake_analyse())
    assert sorted(report.added) == ["hit-song", "sunny-days"]
    hit = catalog.find("hit-song")
    assert (hit.tags, hit.path, hit.mood, hit.bpm) == (["trending"], "trending/Hit Song.m4a", ["energetic"], 128.0)
    assert catalog.find("sunny-days").tags == ["no-copyright"]
    assert catalog.find("sunny-days").platforms == []  # any platform
    data = read_json(catalog_path(music))
    data["tracks"][0]["mood"] = ["epic"]  # a hand edit
    write_json(catalog_path(music), data)
    _put(music, "Sunny Days.mp3", b"new mix")  # content changed
    catalog, report = scan(music, fake_analyse(bpm=90))
    assert report.updated == ["sunny-days"] and report.unchanged == ["hit-song"]
    assert catalog.find("hit-song").mood == ["epic"]
    assert catalog.find("sunny-days").bpm == 90
    (music / "trending" / "Hit Song.m4a").unlink()
    _, report = scan(music, fake_analyse())
    assert report.removed == ["hit-song"]


def test_duplicate_stems_get_unique_ids(tmp_path: Path):
    music = tmp_path / "music"
    _put(music, "a/Song.mp3", b"1")
    _put(music, "b/Song.mp3", b"2")
    catalog, _ = scan(music, fake_analyse())
    assert sorted(t.id for t in catalog.tracks) == ["song", "song-2"]


def test_add_copies_and_tags(tmp_path: Path):
    music = tmp_path / "music"
    src = _put(tmp_path / "downloads", "Viral.mp3")
    track = add_track(music, src, trending=True, mood=["happy"], platforms=["tiktok", "reels"], analyse=fake_analyse())
    assert (music / "trending" / "Viral.mp3").read_bytes() == b"audio"
    assert (track.tags, track.mood, track.path) == (["trending"], ["happy"], "trending/Viral.mp3")
    assert track.platforms == ["tiktok", "reels"]
    again = add_track(music, music / "trending" / "Viral.mp3", analyse=fake_analyse())  # already inside: no copy
    assert again.id == track.id and len(load_catalog(music).tracks) == 1
    with pytest.raises(MusicError, match="unknown platform"):
        add_track(music, src, platforms=["myspace"], analyse=fake_analyse())
    with pytest.raises(MusicError, match="not an audio file"):
        add_track(music, _put(tmp_path, "x.txt"), analyse=fake_analyse())


def test_resolve_track(tmp_path: Path):
    music = tmp_path / "music"
    _put(music, "Sunny Days.mp3")
    scan(music, fake_analyse())
    assert resolve_track(music, "sunny-days") == music / "Sunny Days.mp3"
    other = _put(tmp_path, "elsewhere.mp3")
    assert resolve_track(music, str(other)) == other
    with pytest.raises(MusicError, match="no track 'nope'"):
        resolve_track(music, "nope")


@needs_ffmpeg
def test_scan_real_analysis(tmp_path: Path):
    music = tmp_path / "music"
    click_track(_put(music, "click.mp3"), bpm=120, seconds=10)
    catalog, _ = scan(music)
    (t,) = catalog.tracks
    assert t.bpm == pytest.approx(120, abs=2) and t.duration_s == pytest.approx(10, abs=0.1)
    assert list((music / ".cache" / "beats").glob("*.json"))
