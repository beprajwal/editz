import json
from pathlib import Path

import pytest

from editz.ffprobe import ffprobe_cmd, parse_ffprobe, probe_file

MP4 = {
    "streams": [
        {"codec_type": "audio", "codec_name": "aac"},
        {"codec_type": "video", "codec_name": "h264", "width": 3840, "height": 1920,
         "avg_frame_rate": "30000/1001", "r_frame_rate": "30000/1001", "duration": "4.004", "nb_frames": "120"},
    ],
    "format": {"duration": "4.010"},
}
INSP = {"streams": [{"codec_type": "video", "codec_name": "mjpeg", "width": 11904, "height": 5952,
                     "r_frame_rate": "25/1"}], "format": {"format_name": "jpeg_pipe"}}


def test_parse_mp4():
    info = parse_ffprobe(json.dumps(MP4))
    assert (info.codec, info.width, info.height, info.nb_frames) == ("h264", 3840, 1920, 120)
    assert info.fps == pytest.approx(29.97003)
    assert info.duration_s == pytest.approx(4.004)


def test_parse_photo_has_no_duration():
    info = parse_ffprobe(json.dumps(INSP))
    assert (info.width, info.height, info.duration_s, info.nb_frames) == (11904, 5952, None, None)


def test_parse_rejects_audio_only():
    with pytest.raises(ValueError, match="no video stream"):
        parse_ffprobe(json.dumps({"streams": [{"codec_type": "audio"}]}))


def test_probe_file_uses_runner(tmp_path: Path):
    seen = []

    def run(cmd, timeout):
        seen.append(cmd)
        return 0, json.dumps(MP4), ""

    assert probe_file(tmp_path / "a.mp4", run=run).width == 3840
    assert seen == [ffprobe_cmd(tmp_path / "a.mp4")]


def test_probe_file_error(tmp_path: Path):
    with pytest.raises(ValueError, match="Invalid data"):
        probe_file(tmp_path / "a.mp4", run=lambda c, t: (1, "", "Invalid data found"))


def test_rate_tolerates_garbage():
    from editz.ffprobe import _rate

    assert _rate("1/0") is None and _rate("abc") is None and _rate("30/1") == 30.0
