import json
import subprocess
from pathlib import Path

import numpy as np
import pytest
from media import click_track, needs_ffmpeg, peaky_track

from editz.audio import AudioError, bed_filter, duck_filter, loudness, render_bed, renormalise
from editz.edit import MusicCue


def music(**kw) -> MusicCue:
    return MusicCue.model_validate_json(json.dumps({"track": "click", **kw}))


def test_bed_filter():
    f = bed_filter(music(start_s=4.0, fade_in_s=0.5, fade_out_s=1.0, duck=[{"start_s": 2.0, "end_s": 3.0}]), 6.0)
    assert f.split(",")[:5] == ["atrim=start=4:duration=6", "asetpts=PTS-STARTPTS", "apad=whole_dur=6",
                                "afade=t=in:st=0:d=0.5", "afade=t=out:st=5:d=1"]
    assert f.endswith(duck_filter(2.0, 3.0, -12.0))
    assert duck_filter(2.0, 3.0, -12.0) == "volume='1-0.748811*clip(min((t-1.8)/0.2,(3.2-t)/0.2),0,1)':eval=frame"
    assert bed_filter(music(fade_out_s=0.0), 2.0) == "atrim=start=0:duration=2,asetpts=PTS-STARTPTS,apad=whole_dur=2"


def _rms_db(path: Path, t0: float, t1: float) -> float:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", "48000", "-f", "f32le", "-"],
                         capture_output=True, check=True).stdout
    a = np.frombuffer(raw, np.float32)[int(t0 * 48000):int(t1 * 48000)]
    return 20 * np.log10(np.sqrt(np.mean(a.astype(float) ** 2)) + 1e-12)


@needs_ffmpeg
def test_bed_hits_the_target_loudness(tmp_path: Path):
    track = click_track(tmp_path / "click.mp3", bpm=120, seconds=16)
    report = render_bed(track, music(start_s=9.0, fade_out_s=0.5), 6.0, tmp_path / "bed.m4a", -14.0, -1.0, 192)
    assert report["normalization"] == "limited" and report["input_lufs"] < -10
    measured = loudness(tmp_path / "bed.m4a")
    assert measured["lufs"] == pytest.approx(-14.0, abs=1.0) and measured["true_peak"] <= -1.0
    info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams",
                                      str(tmp_path / "bed.m4a")], capture_output=True, check=True).stdout)
    (s,) = info["streams"]
    assert (s["codec_name"], s["sample_rate"], s["channels"]) == ("aac", "48000", 2)
    assert float(s["duration"]) == pytest.approx(6.0, abs=0.05)


@needs_ffmpeg
def test_duck_and_padding(tmp_path: Path):
    track = click_track(tmp_path / "click.mp3", bpm=120, seconds=16)
    out = tmp_path / "bed.m4a"
    render_bed(track, music(start_s=9.0, fade_out_s=0.0, duck=[{"start_s": 2.0, "end_s": 4.0, "gain_db": -12.0}]),
               6.0, out, -14.0, -1.0, 192)
    assert _rms_db(out, 2.5, 3.5) == pytest.approx(_rms_db(out, 0.5, 1.5) - 12, abs=1.5)
    late = tmp_path / "late.m4a"
    render_bed(track, music(start_s=13.0, fade_out_s=0.0), 6.0, late, -14.0, -1.0, 192)  # 3 s of track, 3 s pad
    assert _rms_db(late, 4.0, 5.5) < -80


@needs_ffmpeg
def test_silent_or_missing_music(tmp_path: Path):
    silent = tmp_path / "silent.m4a"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", "3",
                    "-c:a", "aac", str(silent)], check=True)
    with pytest.raises(AudioError, match="silent"):
        render_bed(silent, music(), 2.0, tmp_path / "x.m4a", -14.0, -1.0, 192)
    with pytest.raises(AudioError, match="not found"):
        render_bed(tmp_path / "nope.mp3", music(), 2.0, tmp_path / "x.m4a", -14.0, -1.0, 192)
    assert not (tmp_path / "x.m4a").exists()


@needs_ffmpeg
def test_renormalise_to_another_target(tmp_path: Path):
    track = click_track(tmp_path / "click.mp3", bpm=120, seconds=16)
    bed = tmp_path / "bed.m4a"
    render_bed(track, music(start_s=9.0), 6.0, bed, -14.0, -1.0, 192)
    quieter = tmp_path / "q.m4a"
    renormalise(bed, quieter, -18.0, -1.0, 128)
    assert loudness(quieter)["lufs"] == pytest.approx(-18.0, abs=1.0)


