"""The hook opens on the most dynamic moment (issue #57): energy of a source's per-second signals, the best
opening of each candidate, and the Director's check on its first clip.

editz candidates writes analysis/<source>/scores.json: per-second 0..1 signals `gyro` (camera shake / turning),
`scene` (picture change) and `look` (colour and light). A second's energy is ENERGY_WEIGHTS over the signals the
source has (re-weighted when one is missing, e.g. no telemetry); an opening's energy is the mean over the hook
window (the first [agents] hook_max_s seconds) and its motion the mean of max(gyro, scene) over the first second.

The check: the first clip's opening must be within the top tier of the candidate pool's best openings (at least
HOOK_SLACK of the k-th best, k = max(3, a quarter of the pool), and of NEAR_BEST of the best), and its first second must move at least as much
as the source's median second. Sources without scores.json (hand-made projects) are not judged.
"""
import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from editz.fsutil import read_json
from editz.project import Project, source_dir

ENERGY_WEIGHTS = {"gyro": 0.5, "scene": 0.35, "look": 0.15}
HOOK_SLACK = 0.95
TOP_SHARE = 0.25
NEAR_BEST = 0.8  # ... and within 80% of the very best opening (a small pool's top quarter can be all calm)


@dataclass(frozen=True)
class Opening:
    source: str
    start_s: float
    energy: float
    motion: float  # first second


class HookSignals:
    """Per-second energy and motion per source, read once."""

    def __init__(self, project: Project):
        self.project = project
        self._cache: dict[str, tuple[np.ndarray, np.ndarray] | None] = {}

    def series(self, source: str) -> tuple[np.ndarray, np.ndarray] | None:
        if source not in self._cache:
            self._cache[source] = self._load(source)
        return self._cache[source]

    def _load(self, source: str) -> tuple[np.ndarray, np.ndarray] | None:
        path: Path = source_dir(self.project.root, "analysis", source) / "scores.json"
        try:
            data = read_json(path)
        except (OSError, ValueError):
            return None
        sig = {k: np.asarray(data[k], dtype=float) for k in ENERGY_WEIGHTS if isinstance(data.get(k), list)}
        if not sig:
            return None
        n = min(len(v) for v in sig.values())
        if n == 0:
            return None
        total = sum(ENERGY_WEIGHTS[k] for k in sig)
        energy = sum(ENERGY_WEIGHTS[k] / total * np.nan_to_num(v[:n]) for k, v in sig.items())
        moving = [np.nan_to_num(sig[k][:n]) for k in ("gyro", "scene") if k in sig]
        motion = np.maximum.reduce(moving) if moving else np.zeros(n)
        return np.asarray(energy), np.asarray(motion)

    @staticmethod
    def _mean(arr: np.ndarray, t0: float, t1: float) -> float:
        a, b = max(0, int(math.floor(t0))), max(int(math.floor(t0)) + 1, int(math.ceil(t1)))
        seg = arr[a:min(b, len(arr))]
        return float(seg.mean()) if len(seg) else 0.0

    def opening(self, source: str, start_s: float, window_s: float) -> Opening | None:
        s = self.series(source)
        if s is None:
            return None
        energy, motion = s
        return Opening(source, round(start_s, 3), round(self._mean(energy, start_s, start_s + window_s), 4),
                       round(self._mean(motion, start_s, start_s + 1.0), 4))

    def best_opening(self, source: str, in_s: float, out_s: float, window_s: float) -> Opening | None:
        """The best whole-second start inside a candidate window."""
        if self.series(source) is None:
            return None
        starts = [in_s] + [float(t) for t in range(math.ceil(in_s), int(max(in_s, out_s - 1.0)) + 1)]
        got = [o for o in (self.opening(source, t, window_s) for t in starts) if o is not None]
        return max(got, key=lambda o: (o.energy, o.motion)) if got else None

    def median_motion(self, source: str) -> float:
        s = self.series(source)
        return float(np.median(s[1])) if s is not None and len(s[1]) else 0.0


def ranked_openings(sig: HookSignals, pool: list[tuple[str, float, float]], window_s: float) -> list[Opening]:
    """Best opening of each candidate (source, in_s, out_s), highest energy first."""
    got = [o for o in (sig.best_opening(src, a, b, window_s) for src, a, b in pool) if o is not None]
    return sorted(got, key=lambda o: (-o.energy, -o.motion))


def hook_problems(sig: HookSignals, pool: list[tuple[str, float, float]], first_source: str, first_in_s: float,
                  first_out_s: float, window_s: float) -> list[str]:
    best = ranked_openings(sig, pool, window_s)
    mine = sig.opening(first_source, first_in_s, min(window_s, first_out_s - first_in_s))
    if mine is None or not best:
        return []
    k = min(len(best), max(3, math.ceil(TOP_SHARE * len(best))))
    bar = HOOK_SLACK * max(best[k - 1].energy, NEAR_BEST * best[0].energy)
    tips = ", ".join(f"{o.source} from {o.start_s:g}s (energy {o.energy:.2f})" for o in best[:3])
    out = []
    if mine.energy < bar:
        out.append(f"the hook (first clip, {first_source} from {first_in_s:g}s) has opening energy {mine.energy:.2f}, "
                   f"below the top {k} openings of the candidates ({bar:.2f}+): open on the most dynamic or scenic "
                   f"moment, e.g. {tips}")
    if mine.motion < sig.median_motion(first_source):
        out.append(f"the hook's first second is calmer than most of {first_source} (motion {mine.motion:.2f}): "
                   f"start the first clip where it moves (a turn, a pass, a reveal), e.g. {tips}")
    return out
