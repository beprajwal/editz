"""ffmpeg-backed stills: run filter chains on images, read pixels into numpy, write PNGs atomically.

Host side only. Every call takes an injectable runner so tests can fake ffmpeg. (Plan 2b adds `editz/ff.py`
with general ffmpeg helpers; this module only covers the stills Plan 2c needs and does not depend on it.)
"""
import os
import re
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

import numpy as np

FFMPEG_TIMEOUT = 600
BytesRunner = Callable[[list[str], int, bytes | None], tuple[int, bytes, str]]


class RasterError(Exception):
    pass


def ffmpeg_argv(*args: str, binary: str = "ffmpeg") -> list[str]:
    """A quiet, non-interactive ffmpeg argv that overwrites outputs."""
    return [binary, "-hide_banner", "-nostdin", "-loglevel", "error", "-y", *args]


def run_bytes(cmd: list[str], timeout: int = FFMPEG_TIMEOUT, stdin: bytes | None = None) -> tuple[int, bytes, str]:
    """Run to completion with binary stdin/stdout. Never raises for a missing binary (127) or a timeout (124)."""
    try:
        p = subprocess.run(cmd, input=stdin, capture_output=True, timeout=timeout)
    except FileNotFoundError:
        return 127, b"", f"`{cmd[0]}` not found on PATH — run `editz doctor`"
    except subprocess.TimeoutExpired:
        return 124, b"", f"timed out after {timeout}s: {' '.join(cmd)}"
    return p.returncode, p.stdout, p.stderr.decode(errors="replace")


def run_ff(cmd: list[str], run: BytesRunner = run_bytes, stdin: bytes | None = None,
           timeout: int = FFMPEG_TIMEOUT) -> bytes:
    code, out, err = run(cmd, timeout, stdin)
    if code != 0:
        raise RasterError(f"ffmpeg failed (exit {code}): {err.strip()[-600:]}")
    return out


_UNSAFE = re.compile(r"[\\':,;\[\]=]")


def filter_path(path: Path) -> str:
    """A path for use inside a filter argument (lut3d=file=..., ass=...). ffmpeg's filter-graph escaping
    is fiddly, so editz refuses paths that would need it instead of escaping them."""
    s = str(path)
    if _UNSAFE.search(s):
        raise RasterError(f"{s}: paths used inside ffmpeg filters must not contain \\ ' : , ; [ ] or =")
    return s


def chain(*parts: str) -> str:
    """Join filter-chain fragments, skipping empty ones; 'null' when nothing is left."""
    kept = [p for p in parts if p]
    return ",".join(kept) if kept else "null"


def rgb_of(raw: bytes, width: int, height: int, bits: int = 8) -> np.ndarray:
    """Raw rgb24 / rgb48le bytes -> float array (height, width, 3) in 0..1."""
    dtype, scale = (np.uint8, 255.0) if bits == 8 else (np.dtype("<u2"), 65535.0)
    n = width * height * 3
    arr = np.frombuffer(raw, dtype=dtype)
    if arr.size != n:
        raise RasterError(f"expected {n} samples from ffmpeg, got {arr.size}")
    return arr.reshape(height, width, 3).astype(np.float64) / scale


def filter_rgb(pixels: np.ndarray, filters: str, run: BytesRunner = run_bytes, bits: int = 16) -> np.ndarray:
    """Push an (h, w, 3) 0..1 array through an ffmpeg filter chain; return the result as 0..1 floats."""
    h, w, _ = pixels.shape
    fmt = "rgb48le" if bits == 16 else "rgb24"
    dtype, scale = (np.dtype("<u2"), 65535) if bits == 16 else (np.uint8, 255)
    data = np.round(np.clip(pixels, 0, 1) * scale).astype(dtype).tobytes()
    cmd = ffmpeg_argv("-f", "rawvideo", "-pix_fmt", fmt, "-s", f"{w}x{h}", "-i", "-",
                      "-vf", chain(filters, f"format={fmt}"), "-f", "rawvideo", "-pix_fmt", fmt, "-")
    return rgb_of(run_ff(cmd, run, stdin=data), w, h, bits)


def read_rgb(path: Path, width: int, height: int, run: BytesRunner = run_bytes, pre: str = "") -> np.ndarray:
    """Decode the first frame of an image/video, optionally filtered, scaled to width x height, as 0..1 RGB."""
    cmd = ffmpeg_argv("-i", str(path), "-frames:v", "1",
                      "-vf", chain(pre, f"scale={width}:{height}:flags=area", "format=rgb24"),
                      "-f", "rawvideo", "-pix_fmt", "rgb24", "-")
    return rgb_of(run_ff(cmd, run), width, height)


def image_size(path: Path, run: BytesRunner = run_bytes) -> tuple[int, int]:
    """(width, height) of an image or the first video stream, via ffprobe."""
    code, out, err = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height", "-of", "csv=p=0:s=x", str(path)], 60, None)
    m = re.match(rb"\s*(\d+)x(\d+)", out or b"")
    if code != 0 or not m:
        raise RasterError(f"cannot read the size of {path}: {err.strip() or 'no video stream'}")
    return int(m[1]), int(m[2])


def temp_sibling(path: Path) -> Path:
    """A temp file name next to `path` (same folder, so os.replace is atomic), keeping the extension."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}.", suffix=path.suffix)
    os.close(fd)
    return Path(tmp)


def render_to(out: Path, make_cmd: Callable[[Path], list[str]], run: BytesRunner = run_bytes,
              timeout: int = FFMPEG_TIMEOUT) -> Path:
    """Run an ffmpeg argv that writes to a temp sibling of `out`, then move it into place: no partial outputs."""
    tmp = temp_sibling(out)
    try:
        run_ff(make_cmd(tmp), run, timeout=timeout)
        if not tmp.is_file() or tmp.stat().st_size == 0:
            raise RasterError(f"ffmpeg wrote nothing for {out}")
        os.chmod(tmp, 0o644)
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
    return out
