"""A reel with sound effects, through compose and export (#93, #94)."""
import hashlib
import json
import subprocess
from pathlib import Path

import numpy as np
import pytest
from media import SID, needs_ffmpeg
from test_compose import cfg_for, reel

from editz import sfx
from editz.compose import PlanProblem, run_compose
from editz.export import run_export
from editz.mediainfo import ffprobe_json

CLIPS = [{"id": "a", "source": SID, "frames": [0, 20]},
         {"id": "b", "source": SID, "frames": [40, 60], "transition": {"type": "dissolve", "frames": 6},
          "effects": {"flash": True}}]
CUE = {"sound": {"ref": "hit-snap@1"}, "at": "beat:7", "align": "start", "gain_db": -3.0, "pan": 0.4}


def _rms_db(path: Path, t0: float, t1: float) -> float:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a:0", "-ac", "1", "-ar", "48000",
                          "-f", "f32le", "-"], capture_output=True, check=True).stdout
    a = np.frombuffer(raw, np.float32)[int(t0 * 48000):int(t1 * 48000)].astype(float)
    return 20 * np.log10(np.sqrt(np.mean(a ** 2)) + 1e-12)


@needs_ffmpeg
def test_sfx_through_compose_and_export(tmp_path: Path):
    cfg = cfg_for(tmp_path)
    project, _ = reel(tmp_path, CLIPS, cfg, sfx=[CUE])
    report = run_compose(project, 1, cfg)
    folder = project.root / "reels/1"
    expanded = json.loads((folder / "plan.expanded.json").read_text())
    assert [(c["sound"]["ref"].split("#")[0], c["at"], c["auto"]) for c in expanded["sfx"]] == [
        ("hit-snap@1", "beat:7", False), ("whoosh-air@1", "cut:b", True), ("impact-sub@1", "cut:b", True),
        ("impact-sub@1", "drop:1", True)]  # the click's drop (8 s) is past this 5 s reel: never placed
    assert json.loads((folder / "plan.json").read_text())["sfx"] == [CUE]  # the authored plan is untouched
    cues = report["sfx"]["cues"]
    assert [(c["ref"].split("#")[0], c["at_s"]) for c in cues[:2]] == [("whoosh-air@1", 2.0), ("impact-sub@1", 2.0)]
    assert cues[2]["ref"].startswith("hit-snap@1#") and cues[2]["at_s"] == pytest.approx(3.5, abs=0.02)  # 7th beat
    assert cues[2]["start_s"] == cues[2]["at_s"] and cues[0]["end_s"] == pytest.approx(2.0)  # whoosh into the flash
    gen = Path(report["draft"]).parent
    qa = report["sfx"]["qa"]
    assert [r["index"] for r in qa["loudness"]] == [c["index"] for c in cues]
    assert all(r["music_short_term_lufs"] is not None for r in qa["loudness"])
    assert qa["overlaps"] == []  # the whoosh's body ends where the impact's begins
    from editz.agents.review import draft_page
    page = draft_page(tmp_path / "review" / "reel-1.html", "p", 1, Path(report["draft"]), report, [], None, [])
    assert "<h2>Sound effects</h2><audio controls src='" in page.read_text() and "sfx.wav" in page.read_text()
    bus = sfx.read_wav(gen / "sfx.wav")
    assert bus.shape == (2, round(report["duration_s"] * 48000))
    music = report["music"]
    assert music["draft_lufs"] == pytest.approx(-14.0, abs=1.0) and music["draft_true_peak"] <= -1.0
    assert music["bed_gain_db"] == pytest.approx(cfg.sfx.bed_lufs - music["bed_lufs_in"], abs=0.01)

    again = run_compose(project, 1, cfg, force=True)  # same plan: the same bus, sample for sample
    digest = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
    assert digest(Path(again["draft"]).parent / "sfx.wav") == digest(gen / "sfx.wav")
    assert run_compose(project, 1, cfg)["cached"]

    result = run_export(project, 1, cfg)
    out = Path(result["dir"])
    for name, entry in result["platforms"].items():
        checks = entry["checks"]
        assert all(c["ok"] for c in checks["file"].values()), (name, checks["file"])
        assert all(c["ok"] for c in checks["silent"].values()), (name, checks["silent"])
        assert "loudness" not in checks["silent"] and checks["silent"]["true_peak"]["got"] <= -1.0
        streams = ffprobe_json(out / entry["silent"])["streams"]
        assert [s["codec_type"] for s in streams] == ["video", "audio"]  # decision 8: the sfx stay
        quiet, music = _rms_db(out / entry["silent"], 0.3, 1.2), _rms_db(out / entry["file"], 0.3, 1.2)
        assert quiet < -60 < music  # no cue before 1.2 s: the twin is silent there, the file has the music
    cue = (out / "audio_cue.txt").read_text()
    assert "sfx: 3 sound effect(s) stay on the *_silent.mp4 files" in cue and "hit-snap@1 (start, -3 dB)" in cue


@needs_ffmpeg
def test_auto_sfx_off_and_bad_anchors(tmp_path: Path):
    cfg = cfg_for(tmp_path)
    cfg.sfx.auto = "off"
    project, _ = reel(tmp_path, CLIPS, cfg)
    report = run_compose(project, 1, cfg)
    assert "sfx" not in report and not (Path(report["draft"]).parent / "sfx.wav").exists()
    plan_path = project.root / "reels/1/plan.json"
    plan = json.loads(plan_path.read_text())
    plan["sfx"] = [{**CUE, "at": "beat:99"}]
    plan_path.write_text(json.dumps(plan))
    with pytest.raises(PlanProblem, match="not on this reel"):
        run_compose(project, 1, cfg)
