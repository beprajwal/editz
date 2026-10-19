"""editz beats: beat grid, downbeats, phrases, drops and an energy curve for one track (cached by file hash).

Audio is decoded by ffmpeg (any format it reads) to 22.05 kHz mono float PCM, then analysed by a backend:
"editz" (numpy only, editz/beatnp.py; the default) or "librosa" (optional extra, for comparison; imported lazily).
- bpm: 60 / median 8-beat span / 8. Beat times are quantised to the 23 ms hop, so single intervals are
  too coarse; librosa's tempogram estimate is coarser still (117.5 for a 120 BPM click).
- downbeats: every 4th beat, starting at whichever of the 4 phases has the strongest onsets (4/4 assumed).
- phrases: every 4th downbeat (4 bars), where a short-form video can end cleanly.
- energy: RMS in 0.1 s blocks, smoothed over 1 s (a loudness envelope, not single hits), max = 1.
- drops: where the energy climbs by >= 0.3 within 2 s to >= 0.6, timed at the climb's midpoint
  (drops at least 8 s apart), then snapped to the nearest beat within 0.5 s.
"""
import hashlib
from pathlib import Path
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict

from editz.ff import BytesRunner, FFmpegError, ffmpeg, run_bytes
from editz.fsutil import read_json, write_json
from editz.scoring import smooth
from editz.signals import per_second

SR = 22050
HOP = 512
ENERGY_HZ = 10
ANALYSIS_VERSION = 5  # 5: tempo octave correction (issue #56)
Backend = Literal["editz", "librosa"]


def resolve_backend(name: str = "auto") -> Backend:
    """[music] beat_backend: auto and editz are the numpy backend; librosa needs the optional extra (no fallback)."""
    if name in ("auto", "editz"):
        return "editz"
    if name == "librosa":
        import importlib.util

        if importlib.util.find_spec("librosa") is None:
            raise BeatsError("beat_backend = \"librosa\" needs the librosa extra: install it (`uv sync --extra librosa`) "
                             "or set beat_backend = \"editz\"")
        return "librosa"
    raise BeatsError(f"unknown beat backend {name!r} (auto, editz or librosa)")


class BeatsError(Exception):
    pass


class BeatInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[5] = 5
    backend: Backend = "editz"
    sha256: str
    duration_s: float
    bpm: float
    beats: list[float]
    downbeats: list[float]
    phrases: list[float]
    drops: list[float]
    energy_hz: int = ENERGY_HZ
    energy: list[float]
    energy_mean: float


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def decode_mono(path: Path, run: BytesRunner = run_bytes) -> np.ndarray:
    code, out, err = run(ffmpeg("-i", str(path), "-vn", "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"), 600)
    if code != 0:
        raise BeatsError(f"cannot decode {path}: {err.strip()[-300:] or f'exit {code}'}")
    if len(out) < SR * 4:  # under ~0.25 s of audio
        raise BeatsError(f"{path} has (almost) no audio")
    return np.frombuffer(out, dtype=np.float32)


def downbeat_phase(strength: np.ndarray) -> int:
    """Which of the 4 beat phases carries the strongest onsets (ties: the earliest)."""
    sums = [float(strength[p::4].sum()) for p in range(4)]
    return int(np.argmax(sums))


def find_drops(energy: np.ndarray, hz: int, rise: float = 0.3, level: float = 0.6, gap_s: float = 8.0) -> list[float]:
    if len(energy) == 0:
        return []
    lag = 2 * hz
    drops: list[float] = []
    i = lag
    while i < len(energy):
        if energy[i] >= level and energy[i] - energy[i - lag] >= rise:
            top = i
            while top + 1 < len(energy) and energy[top + 1] > energy[top]:
                top += 1  # follow the climb to its top
            mid = (energy[top] + energy[i - lag]) / 2
            j = i - lag + int(np.argmax(energy[i - lag:top + 1] >= mid))
            t = round(j / hz, 2)
            if not drops or t - drops[-1] >= gap_s:
                drops.append(t)
            i = top
        i += 1
    return drops


