"""The sound-effect synthesiser (v0.9, issue #90): a `sound` asset's patch -> samples, in-process NumPy only.

A patch (`payload/patch.json`) is a small DAG that this interpreter evaluates at 48 kHz in float64. Agent-written
JSON never reaches `eval`, ffmpeg or a filter string: every node and parameter comes from the table below, with
bounds, and every value is a literal, a reference to one of the asset's params (`{"param": name, "mul", "add"}`)
or, where a parameter takes a control signal, a `sweep` node (`{"node": id}`).

| node | in | params |
|---|---|---|
| osc | 0 | wave sine/saw/square/tri, freq 20..12000 Hz (control) |
| noise | 0 | color white/pink/brown, seed 0..999 (mixed with the cue's seed) |
| sweep | 0 | a control signal: from/to, shape lin/exp, start/end (share of the length) |
| env | 1 | mode adsr (attack/decay/release 0..4, sustain 0..1) or exp (attack, tau 0.005..2), curve -8..8, times s/share |
| biquad | 1 | type lp/hp/bp/notch, cutoff 20..20000 Hz (control), q 0.3..20 (a TPT state-variable filter) |
| gain / mix / pan | 1 / 1..8 / 1 | gain -60..+12 dB; mix sums; pan -1..1 (control), equal power, makes stereo |
| shape | 1 | mode tanh (drive 0..10) or crush (bits 4..16) |
| delay / reverb | 1 | delay 1..500 ms, feedback 0..0.8, mix; reverb = fixed Schroeder (room, damp, mix 0..1) |
| reverse, fade | 1 | -; fade in_s/out_s 0..4 |

The length is `length` seconds (or beats of the reel's tempo with `length_unit: "beats"`, so a riser ends exactly
on its ramp), 0.02..8 s, and the output has exactly round(seconds x 48000) samples. Noise is seeded from the
asset's hash and the cue's index (seed_for), so a re-render is sample-identical. The output is DC-free, eased in
and out over 2 ms, normalised to `level_db` sample peak and held at or under TRUE_PEAK_DB (4x oversampled), so
a sound never clips the sfx bus. Renders are cached as WAV (render_cached).
"""
import hashlib
import io
import json
import math
import os
import struct
import wave
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

SR = 48000
MIN_S, MAX_S = 0.02, 8.0
MAX_NODES = 24
TRUE_PEAK_DB = -1.0  # G8: a sound's own true peak, before the mix
EDGE_S = 0.002  # click-free ease at both ends
SYNTH_VERSION = 1  # bump when the interpreter's output changes: it is part of every cache key

STRICT = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
NodeId = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,15}$")]


class SynthError(ValueError):
    pass


class Node(BaseModel):
    model_config = STRICT

    id: NodeId
    node: Literal["osc", "noise", "sweep", "env", "biquad", "gain", "mix", "pan", "shape", "delay", "reverb",
                  "reverse", "fade"]
    params: Annotated[dict[str, object], Field(max_length=12)] = {}
    inputs: Annotated[list[NodeId], Field(alias="in", max_length=8)] = []


class Patch(BaseModel):
    model_config = STRICT

    length: object  # a value (seconds or beats)
    length_unit: Literal["s", "beats"] = "s"
    level_db: Annotated[float, Field(ge=-24, le=-1)] = -3.0  # sample peak of the normalised output
    nodes: Annotated[list[Node], Field(min_length=1, max_length=MAX_NODES)]
    out: NodeId


