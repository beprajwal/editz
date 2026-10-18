from pathlib import Path

from editz.project import create_project
from editz.runtime import Mount
from editz.sdkrun import explain_exit, json_lines, last_result, layout_for


def _project(tmp_path: Path):
    for d, names in {
        "a": ["VID_20261012_101500_00_007.insv", "VID_20261012_101500_10_007.insv", "LRV_20261012_101500_01_007.lrv"],
        "b": ["VID_20261013_080000_00_001.insv"],
    }.items():
        (tmp_path / d).mkdir()
        for n in names:
            (tmp_path / d / n).write_bytes(b"x")
    project, _ = create_project(tmp_path / "projects", "trip", [tmp_path / "a", tmp_path / "b"])
    return project


def test_layout_mounts_source_dirs_readonly_and_project_rw(tmp_path: Path):
    project = _project(tmp_path)
    layout = layout_for(project, project.manifest.sources)
    a, b = (tmp_path / "a").resolve(), (tmp_path / "b").resolve()
    assert layout.mounts == (
        Mount(a, "/src/0", readonly=True),
        Mount(b, "/src/1", readonly=True),
        Mount(project.root, "/project"),
    )
    assert layout.guest(a / "VID_20261012_101500_10_007.insv") == "/src/0/VID_20261012_101500_10_007.insv"
    assert layout.guest(b / "VID_20261013_080000_00_001.insv") == "/src/1/VID_20261013_080000_00_001.insv"
    assert a / "LRV_20261012_101500_01_007.lrv" not in layout.host_to_guest


def test_layout_include_lrv(tmp_path: Path):
    project = _project(tmp_path)
    layout = layout_for(project, project.manifest.sources[:1], include_lrv=True)
    assert (tmp_path / "a").resolve() / "LRV_20261012_101500_01_007.lrv" in layout.host_to_guest


def test_project_guest_path(tmp_path: Path):
    project = _project(tmp_path)
    layout = layout_for(project, [])
    assert layout.project_guest(project, project.root / "telemetry" / "x" / "raw") == "/project/telemetry/x/raw"


def test_json_lines_skips_noise():
    text = '[1/6] Fetching image\n{"progress": 10}\nnot json {\n{"ok": true, "frames": 3}\n{broken\n'
    assert json_lines(text) == [{"progress": 10}, {"ok": True, "frames": 3}]
    assert last_result(text) == {"ok": True, "frames": 3}
    assert last_result('{"progress": 1}\n') is None


def test_explain_exit():
    assert "memory" in explain_exit(137)
    assert explain_exit(2) == "exit 2"


def test_explain_exit_timeout_and_missing():
    assert "timed out" in explain_exit(124)
    assert "shim missing" in explain_exit(127)


def test_parse_line():
    from editz.sdkrun import parse_line

    assert parse_line(' {"a": 1} ') == {"a": 1}
    assert parse_line("[1/6] hi") is None and parse_line("{bad") is None and parse_line("{}") == {}


def test_guest_unknown_path_is_project_error(tmp_path: Path):
    import pytest

    from editz.project import ProjectError

    layout = layout_for(_project(tmp_path), [])
    with pytest.raises(ProjectError, match="not mounted"):
        layout.guest(tmp_path / "nope")


def test_layout_bad_root_chars_is_project_error(tmp_path: Path):
    import pytest

    from editz.project import ProjectError

    project = _project(tmp_path)
    moved = project.root.parent / "we=ird"
    project.root.rename(moved)
    project.root = moved
    with pytest.raises(ProjectError, match="','|'='"):
        layout_for(project, [])


def test_capture_runner_reexported():
    import editz.proc
    import editz.sdkrun

    assert editz.sdkrun.CaptureRunner is editz.proc.CaptureRunner