def snap(times: list[float], grid: np.ndarray, tolerance: float = 0.5) -> list[float]:
    out = []
    for t in times:
        if len(grid):
            nearest = float(grid[np.argmin(np.abs(grid - t))])
            t = nearest if abs(nearest - t) <= tolerance else t
        out.append(t)
    return out


def _librosa_analysis(y: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    import librosa  # lazy: ~1 s import

    onset = librosa.onset.onset_strength(y=y, sr=SR, hop_length=HOP)
    tempo, frames = librosa.beat.beat_track(onset_envelope=onset, sr=SR, hop_length=HOP)
    rms = librosa.feature.rms(y=y, hop_length=HOP)[0]
    return onset, frames, rms, np.atleast_1d(tempo)[:1]


def analyse(y: np.ndarray, sha: str, backend: Backend = "editz") -> BeatInfo:
    duration = len(y) / SR
    if not np.isfinite(y).all() or float(np.abs(y).max()) < 1e-4:
        raise BeatsError("the track is silent (or not valid audio): no beat to find")
    if backend == "librosa":
        onset, frames, rms, tempo = _librosa_analysis(y)
        tempo_bpm = float(tempo[0]) if len(tempo) else 0.0
    else:
        from editz.beatnp import analyse_audio

        onset, frames, rms, tempo_bpm = analyse_audio(y, SR, HOP)
    frames = np.asarray(frames, dtype=int)
    beats = frames * HOP / SR
    if backend == "editz":
        from editz.beatnp import refine_beats

        beats = refine_beats(y, beats, SR)  # frame times lead the sound; snap each beat onto its attack
    if len(beats) >= 2:
        k = min(8, len(beats) - 1)
        bpm = 60.0 / float(np.median((beats[k:] - beats[:-k]) / k))
    else:
        bpm = tempo_bpm
    if not np.isfinite(bpm) or bpm <= 0:
        raise BeatsError("no beat found in this track (silence or no rhythm)")
    # onset strength at each beat: the flux peak sits up to ~2 frames before the refined (attack) time
    at = np.round(beats * SR / HOP).astype(int)
    strength = np.array([onset[max(0, a - 3):a + 1].max() for a in np.minimum(at, len(onset) - 1)]) if len(beats) else np.array([])
    phase = downbeat_phase(strength) if len(beats) >= 4 else 0
    downbeats = beats[phase::4]
    rms_t = np.arange(len(rms)) * HOP / SR
    blocks = per_second(rms_t * ENERGY_HZ, rms, max(1, int(np.ceil(duration * ENERGY_HZ))), "mean")
    energy = smooth(blocks, ENERGY_HZ)
    peak = float(energy.max()) if len(energy) else 0.0
    energy = energy / peak if peak > 0 else energy
    r = lambda xs: [round(float(x), 3) for x in xs]  # noqa: E731
    return BeatInfo(
        backend=backend, sha256=sha, duration_s=round(duration, 3), bpm=round(bpm, 1), beats=r(beats),
        downbeats=r(downbeats), phrases=r(downbeats[::4]), drops=r(snap(find_drops(energy, ENERGY_HZ), beats)),
        energy=r(energy), energy_mean=round(float(energy.mean()) if len(energy) else 0.0, 3),
    )


def beats_for(path: Path, cache_dir: Path, run: BytesRunner = run_bytes, backend: str = "auto") -> BeatInfo:
    """Analyse a track, reusing music/.cache/beats/<sha256>-<backend>.json when the file content is unchanged."""
    if not path.is_file():
        raise BeatsError(f"no such track: {path}")
    chosen = resolve_backend(backend)
    sha = file_sha256(path)
    cache = cache_dir / f"{sha[:16]}-{chosen}.json"
    if cache.exists():
        data = read_json(cache)
        if data.get("version") == ANALYSIS_VERSION and data.get("sha256") == sha and data.get("backend") == chosen:
            return BeatInfo.model_validate(data)
    try:
        info = analyse(decode_mono(path, run), sha, chosen)
    except FFmpegError as e:
        raise BeatsError(str(e)) from e
    write_json(cache, info.model_dump(mode="json"))
    return info
