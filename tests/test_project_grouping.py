from pathlib import Path

import pytest

from editz.project import ProjectError, check_mountable, collect_files, group_sources, validate_name


def touch(d: Path, *names: str) -> list[Path]:
    d.mkdir(parents=True, exist_ok=True)
    out = []
    for n in names:
        (d / n).write_bytes(b"x")
        out.append((d / n).resolve())
    return out


def test_pairs_lrv_with_insv(tmp_path: Path):
    files = touch(tmp_path, "VID_20261012_101500_00_007.insv", "LRV_20261012_101500_01_007.lrv")
    groups, warnings = group_sources(files)
    assert warnings == []
    (g,) = groups
    assert (g.id, g.kind) == ("VID_20261012_101500_007", "video")
    assert [f.name for f in g.files] == ["VID_20261012_101500_00_007.insv"]
    assert g.lrv.name == "LRV_20261012_101500_01_007.lrv"


def test_dual_stream_insv_grouped_in_lens_order(tmp_path: Path):
    files = touch(tmp_path, "VID_20261012_101500_10_007.insv", "VID_20261012_101500_00_007.insv")
    (g,) = group_sources(files)[0]
    assert [f.name for f in g.files] == ["VID_20261012_101500_00_007.insv", "VID_20261012_101500_10_007.insv"]
    assert g.lrv is None


def test_uppercase_extensions(tmp_path: Path):
    files = touch(tmp_path, "VID_20261012_101500_00_007.INSV", "LRV_20261012_101500_01_007.LRV")
    (g,) = group_sources(files)[0]
    assert g.lrv is not None


def test_different_sequence_numbers_are_different_recordings(tmp_path: Path):
    files = touch(tmp_path, "VID_20261012_101500_00_007.insv", "LRV_20261012_101500_01_008.lrv")
    groups, warnings = group_sources(files)
    assert [g.id for g in groups] == ["VID_20261012_101500_007"]
    assert groups[0].lrv is None
    assert warnings == ["skipping LRV_20261012_101500_01_008.lrv: no matching .insv"]


def test_photo_and_unrecognised_names(tmp_path: Path):
    files = touch(tmp_path, "IMG_20250709_164528_00_005.insp", "my clip.insv")
    groups, _ = group_sources(files)
    assert [(g.id, g.kind) for g in groups] == [("IMG_20250709_164528_005", "photo"), ("my clip", "video")]


def test_collect_files_expands_folder_non_recursively(tmp_path: Path):
    touch(tmp_path / "card", "VID_20261012_101500_00_007.insv", "notes.txt")
    touch(tmp_path / "card" / "sub", "VID_20261012_111500_00_008.insv")
    files = collect_files([tmp_path / "card"])
    assert [f.name for f in files] == ["VID_20261012_101500_00_007.insv"]


def test_collect_files_dedupes(tmp_path: Path):
    (f,) = touch(tmp_path, "VID_20261012_101500_00_007.insv")
    assert collect_files([f, tmp_path]) == [f]


@pytest.mark.parametrize("name", ["clip.mp4", "missing.insv"])
def test_collect_files_rejects(tmp_path: Path, name: str):
    if name.endswith(".mp4"):
        touch(tmp_path, name)
    with pytest.raises(ProjectError):
        collect_files([tmp_path / name])


def test_collect_files_rejects_unmountable_path(tmp_path: Path):
    files = touch(tmp_path / "a,b", "VID_20261012_101500_00_007.insv")
    with pytest.raises(ProjectError, match="','"):
        collect_files(files)


def test_check_mountable_rejects_equals():
    with pytest.raises(ProjectError):
        check_mountable(Path("/x=y/clip.insv"))


@pytest.mark.parametrize("bad", ["", "../x", "a/b", "-x", "a b"])
def test_validate_name_rejects(bad: str):
    with pytest.raises(ProjectError):
        validate_name(bad)


def test_repeated_lens_raises_naming_both_paths(tmp_path: Path):
    a = touch(tmp_path / "a", "VID_20261012_101500_00_007.insv")
    b = touch(tmp_path / "b", "VID_20261012_101500_00_007.insv")
    with pytest.raises(ProjectError) as e:
        group_sources(a + b)
    assert str(a[0]) in str(e.value) and str(b[0]) in str(e.value)


def test_group_without_lens_00_warns(tmp_path: Path):
    files = touch(tmp_path, "VID_20261012_101500_10_007.insv")
    groups, warnings = group_sources(files)
    assert len(groups) == 1
    assert warnings == ["VID_20261012_101500_007: no lens 00 stream (have VID_20261012_101500_10_007.insv)"]


def test_pro_prefix_pairs_with_lrv(tmp_path: Path):
    files = touch(tmp_path, "PRO_VID_20261012_101500_00_007.insv", "PRO_LRV_20261012_101500_01_007.lrv")
    groups, warnings = group_sources(files)
    assert warnings == [] and groups[0].id == "VID_20261012_101500_007" and groups[0].lrv is not None