@needs_ffmpeg
def test_short_beds_get_a_measured_gain_under_the_ceiling(tmp_path: Path):
    track = click_track(tmp_path / "click.mp3", bpm=120, seconds=16)
    for secs in (0.5, 1.0, 2.0, 2.9):
        out = tmp_path / f"short{secs}.m4a"
        report = render_bed(track, music(start_s=9.0, fade_out_s=0.0), secs, out, -14.0, -1.0, 192)
        assert report["normalization"] == "limited" and report["gain_db"] <= 24.0
        assert abs(report["predicted_lufs"] + 14.0) <= 0.5, report  # the make-up gain after the limiter
        m = loudness(out)
        assert m["lufs"] == pytest.approx(-14.0, abs=1.0), secs
        assert m["true_peak"] <= -1.0, secs  # the ceiling holds after AAC
    quiet = tmp_path / "q.m4a"
    renormalise(tmp_path / "short1.0.m4a", quiet, -18.0, -1.0, 128, duration_s=1.0)
    assert loudness(quiet)["lufs"] == pytest.approx(-18.0, abs=1.0)
    long = render_bed(track, music(start_s=9.0), 4.0, tmp_path / "long.m4a", -14.0, -1.0, 192)
    assert long["normalization"] == "limited" and long["true_peak_out"] <= -1.0


# Issue #53: the true-peak ceiling must hold AFTER the AAC encode, at every preset's bitrate, for the bed and for an
# export re-encode of an already-mastered draft (two lossy generations), on a brickwalled bed with inter-sample peaks.
@needs_ffmpeg
@pytest.mark.parametrize("kbps", [128, 192, 256, 384])
def test_peaky_bed_meets_the_ceiling_after_aac_at_every_bitrate(tmp_path: Path, kbps: int):
    track = peaky_track(tmp_path / "peaky.wav", seconds=12.0)
    bed = tmp_path / "bed.m4a"
    report = render_bed(track, music(start_s=1.0, fade_out_s=0.5), 8.0, bed, -14.0, -1.0, 256)
    m = loudness(bed)
    assert m["true_peak"] <= -1.0 and m["lufs"] == pytest.approx(-14.0, abs=1.0), (m, report)
    assert report["true_peak_out"] == m["true_peak"] and report["lufs_out"] == m["lufs"]
    for target in (-14.0, -16.0):  # same target (the reels/tiktok case) and a re-normalised one
        out = tmp_path / f"exp{target}.m4a"
        r = renormalise(bed, out, target, -1.0, kbps, duration_s=8.0)
        got = loudness(out)
        assert got["true_peak"] <= -1.0, (kbps, target, got, r)
        assert got["lufs"] == pytest.approx(target, abs=1.0), (kbps, target, got, r)


@needs_ffmpeg
def test_a_lower_ceiling_is_honoured(tmp_path: Path):
    track = peaky_track(tmp_path / "peaky.wav", seconds=12.0)
    out = tmp_path / "low.m4a"
    r = render_bed(track, music(start_s=1.0), 8.0, out, -14.0, -3.0, 192)
    assert loudness(out)["true_peak"] <= -3.0, r


def test_overshoot_retry_adds_headroom(tmp_path: Path, monkeypatch):
    """When the encoded file overshoots the ceiling, the encode is redone with more headroom (not just reported)."""
    import editz.audio as audio_mod
    peaks = iter([-0.2, -1.4])
    encodes: list[str] = []

    def fake_run(cmd, timeout, stdin=None):
        af = cmd[cmd.index("-af") + 1] if "-af" in cmd else ""
        if cmd[-1] != "-":  # an encode
            encodes.append(af)
            Path(cmd[-1]).write_bytes(b"x")
            return 0, b"", ""
        return 0, b"", "  I:  -14.0 LUFS\n  Peak:  -2.0 dBFS\n"

    monkeypatch.setattr(audio_mod, "loudness", lambda p, run=None: {"lufs": -14.0, "true_peak": next(peaks)})
    r = audio_mod.renormalise(tmp_path / "in.m4a", tmp_path / "out.m4a", -14.0, -1.0, 192, fake_run, 8.0)
    assert len(encodes) == 2 and r["attempts"] == 2 and r["true_peak_out"] == -1.4
    lim = [float(a.split("alimiter=limit=")[1].split(":")[0]) for a in encodes]
    assert lim[1] < lim[0]  # the second encode limits lower
