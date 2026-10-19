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
    catalog, report = scan(music, fake_analyse())
    assert report.updated == ["sunny-days"] and report.unchanged == ["hit-song"]
    assert catalog.find("hit-song").mood == ["epic"]
    catalog, report = scan(music, fake_analyse(bpm=90))  # a newer analysis (#56): bpm refreshed, edits kept
    assert sorted(report.updated) == ["hit-song", "sunny-days"]
    assert catalog.find("hit-song").mood == ["epic"] and catalog.find("hit-song").tags == ["trending"]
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


def test_scan_skips_undecodable_files(tmp_path: Path):
    from editz.beats import BeatsError
    music = tmp_path / "music"
    _put(music, "good.mp3", b"good")
    _put(music, "bad.mp3", b"bad")
    inner = fake_analyse()

    def analyse(path, cache):
        if path.name == "bad.mp3":
            raise BeatsError("cannot decode")
        return inner(path, cache)

    catalog, report = scan(music, analyse=analyse)
    assert [t.id for t in catalog.tracks] == ["good"] and report.skipped == ["bad.mp3: cannot decode"]


def test_add_track_copies_atomically_and_compares_chunks(tmp_path: Path, monkeypatch):
    from editz import music as music_mod
    src = _put(tmp_path, "in/a.mp3", b"abc" * 1000)
    music = tmp_path / "music"
    add_track(music, src, analyse=fake_analyse())
    assert not list(music.glob("*.part")) and (music / "a.mp3").read_bytes() == src.read_bytes()
    add_track(music, src, analyse=fake_analyse())  # identical content: fine
    assert music_mod.same_content(src, music / "a.mp3", chunk=7)
    src.write_bytes(b"different")
    with pytest.raises(MusicError, match="different content"):
        add_track(music, src, analyse=fake_analyse())

    def boom(a, b):
        Path(b).write_bytes(b"half")
        raise OSError("disk full")

    other = _put(tmp_path, "in/b.mp3")
    monkeypatch.setattr(music_mod.shutil, "copy2", boom)
    with pytest.raises(OSError):
        add_track(music, other, analyse=fake_analyse())
    assert not (music / "b.mp3").exists() and not list(music.glob("*.part"))


def test_resolve_track_stays_inside_the_music_folder(tmp_path: Path):
    from editz.music import Catalog, Track, save_catalog
    music = tmp_path / "music"
    music.mkdir()
    (tmp_path / "secret.mp3").write_bytes(b"x")
    t = Track(id="evil", path="../secret.mp3", title="E", tags=["no-copyright"], sha256="x", duration_s=1, bpm=1,
              energy_mean=0)
    save_catalog(music, Catalog(tracks=[t]))
    with pytest.raises(MusicError, match="outside the music folder"):
        resolve_track(music, "evil")


def test_license_name():
    from editz.music import license_name
    assert license_name("http://creativecommons.org/licenses/by-nc-sa/3.0/") == "CC BY-NC-SA 3.0"
    assert license_name(None) == "-"


def test_plan_tracks_stay_inside_the_music_folder(tmp_path):
    from editz.music import MusicError, resolve_plan_track
    music = tmp_path / "music"
    (music / "sub").mkdir(parents=True)
    (music / "sub" / "a.mp3").write_bytes(b"x")
    outside = tmp_path / "secret.mp3"
    outside.write_bytes(b"x")
    (music / "link.mp3").symlink_to(outside)
    assert resolve_plan_track(music, "sub/a.mp3") == music / "sub" / "a.mp3"
    for bad in (str(outside), "~/x.mp3", "../secret.mp3", "link.mp3"):
        with pytest.raises(MusicError, match="inside|outside"):
            resolve_plan_track(music, bad)
    with pytest.raises(MusicError, match="no such file"):
        resolve_plan_track(music, "nope.mp3")


def test_free_form_tags_and_attribution(tmp_path: Path):
    """Run report (#53): hand-edited catalogs use tags like "funk" / "cc-by" and need an attribution line."""
    from editz.music import Catalog
    entry = {"id": "funkorama", "path": "Funkorama.mp3", "title": "Funkorama", "artist": "Kevin MacLeod",
             "tags": ["no-copyright", "Funk", "cc-by 4.0"], "mood": ["Upbeat", "sunny"], "genre": ["funk", "Retro Funk"],
             "license_url": "https://creativecommons.org/licenses/by/4.0/",
             "attribution": "Funkorama by Kevin MacLeod (incompetech.com), CC BY 4.0", "sha256": "x",
             "duration_s": 201.0, "bpm": 100.0, "energy_mean": 0.5}
    t = Catalog.model_validate({"version": 1, "tracks": [entry]}).tracks[0]
    assert t.tags == ["no-copyright", "funk", "cc-by-4-0"] and t.mood == ["upbeat", "sunny"]
    assert t.genre == ["funk", "retro-funk"]
    assert t.attribution.startswith("Funkorama by Kevin MacLeod")
    with pytest.raises(ValueError):
        Catalog.model_validate({"version": 1, "tracks": [{**entry, "tags": ["x" * 80]}]})
