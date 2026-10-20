"""Deterministic synthetic reference media and bounded ffmpeg process helpers."""
from dataclasses import dataclass
from pathlib import Path
import hashlib
import json
import math

import numpy as np

from editz.assetlib.canonical import canonical_json
from editz.raster import ffmpeg_argv, run_bytes

REFERENCE_VERSION = "reference-v1"


class RenderError(ValueError):
    pass


def checked(cmd, *, timeout=30, stdin=None, max_output=2 * 1024 * 1024, run=run_bytes):
    code, output, error = run(cmd, timeout, stdin)
    if code:
        raise RenderError(f"process failed ({code}): {error[-1000:]}")
    if len(output) > max_output or len(error.encode()) > max_output:
        raise RenderError("process output exceeded its limit")
    return output, error


def file_hash(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def reference_frame(width, height, frame, frames, variant=0):
    """Gradient, edge chart, moving disc, and an anonymous rider silhouette."""
    y, x = np.mgrid[:height, :width]
    x, y = x / width, y / height
    rgb = np.stack((45 + 150 * x, 50 + 135 * y, 80 + 75 * (1 - x)), axis=-1)
    if variant:
        rgb = rgb[..., [2, 0, 1]].copy()
    chart = (y > .08) & (y < .23) & (x > .1) & (x < .9)
    stripes = (np.floor(x * 24) % 2) * 130 + 60
    rgb[chart] = stripes[chart, None]
    progress = frame / max(frames - 1, 1)
    disc = ((x - (.2 + .6 * progress)) / .075) ** 2 + ((y - .36) / .05) ** 2 < 1
    rgb[disc] = (225, 155, 65) if not variant else (65, 195, 220)
    head = ((x - .5) / .055) ** 2 + ((y - .57) / .04) ** 2 < 1
    body = (abs(x - .5) < .075) & (y > .61) & (y < .77)
    legs = (y >= .77) & (y < .91) & (abs(abs(x - .5) - (y - .77) * .45) < .025)
    arms = (y > .63) & (y < .76) & (abs(abs(x - .5) - (y - .63) * .7 - .05) < .02)
    rgb[head | body | legs | arms] = (38, 42, 48)
    return np.round(rgb).astype(np.uint8)


@dataclass(frozen=True)
class ReferencePair:
    a: Path
    b: Path
    width: int
    height: int
    fps: float
    frames: int
    data_sha256: str


def reference_pair(workdir, *, width=1080, height=1920, fps=30.0, duration=4.0,
                   timeout=30, max_video_bytes=64 * 1024 * 1024, run=run_bytes):
    if type(width) is not int or type(height) is not int or width % 2 or height % 2:
        raise RenderError("reference dimensions must be even integers")
    if not 2 <= width <= 1920 or not 2 <= height <= 1920 or not math.isfinite(fps) or not 1 <= fps <= 60:
        raise RenderError("reference dimensions or frame rate exceed limits")
    if not math.isfinite(duration) or not 0 < duration <= 4:
        raise RenderError("reference duration must be in (0, 4]")
    frames = min(math.floor(4 * fps + 1e-8), max(2, round(duration * fps)))
    settings = dict(version=REFERENCE_VERSION, width=width, height=height, fps=fps, frames=frames)
    key = hashlib.sha256(canonical_json(settings)).hexdigest()
    directory = Path(workdir) / key[:20]
    directory.mkdir(parents=True, exist_ok=True)
    paths = [directory / f"{name}.mp4" for name in ("a", "b")]
    marker = directory / "reference.json"
    if marker.is_file() and all(path.is_file() for path in paths):
        previous = json.loads(marker.read_text())
        hashes = [file_hash(path) for path in paths]
        if previous.get("hashes") == hashes:
            return ReferencePair(*paths, width, height, fps, frames,
                                 hashlib.sha256(canonical_json(hashes)).hexdigest())
    for variant, path in enumerate(paths):
        raw = directory / "reference.rgb"
        try:
            with raw.open("wb") as handle:
                for frame in range(frames):
                    handle.write(reference_frame(width, height, frame, frames, variant).tobytes())
            checked(ffmpeg_argv("-threads", "1", "-f", "rawvideo", "-pixel_format", "rgb24",
                    "-video_size", f"{width}x{height}", "-framerate", str(fps), "-i", str(raw),
                    "-an", "-c:v", "libx264", "-preset", "ultrafast", "-qp", "0", "-threads", "1",
                    "-pix_fmt", "yuv420p", "-video_track_timescale", "90000",
                    "-fs", str(max_video_bytes), str(path)), timeout=timeout, run=run)
            if not path.is_file() or not 0 < path.stat().st_size < max_video_bytes:
                raise RenderError("reference output is missing or exceeds its cap")
        finally:
            raw.unlink(missing_ok=True)
    hashes = [file_hash(path) for path in paths]
    marker.write_text(json.dumps(settings | {"hashes": hashes}))
    return ReferencePair(*paths, width, height, fps, frames,
                         hashlib.sha256(canonical_json(hashes)).hexdigest())
