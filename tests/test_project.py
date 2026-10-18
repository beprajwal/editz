import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from editz.project import ProjectError, add_sources, create_project, load_project

T1 = datetime(2026, 10, 18, 9, 0, tzinfo=UTC)
T2 = datetime(2026, 10, 19, 9, 0, tzinfo=UTC)


def touch(d: Path, *names: str) -> list[Path]:
    d.mkdir(parents=True, exist_ok=True)
    for n in names:
        (d / n).write_bytes(b"x")
    return [d / n for n in names]


@pytest.fixture
def card(tmp_path: Path) -> Path:
    touch(tmp_path / "card", "VID_20261012_101500_00_007.insv", "LRV_20261012_101500_01_007.lrv")
    return tmp_path / "card"


def test_create_project_links_sources_and_writes_manifest(tmp_path: Path, card: Path):
    root = tmp_path / "projects"
    project, report = create_project(root, "trip", [card], now=lambda: T1)
    assert report.added == ["VID_20261012_101500_007"]
    assert project.root == (root / "trip").resolve()
    link = project.sources_dir / "VID_20261012_101500_00_007.insv"
    assert link.is_symlink() and link.resolve() == (card / "VID_20261012_101500_00_007.insv").resolve()
    data = json.loads(project.manifest_path.read_text())
    assert data["name"] == "trip" and data["version"] == 1
    assert data["sources"] == [{
        "id": "VID_20261012_101500_007",
        "kind": "video",
        "files": ["VID_20261012_101500_00_007.insv"],
        "lrv": "LRV_20261012_101500_01_007.lrv",
        "added_at": "2026-10-18T09:00:00Z",
    }]


def test_create_refuses_existing(tmp_path: Path, card: Path):
    create_project(tmp_path / "p", "trip", [card])
    with pytest.raises(ProjectError, match="already exists"):
        create_project(tmp_path / "p", "trip", [card])


def test_create_refuses_lrv_only(tmp_path: Path):
    (lrv,) = touch(tmp_path / "c", "LRV_20261012_101500_01_007.lrv")
    with pytest.raises(ProjectError, match="no usable sources"):
        create_project(tmp_path / "p", "trip", [lrv])
    assert not (tmp_path / "p" / "trip").exists()


def test_add_new_clip_and_late_lrv(tmp_path: Path):
    (insv,) = touch(tmp_path / "c1", "VID_20261012_101500_00_007.insv")
    project, _ = create_project(tmp_path / "p", "trip", [insv], now=lambda: T1)
    touch(tmp_path / "c1", "LRV_20261012_101500_01_007.lrv")
    touch(tmp_path / "c2", "VID_20261013_080000_00_001.insv")
    report = add_sources(project, [tmp_path / "c1", tmp_path / "c2"], now=lambda: T2)
    assert report.added == ["VID_20261013_080000_001"]
    assert report.lrv_attached == ["VID_20261012_101500_007"]
    reloaded = load_project(tmp_path / "p", "trip")
    assert [s.id for s in reloaded.manifest.sources] == ["VID_20261012_101500_007", "VID_20261013_080000_001"]
    assert reloaded.source("VID_20261013_080000_001").added_at == T2
    assert reloaded.source("VID_20261012_101500_007").lrv == "LRV_20261012_101500_01_007.lrv"


def test_add_same_files_twice_is_unchanged(tmp_path: Path, card: Path):
    project, _ = create_project(tmp_path / "p", "trip", [card])
    report = add_sources(project, [card])
    assert report.added == [] and report.unchanged == ["VID_20261012_101500_007"]


def test_add_conflicting_name_from_other_folder(tmp_path: Path, card: Path):
    project, _ = create_project(tmp_path / "p", "trip", [card])
    (other,) = touch(tmp_path / "other", "VID_20261012_101500_00_007.insv")
    report = add_sources(project, [other])
    assert report.added == []
    assert "different files" in report.warnings[0]


def test_load_by_path_and_missing(tmp_path: Path, card: Path):
    project, _ = create_project(tmp_path / "p", "trip", [card])
    assert load_project(tmp_path / "elsewhere", str(project.root)).name == "trip"
    with pytest.raises(ProjectError, match="no project"):
        load_project(tmp_path / "p", "nope")


def test_host_path_reports_missing_target(tmp_path: Path, card: Path):
    project, _ = create_project(tmp_path / "p", "trip", [card])
    (card / "VID_20261012_101500_00_007.insv").unlink()
    with pytest.raises(ProjectError, match="drive mounted"):
        project.host_path("VID_20261012_101500_00_007.insv")


def test_source_lookup_error_lists_known(tmp_path: Path, card: Path):
    project, _ = create_project(tmp_path / "p", "trip", [card])
    with pytest.raises(ProjectError, match="VID_20261012_101500_007"):
        project.source("nope")
