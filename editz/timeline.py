"""Reel timing: clip frames -> speed pieces -> exact output frame counts, cut times, time maps, beat check.

Each clip becomes a whole number of output frames, round(duration x fps), so every cut lands exactly on a frame
boundary of the reel and the reel's frame count is the sum of its clips'. Inside a clip, source time and reel
time map piecewise linearly through its speed pieces (placement uses this to find what is on screen when).
"""
import math
from dataclasses import dataclass
from fractions import Fraction

from editz.edit import ClipPlan
from editz.rate import exact_fps
from editz.stitch import StitchError, frame_range


class TimelineError(Exception):
    pass


def frame_of(t: float, fps: float) -> int:
    """Nearest frame index to source time t (round half up, as Plan 2a's frame_range)."""
    return math.floor(t * fps + 0.5)


def clip_frames(clip: ClipPlan, fps: float, frame_count: int) -> tuple[int, int]:
    """The clip's [start, end) source frames."""
    if clip.frames is not None:
        f0, f1 = clip.frames
        if f1 > frame_count:
            raise TimelineError(f"clip {clip.id}: frames {f0}-{f1} run past the source's {frame_count} frames")
        return f0, f1
    if clip.out_s * fps > frame_count + 0.5:  # no silent clamp: the plan asked for footage that isn't there
        raise TimelineError(f"clip {clip.id}: out_s {clip.out_s:g}s is past the end of the source "
                            f"({frame_count} frames = {frame_count / fps:.3f}s at {fps:g} fps)")
    try:
        return frame_range(clip.in_s, clip.out_s, fps, frame_count)
    except StitchError as e:
        raise TimelineError(f"clip {clip.id}: {e}") from e


@dataclass(frozen=True)
class Piece:
    start: int  # source frames [start, end)
    end: int
    speed: float
    blend: str  # none | blend | mci

    @property
    def frames(self) -> int:
        return self.end - self.start


@dataclass(frozen=True)
class ClipTiming:
    clip_id: str
    fps: Fraction  # source frame rate (exact: 30000/1001, not 29.97)
    f0: int
    f1: int
    pieces: tuple[Piece, ...]
    out_fps: Fraction
    out_frames: int
    start_frame: int  # first reel frame of this clip

    @property
    def start_s(self) -> float:
        return float(Fraction(self.start_frame) / self.out_fps)

    @property
    def duration_s(self) -> float:
        return float(Fraction(self.out_frames) / self.out_fps)

    @property
    def end_s(self) -> float:
        return self.start_s + self.duration_s

    def reel_time(self, t_src: float) -> float:
        """Reel seconds at which source time t_src is on screen (clamped to the clip)."""
        acc, fps = 0.0, float(self.fps)
        for p in self.pieces:
            a, b = p.start / fps, p.end / fps
            if t_src < b:
                return self.start_s + min(self.duration_s, acc + max(0.0, t_src - a) / p.speed)
            acc += (b - a) / p.speed
        return self.end_s

    def source_time(self, t_reel: float) -> float:
        """Source seconds on screen at reel time t_reel (clamped to the clip)."""
        left, fps = max(0.0, t_reel - self.start_s), float(self.fps)
        for p in self.pieces:
            span = p.frames / fps / p.speed
            if left < span:
                return p.start / fps + left * p.speed
            left -= span
        return self.f1 / fps


def _pieces(clip: ClipPlan, fps: float, f0: int, f1: int, base_blend: str, slow_blend: str) -> list[Piece]:
    def blend(speed: float, asked: str) -> str:
        if asked != "auto":
            return asked
        return slow_blend if speed < 1 else base_blend

    pieces, at = [], f0
    for seg in clip.speed:
        a, b = frame_of(seg.from_s, fps), frame_of(seg.to_s, fps)
        if a < f0 or b > f1:
            raise TimelineError(f"clip {clip.id}: speed segment {seg.from_s:g}-{seg.to_s:g}s is outside the clip "
                                f"(frames {f0}-{f1})")
        if a > at:
            pieces.append(Piece(at, a, 1.0, blend(1.0, "auto")))
        if b > a:
            pieces.append(Piece(a, b, seg.speed, blend(seg.speed, seg.blend)))
        at = max(at, b)
    if at < f1:
        pieces.append(Piece(at, f1, 1.0, blend(1.0, "auto")))
    return pieces


def reel_timeline(items: list[tuple[ClipPlan, float | Fraction, int, int]], out_fps: int | Fraction,
                  base_blend: str, slow_blend: str) -> list[ClipTiming]:
    """items: (clip, source fps, f0, f1) in reel order. Rates are made exact (Fractions) first, so a 30000/1001
    clip in a 30000/1001 reel keeps every frame."""
    out, start, rate = [], 0, exact_fps(out_fps)
    for clip, fps, f0, f1 in items:
        src = exact_fps(fps)
        pieces = _pieces(clip, float(src), f0, f1, base_blend, slow_blend)
        exact = sum(Fraction(p.frames) / src / Fraction(p.speed).limit_denominator(10000) for p in pieces)
        n = max(1, math.floor(exact * rate + Fraction(1, 2)))
        out.append(ClipTiming(clip.id, src, f0, f1, tuple(pieces), rate, n, start))
        start += n
    return out


def cut_times(timings: list[ClipTiming]) -> list[float]:
    """Reel seconds of every cut (the start of each clip after the first)."""
    return [t.start_s for t in timings[1:]]


@dataclass(frozen=True)
class BeatCut:
    t: float  # reel seconds
    beat: float | None  # nearest beat, track seconds (None: the track has no beats)
    off_frames: float | None  # (cut - beat) in output frames; None without beats


def check_beats(cuts: list[float], beats: list[float], offset_s: float, fps: int | Fraction,
                tolerance_frames: float) -> tuple[bool, list[BeatCut]]:
    """Every cut must sit within tolerance_frames of a beat (track time = reel time + the music's start offset)."""
    report = []
    for c in cuts:
        t = c + offset_s
        if not beats:
            report.append(BeatCut(round(c, 4), None, None))
            continue
        b = min(beats, key=lambda x: abs(x - t))
        report.append(BeatCut(round(c, 4), b, round((t - b) * float(fps), 3)))
    ok = all(r.off_frames is not None and abs(r.off_frames) <= tolerance_frames + 1e-6 for r in report)
    return ok, report
