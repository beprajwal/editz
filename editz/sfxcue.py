"""Where a plan's sound effects land (v0.9, issue #92): `SfxCue.at` anchors -> reel seconds.

An anchor names a point of the composed reel, so a cue stays on its cut, beat or drop when the edit is retimed:
- `cut:<clip>`: the cut into that clip (its first reel frame; the first clip's is 0)
- `beat:<n>`, `downbeat:<n>`, `drop:<n>`: the n-th (1-based) of the music's beats / downbeats / drops that play
  at or after reel time 0 (the track's grid, offset by `music.start_s`)
- `cue:<role>[:<n>]`: the start of the n-th text cue with that role (hook, caption, cta)
- `ramp:<clip>[:<n>]`: the n-th point inside that clip where its playback speed changes (a speed ramp's end)

Resolution is a pure function of the plan, its timeline and the beat grid. An authored cue whose anchor isn't on
this reel (beat 400 of a 15 s reel) is a plan problem; an automatic one (`auto`, written by the auto-sfx pass) is
dropped, and so is an automatic cue that an authored cue replaces (same anchor, or within REPLACE_S of it) or that
repeats an earlier automatic cue of the same sound within REPLACE_S (a flash on a drop gets one impact), or
that lands within AUTO_GAP_S of an earlier automatic cue on another anchor (a drop just before a whoosh).

Auto-sfx (issue #93, `[sfx] auto`): auto_cues() adds, as anchors, a whoosh whose peak lands on every non-cut
transition (whoosh-low under a whip), a riser ending where each slow segment speeds up again, and an impact
starting on every `flash` and on the music's drops. Expansion appends them to plan.expanded.json (so a re-run
repeats them and the lockfile pins them); `subtle` keeps them well under the music, `bold` brings them forward.
"""
from dataclasses import dataclass, field

REPLACE_S = 0.25  # an authored cue this close to an automatic one replaces it
AUTO_GAP_S = 0.75  # automatic cues closer than this (on different anchors) would pile up: the later one in plan
# order (drops come last) is left out


AUTO_LEVELS = {  # gain_db per family, and how many of the music's drops get an impact
    "subtle": {"whoosh": -5.0, "riser": -8.0, "impact": -6.0, "drops": 1},
    "bold": {"whoosh": -1.0, "riser": -3.0, "impact": -2.0, "drops": 3},
}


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


def _speeds(clip) -> list[float]:
    """The clip's playback speeds in order, gaps at 1x included (editz.timeline's pieces, in source seconds)."""
    out, at = [], clip.in_s
    for seg in clip.speed:
        if at is not None and seg.from_s > at + 1e-6:
            out.append(1.0)
        out.append(seg.speed)
        at = seg.to_s
    if clip.out_s is None or (at is not None and at < clip.out_s - 1e-6):
        out.append(1.0)
    merged = [s for i, s in enumerate(out) if i == 0 or s != out[i - 1]]
    return merged


def approx_seconds(plan) -> float | None:
    """The reel's length from the plan alone (None when a clip is given in frames): bounds the drops auto-sfx
    marks. The exact timeline decides later; an anchor past the end is simply not placed."""
    total = 0.0
    for clip in plan.clips:
        if clip.in_s is None or clip.out_s is None:
            return None
        stretch = sum((s.to_s - s.from_s) * (1 / s.speed - 1) for s in clip.speed)
        total += clip.out_s - clip.in_s + stretch
    return total


def auto_cues(plan, level: str, drops=()) -> list:
    """The automatic cues for a plan (anchors, `auto` set), at most what fits beside its authored cues. `drops`:
    the music's drops in TRACK seconds (BeatInfo.drops); only those that play in the reel get an impact."""
    from editz.assetlib.plan import AssetUse
    from editz.edit import MAX_SFX, SfxCue
    if level not in AUTO_LEVELS:
        return []
    g = AUTO_LEVELS[level]
    out = []

    def add(ref, at, align, gain, params=None):
        out.append(SfxCue(sound=AssetUse(ref=ref, params=params or {}), at=at, align=align, gain_db=gain, auto=True))

    for i, clip in enumerate(plan.clips):
        tr = clip.transition
        flash = clip.effects is not None and clip.effects.flash
        if i and tr is not None and tr.type != "cut":
            whip = tr.type == "whip" or tr.base == "whip"
            # into a flash the whoosh ends on the cut and the impact takes over, rather than both at once
            add("whoosh-low@1" if whip else "whoosh-air@1", f"cut:{clip.id}", "end" if flash else "peak",
                g["whoosh"] + (3.0 if whip else 0.0))  # the low whoosh reads quieter at the same level
        if flash:
            add("impact-sub@1", f"cut:{clip.id}", "start", g["impact"])
        speeds = _speeds(clip)
        for n, (a, b) in enumerate(zip(speeds, speeds[1:]), 1):
            if a < 1.0 <= b or (a < 1.0 and b > a * 1.5):  # a slow-motion stretch speeding up: the ramp's end
                add("riser-soft@1", f"ramp:{clip.id}:{n}" if n > 1 else f"ramp:{clip.id}", "end", g["riser"])
    length = approx_seconds(plan)
    on_reel = [d for d in drops if d >= plan.music.start_s - 1e-6
               and (length is None or d - plan.music.start_s <= length + 0.5)]
    for k in range(1, min(g["drops"], len(on_reel)) + 1):
        add("impact-sub@1", f"drop:{k}", "start", g["impact"])
    return out[:max(0, MAX_SFX - len(plan.sfx))]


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
    kept: list[PlacedCue] = []
    for c in automatic:
        if c.cue.at in taken or any(abs(c.t - a.t) <= REPLACE_S for a in authored):
            continue
        if any(k.cue.sound.ref == c.cue.sound.ref and abs(c.t - k.t) <= REPLACE_S for k in kept):
            continue
        if any(k.cue.at != c.cue.at and abs(c.t - k.t) < AUTO_GAP_S for k in kept):
            continue
        kept.append(c)
    return sorted(authored + kept, key=lambda c: (c.t, c.index))
