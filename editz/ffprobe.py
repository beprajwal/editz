"""Host-side ffprobe: fills photo dimensions the SDK doesn't report, and checks imported MP4s."""
import json
from fractions import Fraction
from pathlib import Path

from pydantic import BaseModel

from editz.proc import run_capture
from editz.sdkrun import CaptureRunner

FFPROBE_TIMEOUT = 60


class VideoInfo(BaseModel):
    codec: str
    width: int
    height: int
    fps: float | None = None
    fps_exact: str | None = None  # ffprobe's r_frame_rate as written ("30000/1001"): the exact rate
    duration_s: float | None = None
    nb_frames: int | None = None


def ffprobe_cmd(path: Path) -> list[str]:
    return ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)]


def _rate(value: str | None) -> float | None:
    if not value or value in ("0/0", "0"):
        return None
    try:
        return round(float(Fraction(value)), 6)
    except (ValueError, ZeroDivisionError):
        return None


def _exact(value: str | None) -> str | None:
    if _rate(value) is None:
        return None
    f = Fraction(value)
    return f"{f.numerator}/{f.denominator}"


def _float(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_ffprobe(text: str) -> VideoInfo:
    data = json.loads(text)
    stream = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    if stream is None:
        raise ValueError("no video stream")
    fmt = data.get("format", {})
    nb = stream.get("nb_frames")
    return VideoInfo(
        codec=stream.get("codec_name", "unknown"),
        width=int(stream["width"]),
        height=int(stream["height"]),
        fps=_rate(stream.get("avg_frame_rate")) or _rate(stream.get("r_frame_rate")),
        fps_exact=_exact(stream.get("r_frame_rate")),
        duration_s=_float(stream.get("duration")) or _float(fmt.get("duration")),
        nb_frames=int(nb) if nb not in (None, "N/A") else None,
    )


def probe_file(path: Path, run: CaptureRunner = run_capture) -> VideoInfo:
    code, out, err = run(ffprobe_cmd(path), FFPROBE_TIMEOUT)
    if code != 0:
        raise ValueError(f"ffprobe failed on {path}: {err.strip() or f'exit {code}'}")
    try:
        return parse_ffprobe(out)
    except (ValueError, KeyError) as e:
        raise ValueError(f"ffprobe: {path}: {e}") from e
