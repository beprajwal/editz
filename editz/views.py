"""Flat (rectilinear) views of an equirectangular frame, in ffmpeg v360's conventions.

Checked against ffmpeg 9.0.1 `v360=e:flat`: yaw 0 is the centre column of the equirect and +yaw
looks right (towards larger x); pitch 0 is the horizon and +pitch looks up. `fov` is always the
HORIZONTAL field of view in degrees; the vertical one follows from the output aspect ratio.
"""
import math
from dataclasses import dataclass
from pathlib import Path

from editz.ff import ffmpeg


def wrap_yaw(yaw: float) -> float:
    """Wrap to (-180, 180]."""
    w = (yaw + 180.0) % 360.0 - 180.0
    return 180.0 if w == -180.0 else w


@dataclass(frozen=True)
class View:
    yaw: float
    pitch: float
    fov: float
    width: int
    height: int

    @property
    def v_fov(self) -> float:
        half = math.tan(math.radians(self.fov) / 2) * self.height / self.width
        return math.degrees(2 * math.atan(half))

    def v360(self) -> str:
        return (f"v360=e:flat:yaw={self.yaw:g}:pitch={self.pitch:g}:h_fov={self.fov:g}:"
                f"v_fov={self.v_fov:.4f}:w={self.width}:h={self.height}")


def equirect_to_angles(x: float, y: float, width: int, height: int) -> tuple[float, float]:
    """Pixel position (x right, y down) in a width x height equirect -> (yaw, pitch) degrees."""
    return wrap_yaw((x / width - 0.5) * 360.0), (0.5 - y / height) * 180.0


def angles_to_equirect(yaw: float, pitch: float, width: int, height: int) -> tuple[float, float]:
    return (wrap_yaw(yaw) / 360.0 + 0.5) * width, (0.5 - pitch / 180.0) * height


def flat_to_angles(view: View, u: float, v: float) -> tuple[float, float]:
    """Pixel position (u right, v down) inside a rendered view -> (yaw, pitch) degrees on the sphere."""
    x = (2 * u / view.width - 1) * math.tan(math.radians(view.fov) / 2)
    y = (1 - 2 * v / view.height) * math.tan(math.radians(view.v_fov) / 2)
    z = 1.0
    p, w = math.radians(view.pitch), math.radians(view.yaw)
    y, z = y * math.cos(p) + z * math.sin(p), -y * math.sin(p) + z * math.cos(p)
    x, z = x * math.cos(w) + z * math.sin(w), -x * math.sin(w) + z * math.cos(w)
    return wrap_yaw(math.degrees(math.atan2(x, z))), math.degrees(math.atan2(y, math.hypot(x, z)))


def angles_to_flat(view: View, yaw: float, pitch: float) -> tuple[float, float] | None:
    """(yaw, pitch) -> pixel position inside the view, or None when the point is behind the camera."""
    a, b = math.radians(yaw), math.radians(pitch)
    x, y, z = math.cos(b) * math.sin(a), math.sin(b), math.cos(b) * math.cos(a)
    p, w = math.radians(view.pitch), math.radians(view.yaw)
    x, z = x * math.cos(w) - z * math.sin(w), x * math.sin(w) + z * math.cos(w)
    y, z = y * math.cos(p) - z * math.sin(p), y * math.sin(p) + z * math.cos(p)
    if z <= 1e-9:
        return None
    u = (x / z / math.tan(math.radians(view.fov) / 2) + 1) * view.width / 2
    v = (1 - y / z / math.tan(math.radians(view.v_fov) / 2)) * view.height / 2
    return u, v


def parse_size(text: str) -> tuple[int, int]:
    """'1080x1920' -> (1080, 1920)."""
    try:
        w, h = (int(p) for p in text.lower().split("x"))
    except ValueError as e:
        raise ValueError(f"size must look like 1080x1920, got {text!r}") from e
    if w < 16 or h < 16:
        raise ValueError(f"size too small: {text!r}")
    return w, h


def view_cmd(proxy: Path, t: float, view: View, out: Path) -> list[str]:
    """ffmpeg argv rendering one flat view of the proxy at time t to an image file."""
    return ffmpeg("-ss", f"{t:.3f}", "-i", str(proxy), "-frames:v", "1", "-vf", view.v360(), str(out))