# name -> (kind, bounds or choices, default, accepts a control signal)
_NUM, _INT, _ENUM = "number", "int", "enum"
NODES: dict[str, dict] = {
    "osc": {"in": (0, 0), "params": {"wave": (_ENUM, ("sine", "saw", "square", "tri"), "sine", False),
                                     "freq": (_NUM, (20, 12000), 440, True)}},
    "noise": {"in": (0, 0), "params": {"color": (_ENUM, ("white", "pink", "brown"), "white", False),
                                       "seed": (_INT, (0, 999), 0, False)}},
    "sweep": {"in": (0, 0), "params": {"from": (_NUM, (-1, 20000), 0, False), "to": (_NUM, (-1, 20000), 1, False),
                                       "shape": (_ENUM, ("lin", "exp"), "lin", False),
                                       "start": (_NUM, (0, 1), 0, False), "end": (_NUM, (0, 1), 1, False)}},
    "env": {"in": (1, 1), "params": {"mode": (_ENUM, ("adsr", "exp"), "adsr", False),
                                     "attack": (_NUM, (0, 4), 0.005, False), "decay": (_NUM, (0, 4), 0, False),
                                     "sustain": (_NUM, (0, 1), 1, False), "release": (_NUM, (0, 4), 0.05, False),
                                     "tau": (_NUM, (0.005, 2), 0.2, False), "curve": (_NUM, (-8, 8), 0, False),
                                     "times": (_ENUM, ("s", "share"), "s", False)}},
    "biquad": {"in": (1, 1), "params": {"type": (_ENUM, ("lp", "hp", "bp", "notch"), "lp", False),
                                        "cutoff": (_NUM, (20, 20000), 1000, True), "q": (_NUM, (0.3, 20), 0.707, False)}},
    "gain": {"in": (1, 1), "params": {"db": (_NUM, (-60, 12), 0, False)}},
    "mix": {"in": (1, 8), "params": {}},
    "pan": {"in": (1, 1), "params": {"pos": (_NUM, (-1, 1), 0, True)}},
    "shape": {"in": (1, 1), "params": {"mode": (_ENUM, ("tanh", "crush"), "tanh", False),
                                       "drive": (_NUM, (0, 10), 1, False), "bits": (_INT, (4, 16), 8, False)}},
    "delay": {"in": (1, 1), "params": {"ms": (_NUM, (1, 500), 120, False), "feedback": (_NUM, (0, 0.8), 0.3, False),
                                       "mix": (_NUM, (0, 1), 0.3, False)}},
    "reverb": {"in": (1, 1), "params": {"room": (_NUM, (0, 1), 0.5, False), "damp": (_NUM, (0, 1), 0.5, False),
                                        "mix": (_NUM, (0, 1), 0.25, False)}},
    "reverse": {"in": (1, 1), "params": {}},
    "fade": {"in": (1, 1), "params": {"in_s": (_NUM, (0, 4), 0, False), "out_s": (_NUM, (0, 4), 0, False)}},
}


def seed_for(content_sha256: str, cue_index: int = 0) -> int:
    """The noise seed of one placement of an asset: its content hash and the cue's index."""
    return int(hashlib.sha256(f"{content_sha256}:{cue_index}".encode()).hexdigest()[:8], 16)


def parse_patch(data: bytes | dict) -> Patch:
    try:
        return Patch.model_validate_json(data) if isinstance(data, bytes) else Patch.model_validate(data)
    except ValueError as e:
        raise SynthError(f"invalid patch: {e}") from e


def _number(v) -> bool:
    return type(v) in (int, float) and math.isfinite(v)


def _value(raw, spec, params: dict, controls: dict, where: str):
    """A node parameter: a literal, an asset param (optionally scaled), or a control signal (np.ndarray)."""
    kind, bounds, _, control = spec
    if isinstance(raw, dict):
        keys = set(raw)
        if keys == {"node"}:
            if not control:
                raise SynthError(f"{where}: takes no control signal")
            sig = controls.get(raw["node"])
            if sig is None:
                raise SynthError(f"{where}: {raw['node']!r} is not an earlier sweep node")
            lo, hi = bounds
            if float(sig.min()) < lo - 1e-9 or float(sig.max()) > hi + 1e-9:
                raise SynthError(f"{where}: the sweep leaves {lo:g}..{hi:g}")
            return sig
        if not keys or not keys <= {"param", "mul", "add"} or not isinstance(raw.get("param"), str):
            raise SynthError(f"{where}: a value is a literal, {{\"param\": name, \"mul\", \"add\"}} or {{\"node\": id}}")
        if raw["param"] not in params:
            raise SynthError(f"{where}: unknown param {raw['param']!r}")
        v = params[raw["param"]]
        if "mul" in raw or "add" in raw:
            mul, add = raw.get("mul", 1), raw.get("add", 0)
            if not (_number(mul) and _number(add)) or type(v) not in (int, float):
                raise SynthError(f"{where}: mul/add need numbers and a numeric param")
            v = v * mul + add
    else:
        v = raw
    if kind == _ENUM:
        if v not in bounds:
            raise SynthError(f"{where}: {v!r} is not one of {', '.join(bounds)}")
        return v
    if type(v) is bool or not _number(v):
        raise SynthError(f"{where}: needs a finite number")
    if kind == _INT:
        if float(v) != int(v):
            raise SynthError(f"{where}: needs an integer")
        v = int(v)
    lo, hi = bounds
    if not lo <= v <= hi:
        raise SynthError(f"{where}: {v:g} is outside {lo:g}..{hi:g}")
    return v


