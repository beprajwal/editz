"""Test doubles shared by the music tests."""
from pathlib import Path

from editz.beats import BeatInfo, file_sha256


def fake_analyse(bpm: float = 128.0, energy_mean: float = 0.6):
    """Stands in for beats.beats_for: fixed BPM/energy, the real content hash (so edits are detected)."""

    def analyse(path: Path, cache: Path) -> BeatInfo:
        return BeatInfo(sha256=file_sha256(path), duration_s=30.0, bpm=bpm, beats=[0.5], downbeats=[0.5],
                        phrases=[0.5], drops=[], energy=[energy_mean] * 10, energy_mean=energy_mean)

    return analyse
