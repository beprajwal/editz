"""Where a plan's sound effects land (v0.9, issue #92): `SfxCue.at` anchors -> reel seconds.

An anchor names a point of the composed reel, so a cue stays on its cut, beat or drop when the edit is retimed:
- `cut:<clip>`: the cut into that clip (its first reel frame; the first clip's is 0)
- `beat:<n>`, `downbeat:<n>`, `drop:<n>`: the n-th (1-based) of the music's beats / downbeats / drops that play
  at or after reel time 0 (the track's grid, offset by `music.start_s`)
- `cue:<role>[:<n>]`: the start of the n-th text cue with that role (hook, caption, cta)
- `ramp:<clip>[:<n>]`: the n-th point inside that clip where its playback speed changes (a speed ramp's end)

Resolution is a pure function of the plan, its timeline and the beat grid. An authored cue whose anchor isn't on
this reel (beat 400 of a 15 s reel) is a plan problem; an automatic one (`auto`, written by the auto-sfx pass) is
dropped, and so is an automatic cue that an authored cue replaces (same anchor, or within REPLACE_S of it).
"""
from dataclasses import dataclass, field

REPLACE_S = 0.25  # an authored cue this close to an automatic one replaces it


class SfxCueError(ValueError):
    pass


@dataclass(frozen=True)
class Anchors:
    """Every anchor point of one composed reel, in reel seconds."""

    duration_s: float
    cuts: dict[str, float] = field(default_factory=dict)  # clip id -> reel start
    ramps: dict[str, list[float]] = field(default_factory=dict)  # clip id -> reel times of its speed changes
    beats: list[float] = field(default_factory=list)
    downbeats: list[float] = field(default_factory=list)
    drops: list[float] = field(default_factory=list)
    cues: dict[str, list[float]] = field(default_factory=dict)  # role -> start times, in plan order


@dataclass(frozen=True)
class PlacedCue:
    index: int  # into plan.sfx
    cue: object  # the SfxCue
    t: float  # reel seconds that `cue.align` lands on


def _on_reel(times, duration_s: float) -> list[float]:
    return [round(t, 6) for t in times if -1e-6 <= t <= duration_s + 1e-6]


def anchors_for(plan, timings, beats=(), downbeats=(), drops=(), duration_s: float | None = None) -> Anchors:
    """The anchor table of a reel. `timings` are editz.timeline ClipTimings in plan order; beats, downbeats and
    drops are TRACK seconds (BeatInfo), shifted here by the plan's music start."""
    duration = duration_s if duration_s is not None else (timings[-1].end_s if timings else 0.0)
    start = plan.music.start_s
    ramps = {}
    for t in timings:
        changes, acc, fps = [], 0.0, float(t.fps)
        for a, b in zip(t.pieces, t.pieces[1:]):
            acc += a.frames / fps / a.speed
            if a.speed != b.speed:
                changes.append(round(t.start_s + acc, 6))
        ramps[t.clip_id] = changes
    cues: dict[str, list[float]] = {}
    for c in plan.cues:
        cues.setdefault(c.role, []).append(c.start_s)
    return Anchors(duration_s=duration, cuts={t.clip_id: round(t.start_s, 6) for t in timings}, ramps=ramps,
                   beats=_on_reel((b - start for b in beats), duration),
                   downbeats=_on_reel((b - start for b in downbeats), duration),
                   drops=_on_reel((b - start for b in drops), duration), cues=cues)


def resolve_at(at: float | str, anchors: Anchors) -> float | None:
    """Reel seconds of `at`, or None when the anchor is not on this reel."""
    if not isinstance(at, str):
        return float(at) if at <= anchors.duration_s + 1e-6 else None
    kind, _, rest = at.partition(":")
    name, _, nth = rest.partition(":")
    if kind == "cut":
        return anchors.cuts.get(name)
    if kind == "ramp":
        points = anchors.ramps.get(name, [])
        k = int(nth or 1)
        return points[k - 1] if k <= len(points) else None
    if kind == "cue":
        starts = anchors.cues.get(name, [])
        k = int(nth or 1)
        return starts[k - 1] if k <= len(starts) else None
    grid = {"beat": anchors.beats, "downbeat": anchors.downbeats, "drop": anchors.drops}[kind]
    k = int(name)
    return grid[k - 1] if k <= len(grid) else None


def resolve_cues(sfx, anchors: Anchors) -> list[PlacedCue]:
    """Every cue that plays, in time order (ties: plan order). Raises SfxCueError for an authored cue whose
    anchor isn't on the reel."""
    authored, automatic = [], []
    for i, cue in enumerate(sfx):
        t = resolve_at(cue.at, anchors)
        if t is None:
            if cue.auto:
                continue
            raise SfxCueError(f"sfx {i} ({cue.sound.ref}): {cue.at!r} is not on this reel "
                              f"({anchors.duration_s:.2f} s)")
        (automatic if cue.auto else authored).append(PlacedCue(i, cue, t))
    taken = {c.cue.at for c in authored if isinstance(c.cue.at, str)}
    kept = [c for c in automatic if c.cue.at not in taken
            and all(abs(c.t - a.t) > REPLACE_S for a in authored)]
    return sorted(authored + kept, key=lambda c: (c.t, c.index))
