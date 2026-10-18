"""Small ffmpeg/ffprobe helpers shared by the analysis stages (host side, never in the container)."""
import json
import subprocess
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import numpy as np

from editz.ffprobe import ffprobe_cmd
from editz.proc import run_capture
from editz.sdkrun import CaptureRunner

FFMPEG_TIMEOUT = 3600
BytesRunner = Callable[[list[str], int], tuple[int, bytes, str]]


class FFmpegError(Exception):
    pass


def ffmpeg(*args: str) -> list[str]:
    """An ffmpeg argv: quiet, never interactive, overwrite outputs."""
    return ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y", *args]


def run_ffmpeg(cmd: list[str], run: CaptureRunner = run_capture, timeout: int = FFMPEG_TIMEOUT) -> str:
    """Run an ffmpeg argv to completion; return stdout or raise FFmpegError with the stderr tail."""
    code, out, err = run(cmd, timeout)
    if code != 0:
        raise FFmpegError(f"ffmpeg failed (exit {code}): {err.strip()[-600:]}")
    return out


def run_bytes(cmd: list[str], timeout: int = FFMPEG_TIMEOUT) -> tuple[int, bytes, str]:
    """Like proc.run_capture, but stdout stays binary (raw frames, PCM)."""
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout)
    except FileNotFoundError:
        return 127, b"", f"`{cmd[0]}` not found on PATH — run `editz doctor`"
    except subprocess.TimeoutExpired:
        return 124, b"", f"timed out after {timeout}s: {' '.join(cmd)}"
    return p.returncode, p.stdout, p.stderr.decode(errors="replace")


def video_streams(path: Path, run: CaptureRunner = run_capture) -> list[dict]:
    """ffprobe's video streams (cover art excluded), in file order."""
    code, out, err = run(ffprobe_cmd(path), 60)
    if code != 0:
        raise FFmpegError(f"ffprobe failed on {path}: {err.strip() or f'exit {code}'}")
    streams = json.loads(out).get("streams", [])
    return [s for s in streams
            if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")]


def gray_frame(path: Path, t: float, width: int, height: int, run: BytesRunner = run_bytes) -> np.ndarray:
    """One frame at time t, scaled to width x height, as a float32 luma array in 0..255."""
    cmd = ffmpeg("-ss", f"{t:.3f}", "-i", str(path), "-frames:v", "1",
                 "-vf", f"scale={width}:{height}:flags=area,format=gray", "-f", "rawvideo", "-")
    code, out, err = run(cmd, 120)
    if code != 0 or len(out) < width * height:
        raise FFmpegError(f"cannot decode a frame at {t:.2f}s of {path}: {err.strip()[-300:] or 'no frame'}")
    return np.frombuffer(out[: width * height], dtype=np.uint8).reshape(height, width).astype(np.float32)


def iter_raw_frames(cmd: list[str], frame_bytes: int) -> Iterator[bytes]:
    """Stream fixed-size raw frames from an ffmpeg argv that writes rawvideo to stdout.

    stderr is drained concurrently (a thread), so a chatty ffmpeg can't fill the pipe and stall."""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    tail: list[bytes] = []

    def drain() -> None:
        for line in proc.stderr:
            tail.append(line)
            del tail[:-50]  # keep the last lines only

    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    try:
        while True:
            chunk = proc.stdout.read(frame_bytes)
            if len(chunk) < frame_bytes:
                break
            yield chunk
    finally:
        proc.stdout.close()
        code = proc.wait()
        reader.join(timeout=5)
        proc.stderr.close()
    if code != 0:
        err = b"".join(tail).decode(errors="replace")
        raise FFmpegError(f"ffmpeg failed (exit {code}): {err.strip()[-600:]}")
