from pathlib import Path

from editz.fsutil import read_json, write_json


def test_write_then_read_roundtrip(tmp_path: Path):
    p = tmp_path / "a" / "b" / "x.json"
    write_json(p, {"b": 1, "a": [1, 2]})
    assert read_json(p) == {"a": [1, 2], "b": 1}
    assert p.read_text().endswith("\n")


def test_write_leaves_no_temp_files(tmp_path: Path):
    p = tmp_path / "x.json"
    write_json(p, {"v": 1})
    write_json(p, {"v": 2})
    assert read_json(p) == {"v": 2}
    assert [f.name for f in tmp_path.iterdir()] == ["x.json"]


def test_failed_write_keeps_old_file(tmp_path: Path):
    p = tmp_path / "x.json"
    write_json(p, {"v": 1})
    try:
        write_json(p, {"v": object()})
    except TypeError:
        pass
    assert read_json(p) == {"v": 1}
    assert [f.name for f in tmp_path.iterdir()] == ["x.json"]


def test_written_file_is_world_readable_and_synced(tmp_path: Path, monkeypatch):
    import os
    import stat

    synced = []
    real = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (synced.append(fd), real(fd))[1])
    p = tmp_path / "x.json"
    write_json(p, {"v": 1})
    assert stat.S_IMODE(p.stat().st_mode) == 0o644
    assert synced
