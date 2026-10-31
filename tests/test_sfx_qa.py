"""Audio QA of the sfx bus (#95)."""
import numpy as np
import pytest

from editz import sfxqa
from editz.agents.qa import static_issues
from editz.sfxbus import BusCue

T = np.arange(12 * 48000) / 48000


def cue(index, start, seconds, peak=0.1, ref="whoosh-air@1#" + "a" * 64):
    return BusCue(index, ref, start + peak, "peak", start, seconds, 0.0, 0.0, False, np.zeros((2, 1)), peak)


def stereo(x):
    return np.stack([x, x])


def test_k_weighting_matches_bs1770():
    tone = stereo(0.1 * np.sin(2 * np.pi * 997 * T))
    assert sfxqa.short_term(sfxqa.k_weighted_power(tone), 6.0) == pytest.approx(-20.0, abs=0.05)
    low = stereo(0.1 * np.sin(2 * np.pi * 40 * T))  # K-weighting discounts the lows
    assert sfxqa.short_term(sfxqa.k_weighted_power(low), 6.0) < -21.5
    assert sfxqa.short_term(sfxqa.k_weighted_power(np.zeros((2, 4800))), 0.05) == sfxqa.SILENT_LUFS


def test_loud_cues_and_mud_are_issues():
    music = stereo(0.05 * np.sin(2 * np.pi * 997 * T))  # about -26 LUFS
    bus = np.zeros((2, len(T)))
    bus[:, 96000:110400] = 0.9 * np.sin(2 * np.pi * 997 * T[:14400])  # a loud blast at 2 s
    bus[:, 384000:403200] = 0.02 * np.sin(2 * np.pi * 997 * T[:19200])  # a quiet tick at 8 s
    cues = [cue(0, 2.0, 0.3), cue(1, 2.05, 0.3), cue(2, 8.0, 0.4), cue(3, 8.3, 1.0)]
    report = sfxqa.check(cues, bus, music, 12.0)
    rows = report["loudness"]
    assert rows[0]["over_music_lu"] > 6 and rows[2]["over_music_lu"] < 0
    assert report["bus_max_short_term_lufs"] == pytest.approx(rows[0]["short_term_lufs"], abs=0.5)
    assert report["overlaps"] == [{"a": 0, "b": 1, "from_s": 2.05, "to_s": 2.3, "share": pytest.approx(0.833, abs=1e-3)}]
    texts = [i["issue"] for i in report["issues"]]
    assert any("louder than the music" in t and "at 2.10s" in t for t in texts)
    assert any("overlap 83%" in t for t in texts) and len(texts) == 3  # cues 0 and 1 both too loud, and their overlap
    quiet = sfxqa.check(cues[2:], bus, music, 12.0)
    assert quiet["issues"] == [] and quiet["overlaps"] == []  # 8.3-8.4 s is 25% of the tick
    decaying = [cue(0, 2.0, 1.2), cue(1, 2.5, 0.4)]
    decaying[0] = decaying[0].__class__(**{**decaying[0].__dict__, "body": (0.0, 0.3)})  # an impact's body
    assert sfxqa.check(decaying, bus, music, 12.0)["overlaps"] == []  # a whoosh over its tail is not mud
    assert sfxqa.check(cues, bus, None, 12.0)["loudness"][0]["over_music_lu"] is None


def test_qa_agent_gets_the_sfx_issues():
    report = {"beats": {"ok": True, "cuts": []}, "music": {}, "duration_s": 10.0, "fits": {},
              "sfx": {"qa": {"issues": [{"time_s": 2.1, "issue": "sfx whoosh-air@1 at 2.10s is 7.0 LU louder"}]}}}
    (issue,) = [i for i in static_issues(report) if "sfx" in i.issue]
    assert (issue.stage, issue.severity, issue.time_s) == ("director", "minor", 2.1)
    assert static_issues(report, aspect="1:1") == []  # the audio is the same in every format
