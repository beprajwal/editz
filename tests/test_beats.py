from pathlib import Path

import numpy as np
import pytest
from media import click_track, needs_ffmpeg

from editz.beats import BeatsError, beats_for, downbeat_phase, file_sha256, find_drops, snap


def test_downbeat_phase():
    assert downbeat_phase(np.array([1, 5, 1, 1, 1, 5, 1, 1.0])) == 1
    assert downbeat_phase(np.ones(8)) == 0


def test_find_drops():
    energy = np.concatenate([np.full(80, 0.2), np.full(80, 1.0)])  # 10 Hz: quiet 8 s, then loud
    (drop,) = find_drops(energy, 10)
    assert drop == pytest.approx(8.0, abs=0.3)
    assert find_drops(np.full(100, 0.9), 10) == []
    assert find_drops(np.array([]), 10) == []


def test_snap():
    assert snap([7.6, 3.0], np.array([2.0, 7.5, 8.0])) == [7.5, 3.0]
    assert snap([1.0], np.array([])) == [1.0]


def test_file_sha256(tmp_path: Path):
    p = tmp_path / "a.bin"
    p.write_bytes(b"abc")
    assert file_sha256(p) == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


@needs_ffmpeg
def test_click_track_analysis(tmp_path: Path):
    track = click_track(tmp_path / "click120.mp3", bpm=120, seconds=16, drop_at=8)
    info = beats_for(track, tmp_path / "cache")
    assert info.bpm == pytest.approx(120, abs=2)
    assert info.duration_s == pytest.approx(16, abs=0.1)
    gaps = np.diff(info.beats)
    assert np.all(np.abs(gaps - 0.5) < 0.05)
    assert len(info.beats) >= 25
    # accents every 4th beat (on the even seconds): downbeats 2 s apart, on even seconds
    assert np.allclose(np.diff(info.downbeats), 2.0, atol=0.06)
    assert all(abs(t / 2 - round(t / 2)) * 2 < 0.08 for t in info.downbeats)
    assert info.phrases == info.downbeats[::4]
    assert len(info.drops) == 1 and info.drops[0] == pytest.approx(8.0, abs=0.05)  # snapped onto the beat
    assert len(info.energy) == pytest.approx(160, abs=2) and max(info.energy) == 1.0
    assert (tmp_path / "cache" / f"{info.sha256[:16]}-editz.json").exists()


@needs_ffmpeg
def test_beats_cached_by_content(tmp_path: Path):
    track = click_track(tmp_path / "a.mp3", seconds=6)
    first = beats_for(track, tmp_path / "cache")
    copy = tmp_path / "renamed.mp3"
    copy.write_bytes(track.read_bytes())
    assert beats_for(copy, tmp_path / "cache", run=lambda c, t: (1, b"", "must not decode")) == first


def test_missing_or_silent_track(tmp_path: Path):
    with pytest.raises(BeatsError, match="no such track"):
        beats_for(tmp_path / "nope.mp3", tmp_path / "cache")
    (tmp_path / "x.mp3").write_bytes(b"junk")
    with pytest.raises(BeatsError, match="cannot decode"):
        beats_for(tmp_path / "x.mp3", tmp_path / "cache", run=lambda c, t: (1, b"", "Invalid data"))
    with pytest.raises(BeatsError, match="no audio"):
        beats_for(tmp_path / "x.mp3", tmp_path / "cache", run=lambda c, t: (0, b"\0" * 16, ""))


@needs_ffmpeg
def test_silent_track_is_a_clear_error(tmp_path: Path):
    import subprocess
    silent = tmp_path / "silence.mp3"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-t", "6",
                    str(silent)], check=True)
    with pytest.raises(BeatsError, match="silent"):
        beats_for(silent, tmp_path / "cache")