def length_s(patch: Patch, params: dict, bpm: float | None = None) -> float:
    v = _value(patch.length, (_NUM, (0.001, 64), 1, False), params, {}, "length")
    s = v * 60.0 / (bpm or 120.0) if patch.length_unit == "beats" else float(v)
    if not MIN_S <= s <= MAX_S:
        raise SynthError(f"length: {s:.3f} s is outside {MIN_S:g}..{MAX_S:g} s")
    return s


def check_patch(patch: Patch, params: dict, bpm: float | None = None) -> None:
    """Static checks (G0): ids, wiring, every value in bounds for these params. Raises SynthError."""
    length_s(patch, params, bpm)
    seen: dict[str, str] = {}
    used: set[str] = set()
    for n in patch.nodes:
        if n.id in seen:
            raise SynthError(f"node {n.id}: duplicate id")
        spec = NODES[n.node]
        lo, hi = spec["in"]
        if not lo <= len(n.inputs) <= hi:
            raise SynthError(f"node {n.id}: {n.node} takes {lo}..{hi} inputs")
        for i in n.inputs:
            if i not in seen:
                raise SynthError(f"node {n.id}: input {i!r} is not an earlier node")
            if seen[i] == "sweep":
                raise SynthError(f"node {n.id}: a sweep is a control signal, not audio")
            used.add(i)
        unknown = set(n.params) - set(spec["params"])
        if unknown:
            raise SynthError(f"node {n.id}: unknown params {', '.join(sorted(unknown))}")
        for k, raw in n.params.items():
            if isinstance(raw, dict) and set(raw) == {"node"}:
                if seen.get(raw["node"]) != "sweep":
                    raise SynthError(f"node {n.id}.{k}: {raw['node']!r} is not an earlier sweep node")
                used.add(raw["node"])
            else:
                _value(raw, spec["params"][k], params, {}, f"node {n.id}.{k}")
        seen[n.id] = n.node
    if patch.out not in seen or seen[patch.out] == "sweep":
        raise SynthError(f"out: {patch.out!r} is not an audio node")
    unused = [i for i in seen if i not in used and i != patch.out]
    if unused:
        raise SynthError(f"nodes not connected to the output: {', '.join(unused)}")


# ---- DSP ------------------------------------------------------------------------------------------------------


def _ch(x: np.ndarray) -> np.ndarray:
    return x if x.ndim == 2 else x[None, :]


def _noise(color: str, n: int, rng: np.random.Generator) -> np.ndarray:
    w = rng.standard_normal(n)
    if color == "white":
        return w / 3.0
    spec = np.fft.rfft(w)
    f = np.arange(len(spec), dtype=np.float64)
    f[0] = 1.0
    spec *= f ** (-0.5 if color == "pink" else -1.0)
    spec[0] = 0.0
    y = np.fft.irfft(spec, n)
    peak = float(np.max(np.abs(y))) or 1.0
    return y / peak * 0.8


def _osc(wave_: str, freq, n: int) -> np.ndarray:
    f = np.broadcast_to(np.asarray(freq, dtype=np.float64), (n,))
    phase = (np.cumsum(f) / SR) % 1.0
    if wave_ == "sine":
        return np.sin(2 * np.pi * phase)
    if wave_ == "saw":
        return 2.0 * phase - 1.0
    if wave_ == "square":
        return np.where(phase < 0.5, 1.0, -1.0)
    return 4.0 * np.abs(phase - 0.5) - 1.0


def _sweep(p: dict, n: int) -> np.ndarray:
    a, b = int(round(p["start"] * n)), max(int(round(p["start"] * n)) + 1, int(round(p["end"] * n)))
    b = min(b, n)
    u = np.clip((np.arange(n, dtype=np.float64) - a) / max(1, b - a - 1), 0.0, 1.0)
    lo, hi = p["from"], p["to"]
    if p["shape"] == "exp" and lo > 0 and hi > 0:
        return lo * (hi / lo) ** u
    return lo + (hi - lo) * u


def _curve(u: np.ndarray, c: float) -> np.ndarray:
    return u if abs(c) < 1e-9 else (np.exp(c * u) - 1.0) / (math.exp(c) - 1.0)


