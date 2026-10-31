"""The sfx bus of a reel (v0.9, issue #94): every resolved cue, rendered and placed sample-accurately.

Each cue's sound is rendered by editz.sfx (cached under the project's cache/sfx, seeded by the asset hash and the
cue's index), shifted so its start, peak or end lands on the cue's reel time, panned (equal power for a mono
sound, balance for a stereo one), scaled by its gain and summed into a stereo 48 kHz bus exactly as long as the
reel (a head before 0 s or a tail past the end is cut off). The bus is written as a 24-bit WAV; editz.audio then
limits it, ducks the music under it and masters the mix.
"""
import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from editz import sfx
from editz.assetlib.models import resolve_params
from editz.sfxcue import PlacedCue


@dataclass(frozen=True)
class BusCue:
    index: int  # into the expanded plan's sfx
    ref: str
    at_s: float  # the reel time `align` lands on
    align: str
    start_s: float  # where the sound's first sample plays (may be < 0: its head is cut)
    seconds: float
    gain_db: float
    pan: float
    auto: bool
    samples: np.ndarray  # (2, n) after pan and gain
    peak_s: float = 0.0  # the sound's loudest moment, from its start
    body: tuple[float, float] | None = None  # (from, to) seconds from its start where it is within BODY_DB of its peak

    @property
    def body_s(self) -> tuple[float, float]:
        """Reel seconds of the sound's body (the whole sound when unknown): what overlaps can muddy."""
        a, b = self.body or (0.0, self.seconds)
        return self.start_s + a, self.start_s + b

    @property
    def end_s(self) -> float:
        return self.start_s + self.seconds

    def report(self) -> dict:
        return {"index": self.index, "ref": self.ref, "at_s": round(self.at_s, 4), "align": self.align,
                "start_s": round(self.start_s, 4), "end_s": round(self.end_s, 4), "gain_db": self.gain_db,
                "pan": self.pan, "auto": self.auto, "peak_s": round(self.start_s + self.peak_s, 4)}


BODY_DB = 12.0


def body_span(x: np.ndarray) -> tuple[float, float]:
    """Where the sound's 10 ms envelope is within BODY_DB of its peak (a decaying tail isn't its body)."""
    env = np.abs(x).max(axis=0)
    w = max(1, sfx.SR // 100)
    env = np.convolve(env, np.ones(w) / w, mode="same")
    loud = np.nonzero(env >= env.max() * 10 ** (-BODY_DB / 20))[0]
    return (round(loud[0] / sfx.SR, 4), round((loud[-1] + 1) / sfx.SR, 4)) if len(loud) else (0.0, x.shape[-1] / sfx.SR)


def offset_s(align: str, seconds: float, peak_s: float) -> float:
    return 0.0 if align == "start" else seconds if align == "end" else peak_s


def stereo(x: np.ndarray, pan: float, gain_db: float) -> np.ndarray:
    g = 10 ** (gain_db / 20)
    if x.shape[0] == 1:
        theta = (pan + 1.0) * math.pi / 4  # equal power; centre = -3 dB per side
        return np.stack([x[0] * math.cos(theta), x[0] * math.sin(theta)]) * g * math.sqrt(2)
    left, right = (min(1.0, 1.0 - pan), min(1.0, 1.0 + pan))  # balance
    return np.stack([x[0] * left, x[1] * right]) * g


def render_cues(placed: list[PlacedCue], assets: dict, cache_dir: Path, bpm: float | None) -> list[BusCue]:
    """`assets`: pinned ref -> library asset (assetlib.rendering.assets_by_ref)."""
    out = []
    for p in placed:
        use = p.cue.sound
        asset = assets[use.ref]
        patch = sfx.parse_patch(asset.payload()["patch.json"])
        sha = asset.manifest.content_sha256
        params = resolve_params(asset.manifest.params, use.params)
        wav, facts = sfx.render_cached(sha, patch, params, cache_dir, seed=sfx.seed_for(sha, p.index), bpm=bpm)
        x = sfx.read_wav(wav)
        start = p.t - offset_s(p.cue.align, facts["seconds"], facts["peak_s"])
        out.append(BusCue(p.index, use.ref, p.t, p.cue.align, start, facts["seconds"], p.cue.gain_db, p.cue.pan,
                          p.cue.auto, stereo(x, p.cue.pan, p.cue.gain_db), facts["peak_s"], body_span(x)))
    return out


def mix_bus(cues: list[BusCue], duration_s: float) -> np.ndarray:
    n = int(round(duration_s * sfx.SR))
    bus = np.zeros((2, n))
    for c in cues:
        a = int(round(c.start_s * sfx.SR))
        x = c.samples
        lo, hi = max(0, a), min(n, a + x.shape[1])
        if hi > lo:
            bus[:, lo:hi] += x[:, lo - a:hi - a]
    return bus


def write_bus(bus: np.ndarray, path: Path) -> float:
    """24-bit WAV of the bus. Where cues stack past full scale the file is scaled into range; the returned dB
    (>= 0) is added back in the mix (floating point), so nothing clips before the bus limiter."""
    peak = float(np.max(np.abs(bus))) if bus.size else 0.0
    lift = 20 * math.log10(peak / 0.99) if peak > 0.99 else 0.0
    path.write_bytes(sfx.wav_bytes(bus * 10 ** (-lift / 20)))
    return round(lift, 4)
