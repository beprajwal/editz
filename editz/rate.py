"""Exact frame rates. ffprobe and the SDK report 29.97 as a float, but the footage runs at 30000/1001; a float
in a frame-count calculation drifts (one dropped or repeated frame every few thousand), so every rate that
reaches ffmpeg or a frame count goes through a Fraction."""
from fractions import Fraction


def exact_fps(fps: float | Fraction | int | str) -> Fraction:
    """The rational rate behind a reported one: 25 -> 25, 29.97003 -> 30000/1001, 23.976 -> 24000/1001."""
    if isinstance(fps, (str, Fraction)):
        return Fraction(fps)  # ffprobe's "30000/1001", or a rational already known: trusted as is
    f = Fraction(fps)
    x = float(f)
    if abs(x - round(x)) <= 1e-3 * max(1.0, x) / 100:  # 25.0, 24.9999
        return Fraction(round(x))
    ntsc = Fraction(round(x * 1001 / 1000) * 1000, 1001)  # 23.976, 29.97, 59.94 -> n*1000/1001
    if abs(float(ntsc) - x) <= 5e-4 * x:
        return ntsc
    return f.limit_denominator(1001)


def fps_str(fps: Fraction | int) -> str:
    """For ffmpeg: "25" or "30000/1001"."""
    f = Fraction(fps)
    return str(f.numerator) if f.denominator == 1 else f"{f.numerator}/{f.denominator}"


def fps_json(fps: Fraction | int) -> int | float:
    """For reports: an int when whole, else a float."""
    f = Fraction(fps)
    return f.numerator if f.denominator == 1 else float(f)
