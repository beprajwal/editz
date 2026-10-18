from pathlib import Path

from media import SID, cli_new
from typer.testing import CliRunner

import editz.cli as cli
from editz.candidates import (
    Candidate, CandidatesError, CandidatesFile, SourceAnalysis, candidates_fingerprint, publish_candidates,
)
from editz.cli import app
from editz.project import add_sources, load_project
from editz.status import read_status

runner = CliRunner()


def _cands(fingerprint: str = "") -> CandidatesFile:
    c = Candidate(id=f"{SID}-0005500", rank=1, source=SID, in_s=4, out_s=8, peak_s=5.5, score=0.7,
                  content_type="travel", signals={"look": 0.9}, golden_hour=True, golden_basis="frames",
                  active_yaw=-22.5, keyframes=[])
    s = SourceAnalysis(id=SID, content_type="travel", reason="slow", duration_s=12, weights={"look": 1.0}, windows=1)
    return CandidatesFile(fingerprint=fingerprint, sources=[s], candidates=[c])


def test_candidates_runs_then_skips(tmp_path: Path, monkeypatch):
    root = cli_new(tmp_path)
    calls = []

    def fake(project, cfg):
        calls.append([s.id for s in project.manifest.sources])
        result = _cands(candidates_fingerprint(project, cfg))
        publish_candidates(project, result)
        return result

    monkeypatch.setattr(cli, "run_candidates", fake)
    result = runner.invoke(app, ["candidates", "trip"])
    assert result.exit_code == 0, result.output
    assert f"#1 {SID}-0005500  4-8 s  score 0.700  yaw -22.5  golden hour" in result.output
    assert read_status(root, "candidates").status == "ok"
    result = runner.invoke(app, ["candidates", "trip"])
    assert result.exit_code == 0 and len(calls) == 1
    assert read_status(root, "candidates").status == "skipped"
    assert runner.invoke(app, ["candidates", "trip", "--force"]).exit_code == 0 and len(calls) == 2


def test_adding_a_source_invalidates_candidates(tmp_path: Path, monkeypatch):
    """Reviewer regression B3: after `editz add`, candidates are recomputed with the new clip."""
    root = cli_new(tmp_path)
    calls = []

    def fake(project, cfg):
        calls.append([s.id for s in project.manifest.sources])
        result = _cands(candidates_fingerprint(project, cfg))
        publish_candidates(project, result)
        return result

    monkeypatch.setattr(cli, "run_candidates", fake)
    assert runner.invoke(app, ["candidates", "trip"]).exit_code == 0
    (tmp_path / "more").mkdir()
    (tmp_path / "more" / "VID_20261013_080000_00_001.insv").write_bytes(b"y")
    add_sources(load_project(root.parent, "trip"), [tmp_path / "more"])
    result = runner.invoke(app, ["candidates", "trip"])
    assert result.exit_code == 0, result.output
    assert calls == [[SID], [SID, "VID_20261013_080000_001"]]


def test_changed_config_invalidates_candidates(tmp_path: Path, monkeypatch):
    cli_new(tmp_path)
    calls = []

    def fake(project, cfg):
        calls.append(1)
        result = _cands(candidates_fingerprint(project, cfg))
        publish_candidates(project, result)
        return result

    monkeypatch.setattr(cli, "run_candidates", fake)
    assert runner.invoke(app, ["candidates", "trip"]).exit_code == 0
    cfg = tmp_path / "config.toml"
    cfg.write_text("[candidates]\ntop_n = 5\n")
    monkeypatch.setenv("EDITZ_CONFIG", str(cfg))
    assert runner.invoke(app, ["candidates", "trip"]).exit_code == 0 and len(calls) == 2


def test_candidates_failure(tmp_path: Path, monkeypatch):
    root = cli_new(tmp_path)

    def boom(project, cfg):
        raise CandidatesError("no proxy for x; run `editz proxy trip` first")

    monkeypatch.setattr(cli, "run_candidates", boom)
    result = runner.invoke(app, ["candidates", "trip"])
    assert result.exit_code == 1 and "editz proxy trip" in result.output
    assert read_status(root, "candidates").status == "failed"


def test_candidates_warns_about_a_stale_proxy(tmp_path: Path, monkeypatch):
    cli_new(tmp_path)
    monkeypatch.setattr(cli, "proxy_is_stale", lambda project, cfg, source: True)

    def fake(project, cfg):
        result = _cands(candidates_fingerprint(project, cfg))
        publish_candidates(project, result)
        return result

    monkeypatch.setattr(cli, "run_candidates", fake)
    result = runner.invoke(app, ["candidates", "trip"])
    assert result.exit_code == 0 and "the proxy was made from other inputs" in result.output
    assert "editz proxy trip" in result.output
