import hashlib
import json

import numpy as np
import pytest

from editz import sfx
from editz.assetlib.builtins import SOUNDS, builtin_asset
from editz.assetlib.models import resolve_params


def patch(nodes, out, **kw):
    return sfx.parse_patch({"length": kw.pop("length", 0.5), "nodes": nodes, "out": out, **kw})


NOISE = {"id": "n", "node": "noise", "params": {"color": "pink"}}


def sha(r):
    return hashlib.sha256(r.samples.tobytes()).hexdigest()


def test_sample_exact_lengths_in_seconds_and_beats():
    assert sfx.render(patch([NOISE], "n", length=0.3), {}).frames == 14400
    p = patch([NOISE], "n", length={"param": "len_beats"}, length_unit="beats")
    assert sfx.render(p, {"len_beats": 2}, bpm=100).frames == round(2 * 0.6 * 48000)
    assert sfx.render(p, {"len_beats": 1.5}, bpm=128).frames == round(1.5 * 60 / 128 * 48000)
    assert sfx.render(p, {"len_beats": 1}).frames == 24000  # no tempo: 120 BPM


def test_seeded_noise_is_deterministic_and_seed_dependent():
    p = patch([NOISE], "n")
    a, b, c = (sfx.render(p, {}, seed=s) for s in (7, 7, 8))
    assert sha(a) == sha(b) != sha(c)
    assert sfx.seed_for("ab" * 32, 0) == sfx.seed_for("ab" * 32, 0) != sfx.seed_for("ab" * 32, 1)


def test_output_is_safe_normalised_and_dc_free():
    loud = patch([{"id": "o", "node": "osc", "params": {"wave": "square", "freq": 3000}},
                  {"id": "g", "node": "gain", "params": {"db": 12}, "in": ["o"]},
                  {"id": "d", "node": "gain", "params": {"db": 12}, "in": ["g"]}], "d", level_db=-1)
    r = sfx.render(loud, {})
    assert r.true_peak_db <= sfx.TRUE_PEAK_DB and float(np.max(np.abs(r.samples))) <= 1.0
    assert np.all(np.isfinite(r.samples)) and r.dc <= 1e-3
    assert r.samples[0, 0] == 0.0 and r.samples[0, -1] == 0.0  # 2 ms edges
    with pytest.raises(sfx.SynthError, match="silent"):
        sfx.render(patch([NOISE, {"id": "g", "node": "gain", "params": {"db": -60}, "in": ["n"]},
                          {"id": "h", "node": "gain", "params": {"db": -60}, "in": ["g"]},
                          {"id": "k", "node": "gain", "params": {"db": -60}, "in": ["h"]}], "k"), {})


@pytest.mark.parametrize("nodes,out,match", [
    ([NOISE, NOISE], "n", "duplicate id"),
    ([{"id": "g", "node": "gain", "in": ["n"]}, NOISE], "g", "not an earlier node"),
    ([NOISE, {"id": "g", "node": "gain", "params": {"db": 13}, "in": ["n"]}], "g", "outside"),
    ([NOISE, {"id": "g", "node": "gain", "params": {"vol": 1}, "in": ["n"]}], "g", "unknown params"),
    ([NOISE, {"id": "o", "node": "osc"}], "n", "not connected"),
    ([{"id": "s", "node": "sweep"}], "s", "not an audio node"),
    ([NOISE, {"id": "b", "node": "biquad", "params": {"cutoff": {"node": "n"}}, "in": ["n"]}], "b", "not an earlier sweep"),
    ([{"id": "s", "node": "sweep", "params": {"from": 5, "to": 30000}}], "s", None),
    ([NOISE, {"id": "s", "node": "sweep", "params": {"from": 5, "to": 50}},
      {"id": "b", "node": "biquad", "params": {"cutoff": {"node": "s"}}, "in": ["n"]}], "b", "sweep leaves"),
    ([NOISE, {"id": "g", "node": "gain", "params": {"db": "__import__('os')"}, "in": ["n"]}], "g", "finite number"),
    ([NOISE, {"id": "g", "node": "gain", "params": {"db": {"param": "x"}}, "in": ["n"]}], "g", "unknown param"),
    ([NOISE, {"id": "m", "node": "mix", "in": ["n"] * 9}], "m", None),
])
def test_static_checks(nodes, out, match):
    with pytest.raises((sfx.SynthError, ValueError), match=match):
        sfx.render(patch(nodes, out), {})


def test_bounds_on_length_and_node_count():
    with pytest.raises(sfx.SynthError, match="outside"):
        sfx.render(patch([NOISE], "n", length=9.0), {})
    with pytest.raises(sfx.SynthError):
        patch([{**NOISE, "id": f"n{i}"} for i in range(25)], "n0")


