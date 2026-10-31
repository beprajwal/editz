"""The reel's text: one ASS document for every hook / caption / CTA cue, placed and styled on real frames.

For each cue (in time order): the font from the plan's pair (fonts.json, Plan 2c), its size (style or Plan 2c's
default for the role, never below the spec's minimum), its position (the cue's, else --captions, else the
plan's, else [placement] mode), and, for `auto`, the spot editz.placement picks on frames sampled from the
textless graded video. A placement is written back into plan.json (`placed`, with a `basis` fingerprint of
what it saw), and reused while the basis matches, so a re-run is repeatable; `replace=True` (compose
--replace-text, the QA loop's re-placement) always places again. Then the text colour and style come from the
worst-case background behind the final box over the same frames (Plan 2c's contrast.pick), and the cue
becomes one ASS event with its entry animation. Rendering is compose's job (libass).

Output formats (Plan 5): compose builds the captions once per format, on that format's own textless video,
safe rect and subject boxes (the subjects projected through that format's lens and camera path), so nothing is
stretched from 9:16. A format's auto placement is kept in the cue's `placed` (the plan's own format) or
`placements[<format>]` (the others). Every size is derived from the format's OWN frame, never from another
format's: an explicit style size is px at a 1080 short side (the 1080x1920 reference frame) and, like the role
defaults and minimums, scales with the frame's short side (ass.reference_height; landscape frames take 0.6 of it). So resizing one format never
changes another's text, and a format's fingerprint (its frame size) covers everything its text depends on.
"""
import hashlib
import json
import math
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from editz import ass
from editz.aspects import DEFAULT_ASPECT
from editz.camera import path_for, poses_for
from editz.config import Config
from editz.contrast import pick
from editz.edit import CameraFile, CameraPath, Placed, Point, ReelPlan
from editz.fonts import FontError, find_family, font_path, load_catalog, pick_file
from editz.fsutil import read_json
from editz.heading import vehicle_mounted
from editz.placement import Box, Sample, Spot, choose, crop_region, overlap, score, spots, subject_boxes
from editz.platforms import SafeRect
from editz.project import Project
from editz.raster import BytesRunner, RasterError, ffmpeg_argv, rgb_of, run_ff, run_bytes
from editz.reel import ClipInput
from editz.reframe import frame_times
from editz.textpreview import MAX_SIZE_FRACTION, WEIGHTS
from editz.timeline import ClipTiming
from editz.track import SubjectTrack, TrackFile

Subjects = Callable[[float], tuple[Box, ...]]


class CaptionError(Exception):
    pass


@dataclass
class Captions:
    ass: str
    items: list[dict]  # per cue, in plan order: what was chosen and why (QA reads this)
    placed: dict[int, Placed]  # cue index -> new auto placement to write back into plan.json
    fonts: list[Path]  # font files the document uses


EGO_W_DEG = 70.0  # a track whose median box is at least this wide AND EGO_H_DEG tall is at the camera itself:
EGO_H_DEG = 55.0  # the rider or vehicle a 360 camera is mounted on (issue #58), a detection filling its 100-degree view
CLOSE_EGO_DEG = 60.0  # on a vehicle mount (editz.heading), a box this wide OR tall is the bike or rider itself (#65)


def is_ego(track: SubjectTrack, vehicle: bool = False) -> bool:
    """The camera's own rider/vehicle: projected through any lens it covers most of the frame, sky included, so as
    a caption obstacle it only produced false 'covers the subject' issues on the first real reel. On a vehicle
    mount the bike's own bars, tank or wheel show up as narrower 'motorcycle' boxes (86 x 51 degrees on the
    owner's ride): anything that big there is within a metre of the camera."""
    if not track.samples:
        return False
    w = float(np.median([s.w_deg for s in track.samples]))
    h = float(np.median([s.h_deg for s in track.samples]))
    if vehicle:
        return w >= CLOSE_EGO_DEG or h >= CLOSE_EGO_DEG
    return w >= EGO_W_DEG and h >= EGO_H_DEG


