"""No black frames: a deterministic check of a finished video (export runs it on every output file).

Two parts, both measured by ffmpeg, never judged by eye:
- whole frames: ffmpeg `blackdetect` (pix_th PIX_TH, picture share PIC_TH, minimum duration half a frame, so
  one black frame is caught) anywhere: the start, the end, between clips, inside a transition;
- black edges: bars from a reframe that ran off the stitched picture or a letterbox. Frames sampled at EDGE_FPS,
  scaled small; a band EDGE_BAND of the frame wide along any side whose brightest pixel is under EDGE_MAX is a
  black edge (real dark footage still has some light in a band; a bar has none).
"""
import math
import re
from pathlib import Path

import numpy as np

from editz.raster import BytesRunner, RasterError, ffmpeg_argv, run_bytes

PIX_TH = 0.10
PIC_TH = 0.98
EDGE_FPS = 4.0
EDGE_BAND = 0.02
EDGE_MAX = 16  # 8-bit luma (limited-range black is 16)
EDGE_WIDTH = 108


class BlackFrames(Exception):
    pass


_BLACK = re.compile(r"black_start:\s*([\d.]+)\s+black_end:\s*([\d.]+)\s+black_duration:\s*([\d.]+)")


def black_spans(path: Path, fps: float, run: BytesRunner = run_bytes) -> list[tuple[float, float]]:
    """[(start, end)] seconds of (near-)black frames."""
    d = min(0.04, 0.5 / max(fps, 1.0))
    cmd = ffmpeg_argv("-loglevel", "info", "-i", str(path), "-an", "-vf", f"blackdetect=d={d:.4f}:pix_th={PIX_TH}:pic_th={PIC_TH}",
                      "-f", "null", "-")
    code, _, err = run(cmd, 3600, None)
    if code != 0:
        raise BlackFrames(f"blackdetect failed on {path.name}: {err.strip()[-300:]}")
    return [(float(a), float(b)) for a, b, _ in _BLACK.findall(err)]


def black_edges(path: Path, size: tuple[int, int], run: BytesRunner = run_bytes) -> list[dict]:
    """[{t, side}] of sampled frames with a black band along a side."""
    w, h = size
    sw = EDGE_WIDTH if w <= h else round(EDGE_WIDTH * w / h)
    sw += sw % 2
    sh = max(2, round(sw * h / w / 2) * 2)
    cmd = ffmpeg_argv("-i", str(path), "-an", "-vf", f"fps={EDGE_FPS:g},scale={sw}:{sh}:flags=area,format=gray",
                      "-f", "rawvideo", "-pix_fmt", "gray", "-")
    code, out, err = run(cmd, 3600, None)
    if code != 0:
        raise BlackFrames(f"edge check failed on {path.name}: {err.strip()[-300:]}")
    frames = np.frombuffer(out, np.uint8)
    n = len(frames) // (sw * sh)
    frames = frames[: n * sw * sh].reshape(n, sh, sw)
    bx, by = max(1, math.ceil(EDGE_BAND * sw)), max(1, math.ceil(EDGE_BAND * sh))
    hits = []
    for k, f in enumerate(frames):
        for side, band in (("top", f[:by]), ("bottom", f[-by:]), ("left", f[:, :bx]), ("right", f[:, -bx:])):
            if int(band.max()) < EDGE_MAX:
                hits.append({"t": round(k / EDGE_FPS, 3), "side": side})
    return hits


def check_video(path: Path, fps: float, size: tuple[int, int], run: BytesRunner = run_bytes) -> dict:
    """{"ok", "black": [[start, end]], "edges": [{t, side}]} for one file."""
    try:
        spans = black_spans(path, fps, run)
        edges = black_edges(path, size, run)
    except RasterError as e:
        raise BlackFrames(str(e)) from e
    return {"ok": not spans and not edges, "black": [[round(a, 3), round(b, 3)] for a, b in spans],
            "edges": edges[:20], "edge_hits": len(edges)}


def describe(result: dict) -> str:
    parts = []
    if result["black"]:
        parts.append("black frames at " + ", ".join(f"{a:g}-{b:g}s" for a, b in result["black"][:5]))
    if result["edge_hits"]:
        e = result["edges"][0]
        parts.append(f"{result['edge_hits']} sampled frame(s) with a black edge (first: {e['side']} at {e['t']:g}s)")
    return "; ".join(parts) or "no black frames"
