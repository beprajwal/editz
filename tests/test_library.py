import os
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest
from images import needs_ffmpeg

from editz.library import (
    Entry, LibraryError, bake_look, cube_path, entry_paths, find_duplicate, list_entries, load_entry, publish,
)
from editz.looks import Colour, Curves, Eq, Finish, Look
from editz.lut import identity_grid

NOW = datetime(2026, 10, 18, tzinfo=UTC)


def _table(offset: float = 0.0) -> np.ndarray:
    return np.clip(identity_grid(5).reshape(5, 5, 5, 3) + offset, 0, 1)


def test_entry_paths_contain_names(tmp_path: Path):
    cube, js, thumb = entry_paths(tmp_path, "warm-film")
    assert (cube.name, js.name, thumb.name) == ("warm-film.cube", "warm-film.json", "warm-film.thumb.png")
    assert cube.parent == tmp_path.resolve()
    for bad in ("../x", "a/b", "Warm", ".hidden", ""):
        with pytest.raises(LibraryError):
            entry_paths(tmp_path, bad)


def test_entry_paths_refuse_symlinks(tmp_path: Path):
    (tmp_path / "elsewhere.cube").write_text("x")
    os.symlink(tmp_path / "elsewhere.cube", tmp_path / "evil.cube")
    with pytest.raises(LibraryError, match="symlink"):
        entry_paths(tmp_path, "evil")


def test_publish_and_load(tmp_path: Path):
    look = Look(name="warm", tags=["warm"], created_at=NOW)
    entry = publish(tmp_path, look, _table(), "null")
    assert sorted(p.name for p in tmp_path.iterdir()) == [".lock", "warm.cube", "warm.json"]
    assert load_entry(tmp_path, "warm") == entry
    assert cube_path(tmp_path, "warm") == tmp_path.resolve() / "warm.cube"
    assert [e.look.name for e in list_entries(tmp_path).entries] == ["warm"]
    with pytest.raises(LibraryError, match="already exists"):
        publish(tmp_path, look, _table(), "null")
    publish(tmp_path, look, _table(0.1), "null", replace=True)
    assert load_entry(tmp_path, "warm").cube_sha256 != entry.cube_sha256


def test_broken_entries_are_reported_not_listed(tmp_path: Path):
    publish(tmp_path, Look(name="good"), _table(), "null")
    publish(tmp_path, Look(name="tampered"), _table(), "null")
    (tmp_path / "tampered.cube").write_text((tmp_path / "tampered.cube").read_text() + "0 0 0\n")
    (tmp_path / "orphan.cube").write_text("LUT_3D_SIZE 2\n")
    (tmp_path / "junk.json").write_text("{")
    listing = list_entries(tmp_path)
    assert [e.look.name for e in listing.entries] == ["good"]
    assert len(listing.broken) == 3
    assert any("orphan.cube: no matching .json" in b for b in listing.broken)
    assert any("tampered.json" in b and "sha256" in b for b in listing.broken)
    with pytest.raises(LibraryError, match="sha256"):
        load_entry(tmp_path, "tampered")
    with pytest.raises(LibraryError, match="no look 'nope'.*known: good"):
        load_entry(tmp_path, "nope")


def test_failed_publish_leaves_no_temp_files(tmp_path: Path, monkeypatch):
    def boom(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr("editz.library.os.replace", boom)
    with pytest.raises(OSError):
        publish(tmp_path, Look(name="x"), _table(), "null")
    assert sorted(p.name for p in tmp_path.iterdir()) == [".lock"]


def test_find_duplicate_needs_close_lut_and_same_finish(tmp_path: Path):
    publish(tmp_path, Look(name="base", finish=Finish(grain=10)), _table(), "null")
    assert find_duplicate(tmp_path, _table(0.5 / 255), Finish(grain=10), 1.0)[0].look.name == "base"
    assert find_duplicate(tmp_path, _table(0.5 / 255), Finish(grain=10), 0.1) is None
    assert find_duplicate(tmp_path, _table(), Finish(grain=20), 1.0) is None


def test_entry_model_rejects_unknown_keys():
    with pytest.raises(ValueError):
        Entry.model_validate({"look": {"name": "x"}, "cube": "x.cube", "cube_sha256": "0", "filter": "", "x": 1})


@needs_ffmpeg
def test_bake_look_reuses_near_duplicates(tmp_path: Path):
    a = bake_look(tmp_path, Look(name="punchy", colour=Colour(eq=Eq(contrast=1.2))), threshold=1.0, now=NOW)
    assert not a.reused and a.entry.look.created_at == NOW
    assert a.entry.filter == "format=yuv444p,eq=brightness=0:contrast=1.2:saturation=1:gamma=1"
    b = bake_look(tmp_path, Look(name="punchy-2", colour=Colour(eq=Eq(contrast=1.21))), threshold=1.0)
    assert b.reused and b.entry.look.name == "punchy" and b.distance < 1.0
    c = bake_look(tmp_path, Look(name="vintage", colour=Colour(curves=Curves(preset="vintage"))), threshold=1.0)
    assert not c.reused
    assert sorted(e.look.name for e in list_entries(tmp_path).entries) == ["punchy", "vintage"]
    d = bake_look(tmp_path, Look(name="punchy-3", colour=Colour(eq=Eq(contrast=1.21))), threshold=1.0, dedupe=False)
    assert not d.reused and d.entry.look.name == "punchy-3"