def load_tracks(project: Project, path: CameraPath) -> tuple[list[SubjectTrack], float]:
    """The subjects a clip's captions keep clear of (stitched-space tracks only, Plan 2b's contract): the path's
    `subjects` when it names them, else every track except the camera's own rider/vehicle (is_ego, #58)."""
    if path.track is None:
        return [], 1.0
    file = project.root / path.track
    try:
        tf = TrackFile.model_validate(read_json(file))
    except (OSError, ValueError) as e:
        raise CaptionError(f"cannot read track file {file}: {e}") from e
    if tf.space != "stitched":
        raise CaptionError(f"{file} is a proxy-space track (scouting hints only); track the stitched range with "
                           "`editz track --stitched <key>`")
    if tf.source != path.source:
        raise CaptionError(f"{file} tracks {tf.source}, the clip is {path.source}")
    if path.subjects is not None:
        return [t for t in tf.tracks if t.id in path.subjects], tf.fps
    vehicle = vehicle_mounted(project, path.source)
    return [t for t in tf.tracks if not is_ego(t, vehicle)], tf.fps


def subject_lookup(project: Project, camera: CameraFile, inputs: list[ClipInput], timings: list[ClipTiming],
                   frame: tuple[int, int], step: float = 0.01, aspect: str = DEFAULT_ASPECT) -> Subjects:
    """reel time -> subject boxes in one format's reframed frame (through the per-frame poses of the camera path
    that format follows)."""
    per_clip = []
    for inp, tm in zip(inputs, timings):
        path = camera.clips[inp.clip.id]
        tracks, fps = load_tracks(project, path)
        poses = poses_for(path_for(path, aspect), frame_times(inp), float(inp.rate), step) if tracks else []
        per_clip.append((tm, inp, tracks, fps, poses))

    def at(t: float) -> tuple[Box, ...]:
        for tm, inp, tracks, fps, poses in per_clip:
            if tm.start_s <= t < tm.end_s:
                if not tracks:
                    return ()
                src = tm.source_time(t)
                k = min(len(poses) - 1, max(0, math.floor(src * float(inp.rate) + 0.5) - inp.f0))
                return subject_boxes(tracks, src, poses[k], frame, fps)
        return ()

    return at


def grab(video: Path, t: float, width: int, height: int, run: BytesRunner = run_bytes) -> np.ndarray:
    """One frame of the video at t seconds, scaled to width x height, as RGB 0..1."""
    cmd = ffmpeg_argv("-ss", f"{t:.3f}", "-i", str(video), "-frames:v", "1",
                      "-vf", f"scale={width}:{height}:flags=area,format=rgb24", "-f", "rawvideo", "-pix_fmt", "rgb24",
                      "-")
    try:
        return rgb_of(run_ff(cmd, run), width, height)
    except RasterError as e:
        raise CaptionError(f"cannot sample {video} at {t:.2f}s: {e}") from e


def sample_times(start: float, end: float, cfg) -> list[float]:
    dur = end - start
    n = min(cfg.max_samples, max(cfg.min_samples, math.ceil(dur * cfg.samples_per_s)))
    return [round(start + (i + 0.5) * dur / n, 3) for i in range(n)]


def _basis(**parts) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:16]


