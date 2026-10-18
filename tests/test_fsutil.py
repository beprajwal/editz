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
