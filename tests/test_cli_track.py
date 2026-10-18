from pathlib import Path

from media import SID, cli_new
from typer.testing import CliRunner

import editz.cli as cli
from editz.cli import app
from editz.track import SubjectTrack, TrackFile, TrackInput, TrackSample
from editz.vision import VisionMissing

runner = CliRunner()


def _input(space: str, ref: str) -> TrackInput:
    return TrackInput(space=space, source=SID, ref=ref, args=[], t0=0.0, duration_s=4.0, stabilization={},
                      fingerprint=ref)


def _patch_inputs(monkeypatch):
    monkeypatch.setattr(cli, "proxy_input", lambda project, sid: _input("proxy", "proxy"))
    monkeypatch.setattr(cli, "stitched_input", lambda project, key: _input("stitched", key))


def test_track_prints_primary(tmp_path: Path, monkeypatch):
    cli_new(tmp_path)
    _patch_inputs(monkeypatch)
    samples = [TrackSample(t=t, yaw=y, pitch=0, w_deg=10, h_deg=20, conf=0.9) for t, y in ((0, -10), (0.2, 5), (0.4, 12))]
    seen = {}

    def fake(project, inp, cfg, from_s, to_s):
        seen.update(space=inp.space, ref=inp.ref, from_s=from_s, to_s=to_s)
        tf = TrackFile(space=inp.space, input=inp.ref, input_fingerprint=inp.ref, stabilization={}, source=SID,
                       from_s=0, to_s=1, fps=5, model="yolo26n.pt", views=[], primary=7,
                       tracks=[SubjectTrack(id=7, label="person", score=3.0, samples=samples)])
        return tf, tmp_path / "t.json"

    monkeypatch.setattr(cli, "run_track", fake)
    result = runner.invoke(app, ["track", "trip", SID, "--from", "1.5", "--to", "4"])
    assert result.exit_code == 0, result.output
    assert seen == {"space": "proxy", "ref": "proxy", "from_s": 1.5, "to_s": 4.0}
    assert "primary #7 person: 3 samples, yaw -10..12 (proxy)" in result.output
    result = runner.invoke(app, ["track", "trip", "--stitched", "0123456789abcdef"])
    assert result.exit_code == 0, result.output
    assert seen["space"] == "stitched" and seen["ref"] == "0123456789abcdef"
    assert "(stitched)" in result.output


def test_track_needs_exactly_one_input(tmp_path: Path):
    cli_new(tmp_path)
    for args in (["track", "trip"], ["track", "trip", SID, "--stitched", "abc"]):
        result = runner.invoke(app, args)
        assert result.exit_code == 1 and "either a source id" in result.output


def test_track_without_vision_extra(tmp_path: Path, monkeypatch):
    cli_new(tmp_path)
    _patch_inputs(monkeypatch)

    def missing(project, inp, cfg, from_s, to_s):
        raise VisionMissing("editz track needs the vision extra: run `uv sync --extra vision`")

    monkeypatch.setattr(cli, "run_track", missing)
    result = runner.invoke(app, ["track", "trip", SID])
    assert result.exit_code == 1 and "uv sync --extra vision" in result.output


def test_track_prints_a_circular_yaw_range(tmp_path: Path, monkeypatch):
    cli_new(tmp_path)
    _patch_inputs(monkeypatch)
    samples = [TrackSample(t=t, yaw=y, pitch=0, w_deg=10, h_deg=20, conf=0.9)
               for t, y in ((0, 170), (0.2, 180), (0.4, -175), (0.6, -170))]

    def fake(project, inp, cfg, from_s, to_s):
        tf = TrackFile(space=inp.space, input=inp.ref, input_fingerprint=inp.ref, stabilization={}, source=SID,
                       from_s=0, to_s=1, fps=5, model="m", views=[], primary=1, seam_yaw=0.0,
                       tracks=[SubjectTrack(id=1, label="person", score=3.0, samples=samples)])
        return tf, tmp_path / "t.json"

    monkeypatch.setattr(cli, "run_track", fake)
    result = runner.invoke(app, ["track", "trip", SID])
    assert "yaw 170..-170 (across +-180)" in result.output