def build_captions(plan: ReelPlan, cfg: Config, fonts_root: Path, video: Path, video_fingerprint: str,
                   duration_s: float, rect: SafeRect, frame: tuple[int, int], subjects: Subjects,
                   mode: str | Point | None = None, replace: bool = False, run: BytesRunner = run_bytes,
                   track_shas: dict | None = None, aspect: str | None = None,
                   beats: list[float] | None = None, text_styles: dict | None = None) -> Captions:
    aspect = aspect or plan.aspect
    if not plan.cues:
        return Captions(ass.document(frame, {}, []), [], {}, [])
    try:
        catalog = load_catalog(fonts_root)
        families = {"display": find_family(catalog, plan.fonts.display), "body": find_family(catalog, plan.fonts.body)}
    except FontError as e:
        raise CaptionError(str(e)) from e
    pc = cfg.placement
    w, h = frame
    aw = max(16, round(pc.analysis_width * w / min(w, h) / 2) * 2)  # analysis_width is for the short side
    ah = max(2, round(aw * h / w / 2) * 2)
    styles: dict[str, tuple[str, float, bool, ass.TextStyle]] = {}
    events: list[ass.Event] = []
    items: dict[int, dict] = {}
    placed: dict[int, Placed] = {}
    fonts: list[Path] = []
    previous: Spot | None = None
    earlier: list[tuple[float, float, Box]] = []  # (start, end, final box) of the cues placed so far
    for idx, cue in sorted(enumerate(plan.cues), key=lambda p: (p[1].start_s, p[0])):
        if cue.start_s >= duration_s:
            raise CaptionError(f"cue {cue.text!r} starts at {cue.start_s:g}s, after the reel ends ({duration_s:g}s)")
        end = min(cue.end_s, duration_s)
        st = plan.style_for(cue)
        family = families[st.font]
        file = pick_file(family, st.weight or WEIGHTS[cue.role])
        fpath = font_path(fonts_root, file.path)
        if not fpath.is_file():
            raise CaptionError(f"font file missing: {fpath} (run `editz fonts sync`)")
        metrics = ass.load_metrics(fpath)
        ref = ass.reference_height(frame)
        size = round(st.size * ref / ass.REFERENCE_HEIGHT) if st.size else ass.default_size(cue.role, ref)
        floor = ass.min_size(cue.role, ref)
        if size < floor:
            raise CaptionError(f"{cue.role} text must be at least {floor} px at this frame height (got {size})")
        cap = round(MAX_SIZE_FRACTION * h)
        if size > cap:
            raise CaptionError(f"{cue.role} size {size} px is more than {MAX_SIZE_FRACTION:.0%} of the frame height "
                               f"({cap} px)")
        align = cue.align or pc.align
        max_width = cue.max_width or pc.max_width
        position = cue.position or mode or plan.placement or pc.mode
        probe_preset = "box" if st.preset == "auto" else st.preset
        # Plan 2c's shrink-to-fit (down to the role's minimum), judged mid-frame: the size is then fixed for placement
        requested = size
        size, _, _ = ass.fit(metrics, cue.text, size, floor, lambda sz: ass.style_for(probe_preset, sz, "#FFFFFF",
                                                                                      "#000000"), rect, frame,
                             "middle", align)
        probe = ass.style_for(probe_preset, size, "#FFFFFF", "#000000")

        def lay(pos, al, _m=metrics, _t=cue.text, _s=size, _p=probe, _w=max_width):
            return ass.layout(_m, _t, _s, _p, rect, frame, pos, al, _w).box

        # a cue on screen at the same time is an obstacle, like a subject
        obstacles = tuple(b for s0, e0, b in earlier if s0 < end and cue.start_s < e0)
        times = sample_times(cue.start_s, end, pc)
        real = {t: subjects(t) for t in times}
        samples = [Sample(t, grab(video, t, aw, ah, run), real[t] + obstacles) for t in times]
        reused, scored = False, None
        if position == "auto":
            basis = _basis(text=cue.text, role=cue.role, style=st.model_dump(mode="json"), size=size, start=cue.start_s,
                           end=end, video=video_fingerprint, rect=[rect.x0, rect.y0, rect.x1, rect.y1], align=align,
                           max_width=max_width, file=file.sha256, tracks=track_shas or {}, placement=pc.model_dump(mode="json"),
                           obstacles=[[round(v, 1) for v in b] for b in obstacles],
                           previous=list(previous.key) if previous is not None and cue.role == "caption" else None)
            old = plan.placed_in(cue, aspect)
            if old is not None and old.basis == basis and not replace:
                spot = Spot(old.x, old.y, old.align, lay((old.x, old.y), old.align))
                scored, reused = score(spot, samples, frame, pc, cfg.text.min_contrast), True
            else:
                scored = choose(spots(lay, rect, frame, cue.role, pc.rows, align), samples, frame, pc, cue.role,
                                previous if cue.role == "caption" else None, cfg.text.min_contrast)
                placed[idx] = Placed(x=round(scored.spot.x, 4), y=round(scored.spot.y, 4), align=scored.spot.align,
                                     cost=round(scored.cost, 4), basis=basis)
            pos, al = (scored.spot.x, scored.spot.y), scored.spot.align
            if cue.role == "caption":
                previous = scored.spot
        elif isinstance(position, Point):
            pos, al = (position.x, position.y), align
        else:
            pos, al = position, align
        first = ass.layout(metrics, cue.text, size, probe, rect, frame, pos, al, max_width)
        scale = aw / w
        region = np.concatenate([crop_region(s.rgb, first.box, scale).reshape(-1, 3) for s in samples])
        choice = pick(region, cfg.text.min_contrast, box=None if st.preset == "auto" else st.preset == "box")
        preset = st.preset if st.preset != "auto" else ("box" if choice.box else "outline")
        heavy = cue.role == "hook" and st.preset == "auto"  # #55: the hook reads at a glance: outline + shadow
        tstyle = ass.style_for(preset, size, choice.text, choice.outline, heavy)
        laid = ass.layout(metrics, cue.text, size, tstyle, rect, frame, pos, al, max_width)
        name = f"{cue.role}{idx}"
        styles[name] = (file.ass_name, size, file.ass_bold, tstyle)
        program = (text_styles or {}).get(st.animation) if "@" in st.animation else None
        if "@" in st.animation and program is None:
            raise CaptionError(f"text style {st.animation} is not resolved (run `editz expand`)")
        events.append(ass.Event(name, laid, cue.start_s, end, "none" if program is not None else st.animation,
                                tuple(b for b in beats or () if cue.start_s < b < end) if st.animation == "words" else (),
                                program, min(frame) / 1080))
        fonts.append(fpath)
        earlier.append((cue.start_s, end, tuple(laid.box)))
        missing = metrics.missing(cue.text)
        inside = laid.inside
        if missing:  # a fallback font draws these: widths are estimates, so demand a 5% margin (as textpreview)
            tight = SafeRect(round(rect.x0 + 0.05 * rect.width), round(rect.y0 + 0.05 * rect.height),
                             round(rect.x1 - 0.05 * rect.width), round(rect.y1 - 0.05 * rect.height))
            inside = tight.contains(*laid.box)
        items[idx] = {
            "role": cue.role, "text": cue.text, "start_s": cue.start_s, "end_s": end,
            "mode": "auto" if position == "auto" else (position if isinstance(position, str) else "point"),
            "x": round(((laid.box[0] + laid.box[2]) / 2) / w, 4), "y": round(((laid.box[1] + laid.box[3]) / 2) / h, 4),
            "align": al, "reused": reused, "cost": scored.cost if scored else None,
            "parts": scored.parts if scored else None, "lines": laid.lines, "box": list(laid.box),
            "inside_safe_zone": inside, "overflow": laid.overflow,
            "subject_overlap": round(max(overlap(laid.box, real[s.t]) for s in samples), 4),
            "cue_overlap": round(max(overlap(laid.box, obstacles) for _ in samples), 4) if obstacles else 0.0,
            "family": family.family, "font_file": file.path, "size": size, "requested_size": requested,
            "min_size": floor, "style": preset + ("-heavy" if heavy and preset == "outline" else ""),
            "animation": st.animation, "contrast": choice.as_dict(),
            "contrast_ok": choice.contrast_ratio >= cfg.text.min_contrast,
            **({"missing_glyphs": missing} if missing else {}),
        }
    return Captions(ass.document(frame, styles, events), [items[i] for i in sorted(items)], placed,
                    list(dict.fromkeys(fonts)))
