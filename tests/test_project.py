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
        "key": "video:20261012_101500_007",
        "sizes": {"VID_20261012_101500_00_007.insv": 1, "LRV_20261012_101500_01_007.lrv": 1},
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


def test_add_extends_recording_with_new_stream(tmp_path: Path):
    (a,) = touch(tmp_path / "c", "VID_20261012_101500_00_007.insv")
    project, _ = create_project(tmp_path / "p", "trip", [a], now=lambda: T1)
    touch(tmp_path / "c", "VID_20261012_101500_10_007.insv")
    report = add_sources(project, [tmp_path / "c"], now=lambda: T2)
    assert report.extended == ["VID_20261012_101500_007"] and report.warnings == []
    assert project.source("VID_20261012_101500_007").files == [
        "VID_20261012_101500_00_007.insv", "VID_20261012_101500_10_007.insv"]
    assert (project.sources_dir / "VID_20261012_101500_10_007.insv").is_symlink()
    assert load_project(tmp_path / "p", "trip").source("VID_20261012_101500_007").files[1].endswith("10_007.insv")


def test_add_lrv_only_attaches_to_existing_recording(tmp_path: Path):
    (a,) = touch(tmp_path / "c", "VID_20261012_101500_00_007.insv")
    project, _ = create_project(tmp_path / "p", "trip", [a])
    (lrv,) = touch(tmp_path / "d", "LRV_20261012_101500_01_007.lrv")
    report = add_sources(project, [lrv])
    assert report.lrv_attached == ["VID_20261012_101500_007"] and report.warnings == []
    assert project.source("VID_20261012_101500_007").lrv == "LRV_20261012_101500_01_007.lrv"
    (stray,) = touch(tmp_path / "d", "LRV_20261012_130000_01_009.lrv")
    assert "no matching .insv" in add_sources(project, [stray]).warnings[0]


def test_add_warns_and_continues_on_missing_target(tmp_path: Path):
    (a,) = touch(tmp_path / "c1", "VID_20261012_101500_00_007.insv")
    project, _ = create_project(tmp_path / "p", "trip", [a])
    a.unlink()
    touch(tmp_path / "c3", "VID_20261012_101500_00_007.insv", "VID_20261012_101500_10_007.insv")
    touch(tmp_path / "c2", "VID_20261013_080000_00_001.insv")
    report = add_sources(project, [tmp_path / "c3", tmp_path / "c2"])
    assert report.added == ["VID_20261013_080000_001"]
    assert "editz relink" in report.warnings[0]


def test_relink_repoints_missing_targets(tmp_path: Path):
    from editz.project import relink

    (a,) = touch(tmp_path / "old", "VID_20261012_101500_00_007.insv")
    project, _ = create_project(tmp_path / "p", "trip", [tmp_path / "old"])
    a.unlink()
    touch(tmp_path / "new", "VID_20261012_101500_00_007.insv")
    relinked, missing = relink(project, [tmp_path / "new"])
    assert relinked == ["VID_20261012_101500_00_007.insv"] and missing == []
    assert project.host_path("VID_20261012_101500_00_007.insv").parent == (tmp_path / "new").resolve()
    (tmp_path / "new" / "VID_20261012_101500_00_007.insv").unlink()
    assert relink(project, [tmp_path / "new"]) == ([], ["VID_20261012_101500_00_007.insv"])


def test_load_path_without_manifest_says_no_project(tmp_path: Path):
    with pytest.raises(ProjectError, match="no project at"):
        load_project(tmp_path / "p", str(tmp_path / "nowhere"))


def test_no_project_hint_only_for_names(tmp_path: Path):
    with pytest.raises(ProjectError) as e:
        load_project(tmp_path, str(tmp_path / "x"))
    assert "editz new" not in str(e.value)
    with pytest.raises(ProjectError, match="editz new nope"):
        load_project(tmp_path, "nope")


def test_relink_warns_on_duplicates_and_refuses_size_mismatch(tmp_path: Path):
    from editz.project import relink

    (a,) = touch(tmp_path / "old", "VID_20261012_101500_00_007.insv")
    project, _ = create_project(tmp_path / "p", "trip", [tmp_path / "old"])
    a.unlink()
    (n1,) = touch(tmp_path / "n1", "VID_20261012_101500_00_007.insv")
    n1.write_bytes(b"different size")
    touch(tmp_path / "n2", "VID_20261012_101500_00_007.insv")
    warns: list[str] = []
    relinked, missing = relink(project, [tmp_path / "n1", tmp_path / "n2"], warns)
    assert relinked == [] and missing == ["VID_20261012_101500_00_007.insv"]
    assert any("also found" in w for w in warns) and any("expected 1" in w for w in warns)
    warns.clear()
    relinked, _ = relink(project, [tmp_path / "n2"], warns)
    assert relinked == ["VID_20261012_101500_00_007.insv"]


def test_old_manifest_without_sizes_still_loads(tmp_path: Path, card: Path):
    project, _ = create_project(tmp_path / "p", "trip", [card])
    data = json.loads(project.manifest_path.read_text())
    for s in data["sources"]:
        del s["sizes"]
    project.manifest_path.write_text(json.dumps(data))
    assert load_project(tmp_path / "p", "trip").manifest.sources[0].sizes == {}