def _env(p: dict, n: int) -> np.ndarray:
    scale = n / SR if p["times"] == "share" else 1.0
    atk = int(round(min(p["attack"] * scale, n / SR) * SR))
    env = np.ones(n)
    if atk:
        env[:atk] = _curve(np.arange(atk) / atk, p["curve"])
    if p["mode"] == "exp":
        t = np.arange(n - atk) / SR
        env[atk:] = np.exp(-t / p["tau"])
        return env
    dec = int(round(p["decay"] * scale * SR))
    rel = int(round(p["release"] * scale * SR))
    rel = min(rel, n - atk)
    dec = min(dec, n - atk - rel)
    s = p["sustain"]
    if dec:
        env[atk:atk + dec] = 1.0 - (1.0 - s) * _curve(np.arange(dec) / dec, -p["curve"])
    env[atk + dec:n - rel] = s
    if rel:
        env[n - rel:] = s * (1.0 - _curve(np.arange(rel) / rel, -p["curve"]))
    return env


def _svf(x: np.ndarray, kind: str, cutoff, q: float) -> np.ndarray:
    """Zavalishin's TPT state-variable filter: stable when the cutoff moves every sample."""
    n = x.shape[-1]
    fc = np.minimum(np.broadcast_to(np.asarray(cutoff, dtype=np.float64), (n,)), SR * 0.45)
    g = np.tan(np.pi * fc / SR)
    k = 1.0 / q
    a1 = 1.0 / (1.0 + g * (g + k))
    a2 = g * a1
    a3 = g * a2
    out = np.empty_like(x)
    for c in range(x.shape[0]):
        xs = x[c].tolist()
        g1, g2, g3 = a1.tolist(), a2.tolist(), a3.tolist()
        ic1 = ic2 = 0.0
        y = [0.0] * n
        for i in range(n):
            v3 = xs[i] - ic2
            v1 = g1[i] * ic1 + g2[i] * v3
            v2 = ic2 + g2[i] * ic1 + g3[i] * v3
            ic1 = 2.0 * v1 - ic1
            ic2 = 2.0 * v2 - ic2
            if kind == "lp":
                y[i] = v2
            elif kind == "bp":
                y[i] = v1
            elif kind == "hp":
                y[i] = xs[i] - k * v1 - v2
            else:
                y[i] = xs[i] - k * v1
        out[c] = y
    return out


def _feedback(x: np.ndarray, d: int, g: float) -> np.ndarray:
    """y[n] = x[n] + g * y[n - d], vectorised one period at a time."""
    y = x.copy()
    for k in range(d, x.shape[-1], d):
        e = min(k + d, x.shape[-1])
        y[..., k:e] += g * y[..., k - d:e - d]
    return y


def _delayed(x: np.ndarray, d: int) -> np.ndarray:
    y = np.zeros_like(x)
    if d < x.shape[-1]:
        y[..., d:] = x[..., :-d]
    return y


def _onepole(x: np.ndarray, a: float) -> np.ndarray:
    out = np.empty_like(x)
    for c in range(x.shape[0]):
        s, y = 0.0, x[c].tolist()
        for i, v in enumerate(y):
            s += a * (v - s)
            y[i] = s
        out[c] = y
    return out


def _reverb(x: np.ndarray, p: dict) -> np.ndarray:
    room, mix = p["room"], p["mix"]
    scale = 0.6 + 0.8 * room
    g = 0.70 + 0.25 * room
    wet = np.zeros_like(x)
    for ms in (29.7, 37.1, 41.1, 43.7):
        d = max(1, int(round(ms * scale * SR / 1000)))
        wet += _feedback(_delayed(x, d), d, g)
    wet /= 4.0
    if p["damp"] > 0:
        wet = _onepole(wet, 1.0 - 0.85 * p["damp"])
    for ms, ga in ((5.0, 0.7), (1.7, 0.7)):
        d = max(1, int(round(ms * SR / 1000)))
        y = -ga * wet + _delayed(wet, d)
        wet = _feedback(y, d, ga)
    return (1.0 - mix) * x + mix * wet


def _pan(x: np.ndarray, pos) -> np.ndarray:
    mono = x.mean(axis=0) if x.shape[0] == 2 else x[0]
    theta = (np.asarray(pos, dtype=np.float64) + 1.0) * np.pi / 4
    return np.stack([mono * np.cos(theta), mono * np.sin(theta)])


