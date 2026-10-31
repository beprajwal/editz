"""The sfx bus (#94), its master integration and the auto-sfx pass (#93)."""
import json
import subprocess
from pathlib import Path

import numpy as np
import pytest
from media import SID, needs_ffmpeg

from editz import sfx, sfxbus
from editz.audio import loudness, mix_graph, render_mix, render_stem
from editz.config import SfxConfig
from editz.edit import MusicCue, ReelPlan
from editz.sfxcue import PlacedCue, auto_cues


def plan(clips, **over) -> ReelPlan:
    return ReelPlan.model_validate_json(json.dumps({"version": 1, "clips": clips,
                                                    "music": {"track": "click", "start_s": 2.0}, **over}))


CLIPS = [{"id": "a", "source": SID, "in_s": 0.0, "out_s": 2.0},
         {"id": "b", "source": SID, "in_s": 3.0, "out_s": 6.0, "transition": {"type": "dissolve"},
          "speed": [{"from_s": 3.0, "to_s": 4.0, "speed": 0.4}], "effects": {"flash": True}},
         {"id": "c", "source": SID, "in_s": 6.0, "out_s": 8.0, "transition": {"type": "whip"}},
         {"id": "d", "source": SID, "in_s": 9.0, "out_s": 10.0, "transition": {"type": "cut"},
          "speed": [{"from_s": 9.2, "to_s": 9.5, "speed": 0.5}, {"from_s": 9.5, "to_s": 10.0, "speed": 2.0}]}]


def test_auto_cues_follow_the_edit():
    p = plan(CLIPS)
    cues = auto_cues(p, "subtle", drops=[1.0, 5.0, 9.0, 60.0])
    got = [(c.sound.ref, c.at, c.align, c.gain_db) for c in cues]
    assert got == [("whoosh-air@1", "cut:b", "end", -5.0),  # into a flash: the whoosh ends where the impact starts
                   ("impact-sub@1", "cut:b", "start", -6.0),
                   ("riser-soft@1", "ramp:b", "end", -8.0),
                   ("whoosh-low@1", "cut:c", "peak", -2.0),  # a whip gets the low whoosh, a little louder
                   ("riser-soft@1", "ramp:d:2", "end", -8.0),  # 1x -> 0.5x -> 2x: the ramp ends at change 2
                   ("impact-sub@1", "drop:1", "start", -6.0)]  # subtle: the first drop in the reel only
    assert all(c.auto for c in cues)
    bold = auto_cues(p, "bold", drops=[1.0, 5.0, 9.0, 60.0])
    assert [c.at for c in bold if c.at.startswith("drop")] == ["drop:1", "drop:2"]  # 60 s is past the reel
    assert {c.gain_db for c in bold if c.sound.ref == "whoosh-air@1"} == {-1.0}
    assert auto_cues(p, "off", drops=[5.0]) == []
    assert auto_cues(plan(CLIPS[:1]), "subtle") == []  # a plain plan stays plain (no assets, no expansion)
    full = plan(CLIPS, sfx=[{"sound": {"ref": "swish@1"}, "at": float(i % 5)} for i in range(58)])
    assert len(auto_cues(full, "bold", drops=[5.0])) == 2  # at most 60 cues


def test_expansion_writes_auto_cues_and_pins_them(tmp_path):
    from editz.assetlib.expand import expand_plan
    from editz.assetlib.store import Library
    lib = Library(tmp_path / "lib")
    p = plan(CLIPS, sfx=[{"sound": {"ref": "hit-snap@1"}, "at": "cut:c"}])
    out = expand_plan(p, lib, auto_sfx="subtle", drops=[5.0])
    assert [c.at for c in out.plan.sfx][:2] == ["cut:c", "cut:b"] and not out.plan.sfx[0].auto
    assert all("#" in c.sound.ref for c in out.plan.sfx)
    assert [c.sound.params for c in out.plan.sfx if c.sound.ref.startswith("riser-soft@1#")] == [{"len_beats": 2.0}] * 2
    assert set(out.lock.assets) == {"hit-snap@1", "whoosh-air@1", "impact-sub@1", "riser-soft@1", "whoosh-low@1"}
    assert len(p.sfx) == 1  # the authored plan is unchanged
    lib.review(lib.get("whoosh-low@1").ref, "rejected")
    again = expand_plan(p, lib, auto_sfx="subtle", drops=[5.0])
    assert "whoosh-low@1" not in again.lock.assets  # a rejected automatic sound is left out, not an error


def _cue(index, t, align, ref="x@1", auto=False, gain=0.0, pan=0.0):
    from editz.edit import SfxCue
    c = SfxCue.model_validate({"sound": {"ref": ref}, "at": t, "align": align, "gain_db": gain, "pan": pan,
                               "auto": auto})
    return PlacedCue(index, c, t)


class Asset:
    def __init__(self, name):
        from editz.assetlib.builtins import builtin_asset
        self.manifest, self._payload = builtin_asset(name)

    def payload(self):
        return self._payload


