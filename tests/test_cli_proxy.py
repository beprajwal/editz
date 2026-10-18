from pathlib import Path

from media import SID, cli_new
from typer.testing import CliRunner

import editz.cli as cli
from editz.cli import app
from editz.proxy import ProxyError, ProxyMeta
from editz.status import read_status

runner = CliRunner()


def test_proxy_prints_and_records_ok(tmp_path: Path, monkeypatch):
    root = cli_new(tmp_path)
    meta = ProxyMeta(source=SID, via="lrv", layout="dfisheye", width=1920, height=960, fps=29.97, duration_s=12.5)
    monkeypatch.setattr(cli, "run_proxy", lambda project, cfg, force, on_progress: ([meta], []))
    result = runner.invoke(app, ["proxy", "trip"])
    assert result.exit_code == 0, result.output
    assert f"{SID}: 1920x960 29.97 fps 12.5 s (LRV dfisheye)" in result.output
    insv = ProxyMeta(source=SID, via="insv", layout="two_streams", width=1920, height=960, fps=25, duration_s=24.44)
    monkeypatch.setattr(cli, "run_proxy", lambda project, cfg, force, on_progress: ([insv], []))
    assert "(INSV two_streams)" in runner.invoke(app, ["proxy", "trip"]).output
    assert read_status(root, "proxy").status == "ok"


def test_proxy_up_to_date_is_skipped(tmp_path: Path, monkeypatch):
    root = cli_new(tmp_path)
    monkeypatch.setattr(cli, "run_proxy", lambda project, cfg, force, on_progress: ([], []))
    result = runner.invoke(app, ["proxy", "trip"])
    assert result.exit_code == 0 and "proxies up to date" in result.output
    assert read_status(root, "proxy").status == "skipped"


def test_proxy_failure_exits_1(tmp_path: Path, monkeypatch):
    root = cli_new(tmp_path)

    def boom(project, cfg, force, on_progress):
        raise ProxyError("no GL")

    monkeypatch.setattr(cli, "run_proxy", boom)
    result = runner.invoke(app, ["proxy", "trip"])
    assert result.exit_code == 1 and "no GL" in result.output
    assert read_status(root, "proxy").status == "failed"


def test_preview_view_builds_view(tmp_path: Path, monkeypatch):
    cli_new(tmp_path)
    seen = {}

    def fake(project, sid, t, view, out):
        seen.update(sid=sid, t=t, view=view, out=out)
        return tmp_path / "x.png"

    monkeypatch.setattr(cli, "render_preview", fake)
    result = runner.invoke(app, ["preview-view", "trip", SID, "--t", "3.5", "--yaw", "190", "--pitch", "-10",
                                 "--fov", "80", "--size", "1080x1920"])
    assert result.exit_code == 0, result.output
    assert result.output.strip() == str(tmp_path / "x.png")
    v = seen["view"]
    assert (seen["sid"], seen["t"], v.yaw, v.pitch, v.fov, v.width, v.height) == (SID, 3.5, -170, -10, 80, 1080, 1920)


def test_preview_view_rejects_bad_size_and_source(tmp_path: Path):
    cli_new(tmp_path)
    assert "size must look like" in runner.invoke(app, ["preview-view", "trip", SID, "-t", "1", "--size", "big"]).output
    result = runner.invoke(app, ["preview-view", "trip", "nope", "-t", "1"])
    assert result.exit_code == 1 and "no source 'nope'" in result.output
