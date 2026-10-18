"""What ffprobe says about an output file: frame counts and stream details (host side)."""
import json
from pathlib import Path

from editz.raster import BytesRunner, run_bytes


class MediaError(Exception):
    pass


def ffprobe_json(path: Path, run: BytesRunner = run_bytes, *extra: str) -> dict:
    code, out, err = run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams",
                          *extra, str(path)], 120, None)
    if code != 0:
        raise MediaError(f"ffprobe failed on {path}: {err.strip() or f'exit {code}'}")
    return json.loads(out or b"{}")


def count_frames(path: Path, run: BytesRunner = run_bytes) -> int:
    """Video packets in the first video stream (one per frame for H.264 in MP4), counted without decoding."""
    code, out, err = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries",
                          "stream=nb_read_packets", "-of", "csv=p=0", str(path)], 120, None)
    text = (out or b"").decode().strip().rstrip(",")
    if code != 0 or not text.isdigit():
        raise MediaError(f"cannot count the frames of {path}: {err.strip() or text or f'exit {code}'}")
    return int(text)
