from pathlib import Path

import pytest
from media import click_track, dual_fisheye, equirect_clip, moving_box_clip, needs_ffmpeg

from editz.ff import FFmpegError, ffmpeg, gray_frame, iter_raw_frames, run_ffmpeg, video_streams
from editz.ffprobe import probe_file


def test_ffmpeg_argv_is_quiet_and_non_interactive():
    assert ffmpeg("-i", "a.mp4", "b.png") == [
        "ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y", "-i", "a.mp4", "b.png"]


def test_run_ffmpeg_reports_stderr():
    assert run_ffmpeg(["ffmpeg"], run=lambda cmd, t: (0, "out", "")) == "out"
    with pytest.raises(FFmpegError, match="exit 1.*Invalid data"):
        run_ffmpeg(["ffmpeg"], run=lambda cmd, t: (1, "", "Invalid data found"))


def test_gray_frame_error():
    with pytest.raises(FFmpegError, match="no frame"):
        gray_frame(Path("x.mp4"), 1.0, 8, 4, run=lambda cmd, t: (0, b"", ""))


@needs_ffmpeg
def test_fixture_media(tmp_path: Path):
    eq = equirect_clip(tmp_path / "eq.mp4")
    info = probe_file(eq)
    assert (info.width, info.height, info.fps, info.nb_frames) == (480, 240, 10.0, 120)
    assert gray_frame(eq, 1.0, 64, 32).mean() < 50 < gray_frame(eq, 6.0, 64, 32).mean()
    (s,) = video_streams(eq)
    assert (s["width"], s["height"]) == (480, 240)
    df = gray_frame(dual_fisheye(eq, tmp_path / "lrv.mp4"), 6.0, 64, 32)
    assert df[0:3, 0:4].mean() < 10 < df[12:20, 12:20].mean()  # black outside the fisheye circles
    assert probe_file(moving_box_clip(tmp_path / "box.mp4")).duration_s == pytest.approx(4.0, abs=0.05)
    assert click_track(tmp_path / "c.mp3", seconds=4).stat().st_size > 10_000


@needs_ffmpeg
def test_iter_raw_frames(tmp_path: Path):
    eq = equirect_clip(tmp_path / "eq.mp4")
    cmd = ffmpeg("-i", str(eq), "-frames:v", "3", "-vf", "scale=8:4,format=gray", "-f", "rawvideo", "-")
    assert [len(c) for c in iter_raw_frames(cmd, 32)] == [32, 32, 32]
    with pytest.raises(FFmpegError):
        list(iter_raw_frames(ffmpeg("-i", str(tmp_path / "missing.mp4"), "-f", "rawvideo", "-"), 32))


def test_iter_raw_frames_survives_chatty_stderr():
    """A child writing far more than a pipe buffer to stderr must not deadlock the reader."""
    import sys
    script = ("import sys; sys.stderr.write('e' * 300000); sys.stderr.flush(); "
              "sys.stdout.buffer.write(b'x' * 64); sys.stdout.flush()")
    assert [len(c) for c in iter_raw_frames([sys.executable, "-c", script], 32)] == [32, 32]
    with pytest.raises(FFmpegError, match="exit 3.*eeee"):
        list(iter_raw_frames([sys.executable, "-c", "import sys; sys.stderr.write('e' * 400000); sys.exit(3)"], 32))