def _mix(xs: list[np.ndarray]) -> np.ndarray:
    c = max(x.shape[0] for x in xs)
    return sum(np.broadcast_to(x, (c, x.shape[-1])) for x in xs)


def true_peak_db(x: np.ndarray) -> float:
    """4x oversampled peak (FFT interpolation), dBTP."""
    x = _ch(x)
    n = x.shape[-1]
    up = np.fft.irfft(np.fft.rfft(x, axis=-1), n * 4, axis=-1) * 4
    peak = max(float(np.max(np.abs(up))), float(np.max(np.abs(x))))
    return 20 * math.log10(peak) if peak > 0 else -math.inf


@dataclass(frozen=True)
class Rendered:
    samples: np.ndarray  # (channels, n) float64
    seconds: float
    peak_s: float  # where the loudest moment is (the `peak` alignment point)
    true_peak_db: float
    rms_db: float
    dc: float

    @property
    def frames(self) -> int:
        return self.samples.shape[-1]


def peak_time(x: np.ndarray) -> float:
    """Seconds to the loudest 10 ms of the sound (smoothed, so one stray sample doesn't decide it)."""
    a = np.abs(_ch(x)).max(axis=0)
    w = max(1, SR // 100)
    smooth = np.convolve(a, np.ones(w) / w, mode="same")
    return int(np.argmax(smooth)) / SR


def render(patch: Patch, params: dict, *, seed: int = 0, bpm: float | None = None) -> Rendered:
    """Evaluate the patch: exactly round(length x 48000) samples, deterministic for (patch, params, seed, bpm)."""
    check_patch(patch, params, bpm)
    n = int(round(length_s(patch, params, bpm) * SR))
    sig: dict[str, np.ndarray] = {}
    controls: dict[str, np.ndarray] = {}
    for node in patch.nodes:
        spec = NODES[node.node]
        p = {k: _value(node.params.get(k, d[2]), d, params, controls, f"node {node.id}.{k}")
             for k, d in spec["params"].items()}
        ins = [sig[i] for i in node.inputs]
        x = ins[0] if ins else None
        kind = node.node
        if kind == "sweep":
            controls[node.id] = _sweep(p, n)
            continue
        if kind == "osc":
            y = _osc(p["wave"], p["freq"], n)[None, :]
        elif kind == "noise":
            y = _noise(p["color"], n, np.random.default_rng([seed, p["seed"]]))[None, :]
        elif kind == "env":
            y = x * _env(p, n)
        elif kind == "biquad":
            y = _svf(x, p["type"], p["cutoff"], p["q"])
        elif kind == "gain":
            y = x * 10 ** (p["db"] / 20)
        elif kind == "mix":
            y = _mix(ins)
        elif kind == "pan":
            y = _pan(x, p["pos"])
        elif kind == "shape":
            if p["mode"] == "tanh":
                y = np.tanh(p["drive"] * x) / math.tanh(p["drive"]) if p["drive"] > 0 else x.copy()
            else:
                q = 2.0 ** (p["bits"] - 1)
                y = np.round(x * q) / q
        elif kind == "delay":
            d = max(1, int(round(p["ms"] * SR / 1000)))
            echo = _feedback(_delayed(x, d), d, p["feedback"])
            y = x + p["mix"] * echo
        elif kind == "reverb":
            y = _reverb(x, p)
        elif kind == "reverse":
            y = x[..., ::-1].copy()
        else:  # fade
            y = x.copy()
            fi, fo = min(n, int(round(p["in_s"] * SR))), min(n, int(round(p["out_s"] * SR)))
            if fi:
                y[..., :fi] *= np.linspace(0.0, 1.0, fi, endpoint=False)
            if fo:
                y[..., n - fo:] *= np.linspace(1.0, 0.0, fo)
        sig[node.id] = np.ascontiguousarray(y, dtype=np.float64)
    return finish(sig[patch.out], patch.level_db)


def finish(x: np.ndarray, level_db: float = -3.0) -> Rendered:
    """DC removal, 2 ms edges, peak normalisation, and the true-peak ceiling."""
    x = _ch(np.array(x, dtype=np.float64))
    if not np.all(np.isfinite(x)):
        raise SynthError("the patch produced NaN or infinite samples")
    x -= x.mean(axis=-1, keepdims=True)
    n = x.shape[-1]
    e = min(n // 2, int(EDGE_S * SR))
    if e:
        ramp = 0.5 - 0.5 * np.cos(np.linspace(0, np.pi, e))
        x[..., :e] *= ramp
        x[..., n - e:] *= ramp[::-1]
    peak = float(np.max(np.abs(x)))
    if peak < 1e-6:
        raise SynthError("the patch is silent")
    x *= 10 ** (level_db / 20) / peak
    tp = true_peak_db(x)
    if tp > TRUE_PEAK_DB - 0.05:
        x *= 10 ** ((TRUE_PEAK_DB - 0.1 - tp) / 20)
        tp = true_peak_db(x)
    x = quantise(x)
    rms = float(np.sqrt(np.mean(x ** 2)))
    return Rendered(x, n / SR, peak_time(x), round(tp, 3), round(20 * math.log10(rms), 3) if rms else -math.inf,
                    round(float(np.max(np.abs(x.mean(axis=-1)))), 6))


def quantise(x: np.ndarray) -> np.ndarray:
    """What the 24-bit WAV holds, so a render and a cached file are the same samples."""
    return np.round(np.clip(x, -1.0, 1.0) * 8388607.0) / 8388607.0


# ---- files ----------------------------------------------------------------------------------------------------


def wav_bytes(x: np.ndarray) -> bytes:
    """24-bit PCM WAV at 48 kHz."""
    x = _ch(x)
    ints = np.round(np.clip(x, -1.0, 1.0) * 8388607.0).astype("<i4").T.reshape(-1)
    raw = ints.view(np.uint8).reshape(-1, 4)[:, :3].tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(x.shape[0])
        w.setsampwidth(3)
        w.setframerate(SR)
        w.writeframes(raw)
    return buf.getvalue()


def read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 3 or w.getframerate() != SR:
            raise SynthError(f"{path.name}: not a 24-bit 48 kHz WAV")
        ch, raw = w.getnchannels(), w.readframes(w.getnframes())
    b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3)
    ints = (b[:, 0].astype(np.int32) | (b[:, 1].astype(np.int32) << 8) | (b[:, 2].astype(np.int32) << 16))
    ints = np.where(ints >= 1 << 23, ints - (1 << 24), ints)
    return (ints.reshape(-1, ch).T / 8388607.0).astype(np.float64)


def render_key(content_sha256: str, params: dict, seed: int, bpm: float | None, beats: bool) -> str:
    blob = json.dumps({"v": SYNTH_VERSION, "asset": content_sha256, "params": params, "seed": seed,
                       "bpm": round(bpm or 120.0, 6) if beats else None}, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def render_cached(content_sha256: str, patch: Patch, params: dict, cache_dir: Path, *, seed: int = 0,
                  bpm: float | None = None) -> tuple[Path, dict]:
    """cache/sfx/<hash12>-<key>.wav (+ .json with the render's facts); rendered once, then read back."""
    key = render_key(content_sha256, params, seed, bpm, patch.length_unit == "beats")
    wav = cache_dir / f"{content_sha256[:12]}-{key}.wav"
    meta = wav.with_suffix(".json")
    if wav.is_file() and meta.is_file():
        try:
            return wav, json.loads(meta.read_text())
        except ValueError:
            pass
    r = render(patch, params, seed=seed, bpm=bpm)
    cache_dir.mkdir(parents=True, exist_ok=True)
    facts = {"frames": r.frames, "channels": r.samples.shape[0], "seconds": r.seconds, "peak_s": r.peak_s,
             "true_peak_db": r.true_peak_db, "rms_db": r.rms_db}
    for path, data in ((wav, wav_bytes(r.samples)), (meta, json.dumps(facts, indent=2).encode())):
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)
    return wav, facts


def waveform_png(x: np.ndarray, width: int = 800, height: int = 200) -> bytes:
    """A min/max waveform picture (stdlib PNG): what a model and the review page see of a sound."""
    x = _ch(x).mean(axis=0)
    cols = np.array_split(x, width)
    img = np.full((height, width, 3), (18, 20, 24), dtype=np.uint8)
    mid = height // 2
    img[mid, :] = (60, 64, 72)
    for i, c in enumerate(cols):
        if not len(c):
            continue
        lo, hi = float(c.min()), float(c.max())
        top, bot = int(mid - hi * (mid - 2)), int(mid - lo * (mid - 2))
        img[max(0, top):min(height, bot + 1), i] = (110, 200, 255)
    rows = b"".join(b"\x00" + img[r].tobytes() for r in range(height))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b""))
