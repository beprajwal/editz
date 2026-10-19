"""Synthetic stills made with ffmpeg, so look/text tests need no real footage.

testsrc2 has saturated colours and gradients; `gradients` gives smooth ramps; `color` gives flat fields
whose luminance is known exactly (for the contrast picker); `noise` exercises every LUT cell.
"""
import shutil
import subprocess
from pathlib import Path

import pytest

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not on PATH")

SOURCES = {
    "testsrc2": "testsrc2=s={w}x{h}",
    "bars": "smptehdbars=s={w}x{h}",
    # explicit colours, endpoints and speed=0: with only a seed, `gradients` differs run to run
    "gradient": "gradients=s={w}x{h}:c0=0x1b2a49:c1=0xf2c38b:c2=0xd1495b:c3=0x00798c:n=4:x0=0:y0=0:x1={w}:y1={h}:speed=0.00001",
    "noise": "color=c=gray:s={w}x{h},noise=alls=100:allf=u",
}


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y", *args], check=True)


def still(path: Path, kind: str = "testsrc2", width: int = 320, height: int = 180) -> Path:
    _ffmpeg("-f", "lavfi", "-i", SOURCES[kind].format(w=width, h=height), "-frames:v", "1", str(path))
    return path


def flat(path: Path, colour: str, width: int = 108, height: int = 192) -> Path:
    """A flat colour field, e.g. flat(p, 'white') or flat(p, '0x202020'), generated in RGB so values are exact."""
    _ffmpeg("-f", "lavfi", "-i", f"color=c={colour}:s={width}x{height},format=rgb24", "-frames:v", "1", str(path))
    return path


def split(path: Path, top: str, bottom: str, width: int = 108, height: int = 192) -> Path:
    """Top half one colour, bottom half another (text placed top vs bottom sees different backgrounds)."""
    _ffmpeg("-f", "lavfi", "-i", f"color=c={top}:s={width}x{height // 2},format=rgb24",
            "-f", "lavfi", "-i", f"color=c={bottom}:s={width}x{height - height // 2},format=rgb24",
            "-filter_complex", "[0][1]vstack", "-frames:v", "1", str(path))
    return path


def clip(path: Path, seconds: int = 1, fps: int = 10, width: int = 160, height: int = 90) -> Path:
    _ffmpeg("-f", "lavfi", "-i", f"testsrc2=s={width}x{height}:r={fps}:d={seconds}",
            "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast", str(path))
    return path


def frames(folder: Path, count: int = 5, width: int = 128, height: int = 64) -> Path:
    """An equirect-shaped JPG sequence named like stitch output (frame_1.jpg ... frame_<count>.jpg)."""
    folder.mkdir(parents=True, exist_ok=True)
    _ffmpeg("-f", "lavfi", "-i", f"testsrc2=s={width}x{height}:r=10", "-frames:v", str(count),
            "-start_number", "1", str(folder / "frame_%d.jpg"))
    return folder