def test_bus_places_cues_sample_accurately(tmp_path):
    assets = {"x@1": Asset("hit-snap"), "y@1": Asset("riser-soft")}
    cues = sfxbus.render_cues([_cue(0, 1.0, "start"), _cue(1, 2.0, "end", "y@1", gain=-6.0, pan=1.0),
                               _cue(2, 0.5, "end", "y@1")], assets, tmp_path / "cache", bpm=120)
    hit, riser, early = cues
    assert hit.start_s == 1.0 and riser.end_s == pytest.approx(2.0) and riser.seconds == 1.0  # 2 beats at 120
    assert early.start_s < 0  # its head is cut off
    bus = sfxbus.mix_bus(cues, 3.0)
    assert bus.shape == (2, 144000)
    onset = int(np.argmax(np.abs(bus[0, 48000 - 100:48000 + 2000]) > 1e-4)) + 48000 - 100
    assert 0 <= onset - 48000 <= 96  # the snap starts on its sample (inside its 2 ms ease-in)
    assert float(np.abs(bus[0, 60000:96000]).max()) < 0.5 * float(np.abs(bus[1, 60000:96000]).max())  # panned right
    assert not bus[:, 96000:].any() or float(np.abs(bus[:, 96100:]).max()) < 1e-6  # the riser ends at 2.0 s
    lift = sfxbus.write_bus(bus * 4, tmp_path / "sfx.wav")
    assert lift > 0 and float(np.abs(sfx.read_wav(tmp_path / "sfx.wav")).max()) <= 0.99 + 1e-6
    assert sfxbus.write_bus(bus, tmp_path / "b.wav") == 0.0


def test_mix_graph_shape():
    g = mix_graph(MusicCue.model_validate({"track": "t", "start_s": 1.0}), 6.0, -3.5, SfxConfig(), 1.25)
    assert g.startswith("[0:a]atrim=start=1:duration=6") and "volume=-3.500dB,apad" in g
    assert "[1:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,volume=1.250dB,alimiter=limit=0.50119" in g
    assert "volume=-3.500dB,apad=pad_dur=0.5[bed]" in g
    assert "[bed][sc]sidechaincompress=threshold=0.025119:ratio=3:attack=5:release=220[duck]" in g
    assert g.endswith("[duck][fx]amix=inputs=2:duration=first:dropout_transition=0,volume=2,"
                      "atrim=duration=6.000000,asetpts=PTS-STARTPTS")


def _tone(path: Path, seconds=8.0, hz=200):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency={hz}:duration={seconds}",
                    "-ac", "2", "-ar", "44100", str(path)], check=True)
    return path


def _decode(path: Path) -> np.ndarray:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", "48000", "-f", "f32le", "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.float32).astype(float)


def _band_db(x: np.ndarray, hz: float) -> float:
    spec = np.abs(np.fft.rfft(x * np.hanning(len(x))))
    f = np.fft.rfftfreq(len(x), 1 / 48000)
    return 20 * np.log10(spec[(f > hz - 20) & (f < hz + 20)].max() + 1e-12)


@needs_ffmpeg
def test_mix_masters_to_target_and_ducks_the_music(tmp_path):
    track = _tone(tmp_path / "tone.wav")
    bus = np.zeros((2, 6 * 48000))
    rng = np.random.default_rng(1)
    bus[:, 3 * 48000:5 * 48000] = rng.standard_normal(2 * 48000) * 0.3  # 2 s of loud noise from 3 s
    bus[:, 3 * 48000:5 * 48000] -= np.convolve(bus[0, 3 * 48000:5 * 48000], np.ones(50) / 50, "same")  # no lows
    (tmp_path / "sfx.wav").write_bytes(sfx.wav_bytes(np.clip(bus, -0.99, 0.99)))
    out = tmp_path / "mix.m4a"
    music = MusicCue.model_validate({"track": "t", "start_s": 0.5, "fade_out_s": 0.0})
    report = render_mix(track, music, 6.0, tmp_path / "sfx.wav", out, -14.0, -1.0, 192, SfxConfig())
    measured = loudness(out)
    assert measured["lufs"] == pytest.approx(-14.0, abs=1.0) and measured["true_peak"] <= -1.0
    assert report["lufs_out"] == measured["lufs"] and report["bed_gain_db"] == pytest.approx(-20 - report["bed_lufs_in"], abs=0.01)
    x = _decode(out)
    assert len(x) == pytest.approx(6 * 48000, abs=1100)
    before, during = _band_db(x[48000:2 * 48000], 200), _band_db(x[int(3.5 * 48000):int(4.5 * 48000)], 200)
    assert during < before - 3  # the 200 Hz bed is sidechain-ducked under the bus
    stem = tmp_path / "stem.m4a"
    st = render_stem(tmp_path / "sfx.wav", stem, report["gain_db"], -1.0, 192, SfxConfig(), duration_s=6.0)
    assert st["true_peak_out"] <= -1.0 and loudness(stem)["true_peak"] <= -1.0
    s = _decode(stem)
    assert np.sqrt(np.mean(s[48000:2 * 48000] ** 2)) < 1e-3 < np.sqrt(np.mean(s[3 * 48000 + 4800:5 * 48000 - 4800] ** 2))