def test_every_node_renders():
    nodes = [{"id": "f", "node": "sweep", "params": {"from": 200, "to": 2000, "shape": "exp"}},
             {"id": "o", "node": "osc", "params": {"wave": "tri", "freq": {"node": "f"}}},
             {"id": "s", "node": "osc", "params": {"wave": "saw", "freq": 110}},
             {"id": "q", "node": "osc", "params": {"wave": "square", "freq": 220}},
             {"id": "n", "node": "noise", "params": {"color": "brown"}},
             {"id": "m", "node": "mix", "in": ["o", "s", "q", "n"]},
             {"id": "b", "node": "biquad", "params": {"type": "notch", "cutoff": 900, "q": 2}, "in": ["m"]},
             {"id": "h", "node": "biquad", "params": {"type": "hp", "cutoff": 80}, "in": ["b"]},
             {"id": "e", "node": "env", "params": {"mode": "adsr", "attack": 0.05, "decay": 0.1, "sustain": 0.5,
                                                   "release": 0.2, "curve": -3}, "in": ["h"]},
             {"id": "c", "node": "shape", "params": {"mode": "crush", "bits": 6}, "in": ["e"]},
             {"id": "t", "node": "shape", "params": {"mode": "tanh", "drive": 3}, "in": ["c"]},
             {"id": "d", "node": "delay", "params": {"ms": 90, "feedback": 0.5, "mix": 0.4}, "in": ["t"]},
             {"id": "p", "node": "pan", "params": {"pos": -0.5}, "in": ["d"]},
             {"id": "r", "node": "reverb", "params": {"room": 0.8, "damp": 0.2, "mix": 0.5}, "in": ["p"]},
             {"id": "v", "node": "reverse", "in": ["r"]},
             {"id": "z", "node": "fade", "params": {"in_s": 0.1, "out_s": 0.2}, "in": ["v"]}]
    r = sfx.render(patch(nodes, "z", length=1.0), {})
    assert r.samples.shape == (2, 48000) and np.all(np.isfinite(r.samples))
    left, right = (float(np.sqrt(np.mean(c ** 2))) for c in r.samples)
    assert left > right  # panned left


def test_envelopes_place_the_peak():
    rise = patch([NOISE, {"id": "e", "node": "env", "params": {"times": "share", "attack": 0.95, "release": 0.05,
                                                                "curve": 4}, "in": ["n"]}], "e", length=2.0)
    hit = patch([NOISE, {"id": "e", "node": "env", "params": {"mode": "exp", "attack": 0.001, "tau": 0.05},
                         "in": ["n"]}], "e", length=1.0)
    assert sfx.render(rise, {}).peak_s > 1.6 and sfx.render(hit, {}).peak_s < 0.05


def test_wav_round_trip_and_cache(tmp_path):
    p = patch([NOISE, {"id": "q", "node": "pan", "params": {"pos": 0.3}, "in": ["n"]}], "q")
    r = sfx.render(p, {}, seed=3)
    (tmp_path / "a.wav").write_bytes(sfx.wav_bytes(r.samples))
    assert np.array_equal(sfx.read_wav(tmp_path / "a.wav"), r.samples)
    wav, facts = sfx.render_cached("ab" * 32, p, {}, tmp_path / "cache", seed=3)
    assert wav.parent == tmp_path / "cache" and wav.name.startswith("abababababab-")
    assert facts["frames"] == r.frames and facts["peak_s"] == r.peak_s
    assert np.array_equal(sfx.read_wav(wav), r.samples)
    mtime = wav.stat().st_mtime_ns
    assert sfx.render_cached("ab" * 32, p, {}, tmp_path / "cache", seed=3) == (wav, facts)
    assert wav.stat().st_mtime_ns == mtime  # read back, not re-rendered
    other, _ = sfx.render_cached("ab" * 32, p, {}, tmp_path / "cache", seed=4)
    assert other != wav


def test_waveform_png():
    data = sfx.waveform_png(sfx.render(patch([NOISE], "n"), {}).samples, 320, 80)
    assert data.startswith(b"\x89PNG\r\n\x1a\n") and data[16:24] == (320).to_bytes(4, "big") + (80).to_bytes(4, "big")


@pytest.mark.parametrize("name", SOUNDS)
def test_seeded_sounds_render_safely_at_every_corner(name):
    manifest, payload = builtin_asset(name)
    p = sfx.parse_patch(payload["patch.json"])
    for corner in ("min", "default", "max"):
        values = resolve_params(manifest.params, {k: getattr(s, corner) if corner != "default" else s.default
                                                  for k, s in manifest.params.items()})
        r = sfx.render(p, values, seed=sfx.seed_for(manifest.content_sha256), bpm=120)
        assert r.true_peak_db <= -1.0 and r.dc <= 0.01 and np.all(np.isfinite(r.samples))
        assert r.frames == round(sfx.length_s(p, values, 120) * 48000)


def test_seeded_sound_shapes():
    """Whooshes peak mid-way, risers and the swell at the end, hits at the start."""
    def peak_share(name):
        manifest, payload = builtin_asset(name)
        r = sfx.render(sfx.parse_patch(payload["patch.json"]), resolve_params(manifest.params, {}), seed=1)
        return r.peak_s / r.seconds
    assert all(0.3 < peak_share(n) < 0.75 for n in ("whoosh-air", "whoosh-low", "swish"))
    assert all(peak_share(n) > 0.85 for n in ("riser-soft", "riser-tension", "swell"))
    assert all(peak_share(n) < 0.1 for n in ("impact-sub", "hit-snap", "glitch-tick", "sub-drop"))
    assert json.loads(builtin_asset("riser-soft")[1]["patch.json"])["length_unit"] == "beats"
