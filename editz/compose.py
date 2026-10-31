"""editz compose: reframed clips -> speed ramps -> one graded video -> captions -> music -> draft.mp4, per format.

Pass A (plain ffmpeg) builds the textless video: every clip's speed pieces are trimmed by frame number,
retimed with setpts, converted to the reel's frame rate (`fps` = repeat/drop, `framerate` = blend neighbouring
frames, `minterpolate` = motion-compensated), then cut to exactly the clip's frame count, so cuts land on exact
frame boundaries; the clips are concatenated and graded with the plan's look (Plan 2c's lut3d + grain +
vignette, seeded per reel). Placement samples this video. The music bed is rendered at the target loudness
(editz.audio). Pass B burns the captions in with an ffmpeg that has libass (Plan 2c's libass_ffmpeg) and muxes
the bed: draft.mp4. Without cues (or with --no-text) pass B copies the video stream.

Before anything is rendered, every cut must sit within [compose] beat_tolerance_frames of the track's beat grid
(Plan 2b's beats, offset by the music start); --allow-off-beat downgrades that to a report.

Outputs are a generation per output format (Plan 5): reels/<n>/compose/ (9:16) or compose-<slug>/, each
current.json -> gen-<k>/{video.mp4, music.m4a, text.ass, draft.mp4, compose.json}. A format is composed from its
own reframed clips, safe zone (its platforms' zones at that format) and subject boxes; its fingerprint leaves out
the plan's other formats, so adding or changing one format reuses the others' drafts. For a format other than
the plan's own, compose.json `framing` lists subjects its camera path loses (editz.framing). A run whose inputs
are unchanged reuses the live generation.
"""
import hashlib
import json
import os
import shutil
import tempfile
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from editz import generations
from editz.audio import AudioError, loudness, render_bed, render_mix
from editz.beats import BeatsError, beats_for
from editz.blackcheck import BlackFrames, check_video, describe
from editz.aspects import DEFAULT_ASPECT, slug
from editz.camera import path_for
from editz.assetlib.textstyle import text_programs
from editz.captions import CaptionError, build_captions, load_tracks, subject_lookup
from editz import graphics as gfx
from editz.config import Config, fonts_root, graphics_root, luts_root, music_root
from editz.edit import EditError, Point, ReelPlan, load_plan, save_model
from editz.fonts import catalog_path
from editz.framing import lost_subjects
from editz.fsutil import read_json, write_json
from editz.grade import AppliedLook, look_filter
from editz.library import LibraryError, cube_path, load_entry
from editz.looks import look_seed
from editz.mediainfo import MediaError, count_frames
from editz.music import MusicError, cache_dir, resolve_plan_track
from editz.platforms import PlatformError, safe_rect, safe_zone_for, select_outputs
from editz.project import Project
from editz.rate import fps_json, fps_str
from editz.raster import BytesRunner, RasterError, chain, ffmpeg_argv, filter_path, render_to, run_bytes
from editz.reel import ReelError, load_reel, plan_path, reel_dir, resolve_reel
from editz import effects
from editz import transitions as trans
from editz.reframe import (ReframeError, aspect_flag, check_formats, clip_sweeps, frame_times, load_reframed, plan_aspect,
                           push_of)
from editz.reframe import fingerprint as reframe_fingerprint
from editz.textpreview import TextError, libass_ffmpeg
from editz.timeline import ClipTiming, check_beats, cut_times, reel_timeline

COMPOSE_VERSION = 2  # Plan 5: per-format generations
TIMEOUT = 6 * 3600
MIN_REEL_S = 0.4
LOUDNESS_TOLERANCE = 1.0  # LU, the draft against [compose] loudness_lufs


class ComposeError(Exception):
    pass


class PlanProblem(ComposeError):
    """The plan itself can't be composed (reel too short, cuts off the beat grid, music that can't be mixed to the
    target loudness, text that doesn't fit): the fix is a different plan, not a re-run."""


def _tier2_clips(project: Project, p, cfg: Config, clip_files: list[Path], work: Path, run) -> tuple[list, list]:
    """Pre-render the clips whose effect stacks hold Tier 2 entries (editz.tier2.reel); the others are untouched."""
    from editz.config import library_root
    from editz.fx.cost import coefficients_for
    from editz.tier2.reel import identity_timing, prerender_clip
    cli = _tier2_runtime(cfg)
    files, timings = list(clip_files), list(p.timings)
    coefficients = coefficients_for(library_root(cfg), project.root / "library")
    for i, job in sorted(p.tier2["clips"].items()):
        try:
            files[i] = prerender_clip(i, clip_files[i], p.timings[i], job["split"], p.assets, job["context"],
                                      work=work, cache_dir=project.root / "cache" / "tier2", fx_cfg=cfg.fx,
                                      cli=cli, start_s=job["start_s"], beats_reel=p.tier2["beats"],
                                      bpm=p.tier2["bpm"], salt=job["salt"], caps=cfg.library.cost,
                                      coefficients=coefficients, run=run)
        except (ValueError, OSError) as e:
            raise ComposeError(f"asset rendering: clip {p.plan.clips[i].id}: {e}") from e
        timings[i] = identity_timing(p.timings[i])
    return files, timings


def _tier2_runtime(cfg: Config) -> str:
    from editz.tier2 import sandbox
    status = sandbox.tier2_status(cfg.fx)
    if not status.available:
        raise ComposeError(f"asset rendering: {status.line()}")
    return status.cli


def _tier2_transitions(project: Project, p, cfg: Config, clip_files: list[Path], graph_timings, look: str,
                       work: Path, run) -> tuple[list, list]:
    """Render the Tier 2 transition spans (editz.tier2.reel.render_transitions) for the final pass."""
    from editz.tier2.reel import render_transitions
    cli = _tier2_runtime(cfg)
    try:
        return render_transitions(
            p.transitions, p.tier2["transitions"],
            lambda trs: video_graph(graph_timings, look, trs, p.size[0], p.effects, p.filters), clip_files,
            fps=Fraction(p.fps), width=p.size[0], height=p.size[1], assets=p.assets, work=work,
            cache_dir=project.root / "cache" / "tier2", fx_cfg=cfg.fx, cli=cli, beats_reel=p.tier2["beats"],
            starts=[t.start_frame for t in p.timings], run=run)
    except (ValueError, OSError) as e:
        raise ComposeError(f"asset rendering: Tier 2 transition: {e}") from e


def _tier2_filters(project: Project, p, cfg: Config, video: Path, work: Path, run) -> None:
    """Whole-reel filters from the first Tier 2 one on (editz.tier2.reel.post_filters), in place on video."""
    from editz.config import library_root
    from editz.fx.cost import coefficients_for
    from editz.tier2.reel import post_filters
    cli = _tier2_runtime(cfg)
    encode = ["-c:v", "libx264", "-preset", cfg.compose.preset, "-crf", str(cfg.compose.crf), "-pix_fmt", "yuv420p",
              "-color_range", "tv", "-f", "mp4"]
    try:
        post_filters(video, p.tier2["filters"], p.tier2["filter_context"], frames=p.frames, fps=Fraction(p.fps),
                     assets=p.assets, work=work, cache_dir=project.root / "cache" / "tier2", fx_cfg=cfg.fx, cli=cli,
                     beats_reel=p.tier2["beats"], encode=encode, caps=cfg.library.cost,
                     coefficients=coefficients_for(library_root(cfg), project.root / "library"), run=run)
    except (ValueError, OSError) as e:
        raise ComposeError(f"asset rendering: Tier 2 reel filter: {e}") from e


def reel_fps(plan: ReelPlan, inputs) -> Fraction:
    """The draft's frame rate: the plan's, else the footage's own, exactly (30000/1001 stays 30000/1001);
    every clip must share it."""
    if plan.fps != "source":
        return Fraction(plan.fps)
    rates = sorted({i.rate for i in inputs})
    if len(rates) > 1:
        raise ComposeError(f"the clips have different frame rates ({', '.join(f'{float(r):g}' for r in rates)}); "
                           "set the plan's fps (24, 25, 30, 50 or 60)")
    return rates[0]


def rate_filter(blend: str, fps: int | Fraction) -> str:
    fps = fps_str(fps)
    if blend == "blend":
        return f"framerate=fps={fps}"
    if blend == "mci":
        return f"minterpolate=fps={fps}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir"
    return f"fps={fps}"


def clip_graph(i: int, t: ClipTiming, fx: list[str] | None = None) -> str:
    """Filter graph for input i (a reframed clip) -> [c<i>]: exactly t.out_frames frames at t.out_fps (fx: #38's
    effect lines from [r<i>] to [c<i>])."""
    n, fps, lines = t.out_frames, fps_str(t.out_fps), []
    if len(t.pieces) == 1:
        srcs = [f"[{i}:v]"]
    else:
        srcs = [f"[p{i}_{j}]" for j in range(len(t.pieces))]
        lines.append(f"[{i}:v]split={len(t.pieces)}" + "".join(srcs))
    outs = []
    for j, (p, src) in enumerate(zip(t.pieces, srcs)):
        lines.append(f"{src}trim=start_frame={p.start - t.f0}:end_frame={p.end - t.f0},"
                     f"setpts=(PTS-STARTPTS)/{p.speed:g},{rate_filter(p.blend, fps)}[q{i}_{j}]")
        outs.append(f"[q{i}_{j}]")
    head = "".join(outs) + (f"concat=n={len(outs)}:v=1:a=0," if len(outs) > 1 else "")
    lines.append(f"{head}trim=end_frame={n},tpad=stop_mode=clone:stop={n},trim=end_frame={n},"
                 f"setpts=N/({fps}*TB)" + (f"[r{i}]" if fx else f"[c{i}]"))
    return ";".join(lines + (fx or []))


def video_graph(timings: list[ClipTiming], look: str, trs: list | None = None, width: int = 1080,
                fx: list[list[str]] | None = None, filters: list[str] | None = None) -> str:
    """All clips (with #38's effects), joined (cuts, or #37's transitions), graded: -> [v]."""
    clips = [clip_graph(i, t, fx[i] if fx else None) for i, t in enumerate(timings)]
    if trs:
        total = sum(t.out_frames for t in timings)
        graph = ";".join(clips + [trans.join_graph(
            len(timings), [t.start_frame for t in timings], fps_str(timings[0].out_fps), trs, total, look, width)])
    else:
        cat = "".join(f"[c{i}]" for i in range(len(timings)))
        head = cat + (f"concat=n={len(timings)}:v=1:a=0," if len(timings) > 1 else "")
        graph = ";".join(clips + [f"{head}{chain(look, 'format=yuv420p')}[v]"])
    return graph[:-3] + "[af0];" + ";".join(filters) if filters else graph


def video_cmd(clips: list[Path], graph: str, out: Path, fps: Fraction, cfg: Config) -> list[str]:
    inputs = [a for c in clips for a in ("-i", str(c))]
    return ffmpeg_argv(*inputs, "-filter_complex", graph, "-map", "[v]", "-an", "-r", fps_str(fps), "-c:v", "libx264",
                       "-preset", cfg.compose.preset, "-crf", str(cfg.compose.crf), "-pix_fmt", "yuv420p",
                       "-color_range", "tv", "-f", "mp4", str(out))


def draft_cmd(binary: str, video: Path, bed: Path, out: Path, ass_file: Path | None, fonts_dir: Path | None,
              cfg: Config, overlays: list | None = None) -> list[str]:
    """Pass B: graphics (#36) under the captions, then the captions (libass), plus the music bed."""
    encode = ["-c:v", "libx264", "-preset", cfg.compose.preset, "-crf", str(cfg.compose.draft_crf),
              "-pix_fmt", "yuv420p", "-color_range", "tv"]
    text = (f"ass=filename={filter_path(ass_file)}:fontsdir={filter_path(fonts_dir)},format=yuv420p"
            if ass_file is not None else "format=yuv420p")
    extra: list[str] = []
    if overlays:
        for ov in overlays:
            extra += gfx.overlay_inputs(ov)
        graph = gfx.overlay_graph("[0:v]", overlays, 2, "[vg]") + f";[vg]{text}[vout]"
        vmap, vcodec = ["-map", "[vout]"], ["-filter_complex", graph, *encode]
    elif ass_file is None:
        vmap, vcodec = ["-map", "0:v:0"], ["-c:v", "copy"]
    else:
        vmap, vcodec = ["-map", "0:v:0"], ["-vf", text, *encode]
    return ffmpeg_argv("-i", str(video), "-i", str(bed), *extra, *vmap, "-map", "1:a:0", *vcodec, "-c:a", "copy",
                       "-movflags", "+faststart", "-f", "mp4", str(out), binary=binary)


def compose_base(project: Project, reel: int, aspect: str = DEFAULT_ASPECT) -> Path:
    """reels/<n>/compose (9:16, as before Plan 5) or reels/<n>/compose-<slug>."""
    return reel_dir(project, reel) / ("compose" if aspect == DEFAULT_ASPECT else f"compose-{slug(aspect)}")


def load_draft(project: Project, reel: int, aspect: str | None = None) -> tuple[Path, dict]:
    """(live compose generation, its compose.json) of one format (default: the plan's own)."""
    aspect = aspect or plan_aspect(project, reel)
    gen = generations.current(compose_base(project, reel, aspect))
    if gen is None or not (gen / "compose.json").is_file() or not (gen / "draft.mp4").is_file():
        what = "draft" if aspect == DEFAULT_ASPECT else f"{aspect} draft"
        raise ComposeError(f"reel {reel} has no {what}; run `editz compose {project.name} --reel {reel}"
                           f"{aspect_flag(aspect)}`")
    return gen, read_json(gen / "compose.json")


def _sha(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()[:16]


def plan_digest(plan: ReelPlan) -> str:
    """What the draft's video and audio were cut from (not the text or the look): export refuses a draft whose
    clips, music or sound effects no longer match plan.json."""
    from editz.assetlib.plan import render_plan_data
    return _sha({"clips": render_plan_data(plan)["clips"], "music": plan.music.model_dump(mode="json"),
                 **({"filters": [f.model_dump(mode="json") for f in plan.filters]} if plan.filters else {}),
                 **({"sfx": [c.model_dump(mode="json") for c in plan.sfx]} if plan.sfx else {})})


def _file_sha(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16] if path.is_file() else None


def _look(project: Project, plan: ReelPlan, cfg: Config, assets=None) -> tuple[AppliedLook | None, str | None]:
    if plan.look is None:
        return None, None
    if assets and plan.look in assets:
        from editz.assetlib.migrate import resolved_look

        resolved = resolved_look(assets[plan.look])
        seed = look_seed(resolved.seed_name, salt=f"{project.name}/reel-{plan.reel}")
        return AppliedLook(plan.look, resolved.cube, resolved.entry.look.finish, seed), resolved.entry.cube_sha256
    try:
        entry = load_entry(luts_root(cfg), plan.look)
        cube = cube_path(luts_root(cfg), plan.look)
    except LibraryError as e:
        raise ComposeError(str(e)) from e
    seed = look_seed(plan.look, salt=f"{project.name}/reel-{plan.reel}")
    return AppliedLook(plan.look, cube, entry.look.finish, seed), entry.cube_sha256


def _write_back(project: Project, reel: int, composed: ReelPlan, placed: dict, aspect: str) -> None:
    """Record one format's auto placements in plan.json (`placed` for the plan's own format, `placements` for
    the others). The file is read again first, so an edit made while compose ran survives: only the placements
    of cues that are still the same cue (role, text, times) are merged in."""
    try:
        fresh = load_plan(plan_path(project, reel))
    except EditError:
        return  # plan.json is gone or broken now; the next compose places again
    for idx, spot in placed.items():
        old, new = composed.cues[idx], fresh.cues[idx] if idx < len(fresh.cues) else None
        if new is not None and (new.role, new.text, new.start_s, new.end_s) == (old.role, old.text, old.start_s,
                                                                                 old.end_s):
            if aspect == fresh.aspect:
                new.placed = spot
            else:
                new.placements = {**new.placements, aspect: spot}
    save_model(plan_path(project, reel), fresh)


def run_compose_all(project: Project, reel: int, cfg: Config, aspects: list[str] | None = None,
                    mode: str | Point | None = None, replace_text: bool = False, no_text: bool = False,
                    allow_off_beat: bool = False, force: bool = False, run: BytesRunner = run_bytes) -> dict[str, dict]:
    """Every format of the plan (or just `aspects`): {format: compose report}."""
    plan, _ = load_reel(project, reel)
    aspects = aspects or plan.outputs()
    try:
        check_formats(plan, reel, aspects)
    except ReframeError as e:
        raise ComposeError(str(e)) from e
    return {a: run_compose(project, reel, cfg, mode, replace_text, no_text, allow_off_beat, force, run, aspect=a)
            for a in aspects}


def framing_report(project: Project, camera, inputs, plan: ReelPlan, cfg: Config, aspect: str,
                   size: tuple[int, int]) -> list[dict]:
    """Subjects the shared camera path keeps in the plan's own format but loses in this one (editz.framing)."""
    if aspect == plan.aspect:
        return []
    out = []
    for inp in inputs:
        path = camera.clips[inp.clip.id]
        tracks, track_fps = load_tracks(project, path)
        if tracks:
            out += [lost.as_dict() for lost in lost_subjects(
                inp.clip.id, path, tracks, track_fps, frame_times(inp), float(inp.rate), plan.aspect,
                cfg.output.size(plan.aspect), aspect, size, cfg.reframe.angle_step)]
    return out


def graphics_library(cfg, assets=None):
    lib = gfx.load_library(graphics_root(cfg))
    if assets:
        from editz.assetlib.migrate import augment_graphics
        lib = augment_graphics(lib, {ref: asset for ref, asset in assets.items() if asset.manifest.kind == "graphic"})
    return lib


def build_overlays(project: Project, plan: ReelPlan, cfg: Config, out_dir: Path, size: tuple[int, int], rect,
                   fps: Fraction, timings: list[ClipTiming], inputs, video: Path, text_boxes: list, subjects,
                   run: BytesRunner = run_bytes, assets=None) -> list:
    """Render the plan's graphics for one format (editz.graphics): telemetry from the clip on screen at each
    graphic's start; `auto` placement picks the anchor whose box is least busy, clear of subjects and text."""
    from editz.captions import grab, sample_times
    from editz.placement import Sample, Spot, score

    lib = graphics_library(cfg, assets)
    fonts = gfx.reel_fonts(fonts_root(cfg), plan.fonts.display if plan.fonts else None,
                           plan.fonts.body if plan.fonts else None)
    gfx.clear_dir(out_dir)
    pc, (w, h) = cfg.placement, size
    aw = max(16, round(pc.analysis_width * w / min(w, h) / 2) * 2)
    ah = max(2, round(aw * h / w / 2) * 2)
    out = []
    for i, g in enumerate(plan.graphics):
        tel = None
        if gfx.uses_telemetry(g):
            tm = next((t for t in timings if t.start_s <= g.start_s < t.end_s), timings[-1])
            sid = next(inp.clip.source for inp in inputs if inp.clip.id == tm.clip_id)
            tel = gfx.telemetry_for(project.root, sid, tm.source_time(g.start_s),
                                    tm.source_time(min(g.end_s, tm.end_s)))

        def choose(px, g=g):
            obstacles = tuple(b for s0, e0, b in text_boxes if s0 < g.end_s and g.start_s < e0)
            times = sample_times(g.start_s, g.end_s, pc)
            samples = [Sample(t, grab(video, t, aw, ah, run), tuple(subjects(t)) + obstacles) for t in times]
            best = None
            for anchor in gfx.ANCHORS:
                x, y = gfx.anchor_box(anchor, px, rect, size)
                box = (x, y, x + px[0], y + px[1])
                cost = score(Spot((x + px[0] / 2) / w, (y + px[1] / 2) / h, "center", box), samples, size, pc).cost
                if best is None or cost < best[0] - 1e-9:
                    best = (cost, anchor)
            return best[1]

        out.append(gfx.render_graphic(i, g, lib, fonts, size, rect, float(fps), out_dir, tel, choose))
    return out


@dataclass
class Prepared:
    """Everything a format's draft is made from, and its fingerprint: compose's cache key, and what a resumed
    `editz run` compares (compose_current), so both use one definition."""

    plan: ReelPlan
    camera: object
    aspect: str
    inputs: list
    rgen: Path
    rmeta: dict
    size: tuple[int, int]
    fps: Fraction
    timings: list[ClipTiming]
    frames: int
    duration: float
    track: Path
    info: object
    names: list[str]
    beats_ok: bool
    cuts: list
    rect: object
    applied: AppliedLook | None
    look: str
    text: str
    video_fp: str
    track_shas: dict
    fp: str
    transitions: list = None
    effects: list = None
    filters: list = None
    assets: dict = None
    asset_cost: dict = None
    tier2: dict = None  # clip index -> what to pre-render in the sandbox (editz.tier2.reel), plus the beat grid
    sfx: list = None  # editz.sfxcue.PlacedCue, in time order (empty: the music bed alone, as before v0.9)


def prepare(project: Project, reel: int, cfg: Config, mode: str | Point | None = None, no_text: bool = False,
            allow_off_beat: bool = False, aspect: str | None = None) -> Prepared:
    plan, camera = load_reel(project, reel)
    from editz.assetlib.expand import expand_project
    from editz.assetlib.rendering import assets_by_ref
    try:
        expansion = expand_project(project, reel, cfg, plan=plan)
        plan, assets = expansion.plan, assets_by_ref(expansion)
    except (ValueError, OSError) as e:
        raise ComposeError(f"asset expansion: {e}") from e
    aspect = aspect or plan.aspect
    try:
        check_formats(plan, reel, [aspect])
    except ReframeError as e:
        raise ComposeError(str(e)) from e
    inputs = resolve_reel(project, plan, camera)
    try:
        rgen, rmeta = load_reframed(project, reel, aspect)
    except ReframeError as e:
        raise ComposeError(str(e)) from e
    swept = clip_sweeps(project, plan, camera, inputs, aspect, cfg)
    for inp in inputs:
        cid = inp.clip.id
        meta = rmeta["clips"].get(cid)
        if meta is None or meta["fingerprint"] != reframe_fingerprint(inp, path_for(camera.clips[cid], aspect),
                                                                  cfg.reframe, cfg.output.size(aspect), swept.get(cid),
                                                                  push_of(inp.clip)):
            raise ComposeError(f"clip {cid} changed since it was reframed; run `editz reframe {project.name} "
                               f"--reel {reel}{aspect_flag(aspect)}`")
    size = (rmeta["width"], rmeta["height"])
    fps = reel_fps(plan, inputs)
    timings = reel_timeline([(i.clip, i.rate, i.f0, i.f1) for i in inputs], fps, cfg.compose.base_blend,
                            cfg.compose.slow_blend)
    frames = sum(t.out_frames for t in timings)
    duration = float(Fraction(frames) / fps)
    if duration < MIN_REEL_S:
        raise PlanProblem(f"reel too short: {duration:.2f} s ({frames} frames); the minimum is {MIN_REEL_S:g} s")
    try:
        track = resolve_plan_track(music_root(cfg), plan.music.track)
        info = beats_for(track, cache_dir(music_root(cfg)),
                         backend=cfg.music.beat_backend)
        names = select_outputs(cfg, plan.outputs(), platforms=",".join(plan.platforms) or None,
                               platform=plan.platform)[aspect]
    except (MusicError, BeatsError, PlatformError) as e:
        raise ComposeError(str(e)) from e
    trs = trans.resolve(plan, [t.out_frames for t in timings], info.bpm, fps)
    beats_reel = [b - plan.music.start_s for b in info.beats]
    fx = [effects.chain(c.effects, i, t.start_s, beats_reel, info.bpm, size[0], f"{project.name}/reel-{reel}/{c.id}")
          for i, (c, t) in enumerate(zip(plan.clips, timings))]
    filters = []
    asset_cost = None
    tier2 = None
    if assets:
        from editz.assetlib.rendering import check_plan_cost, compile_program, effect_stack, transition_program
        from editz.fx.cost import coefficients_for
        from editz.config import library_root
        from editz.fx.graph import RenderContext

        period = 60. / info.bpm if info.bpm else .5
        contexts = [RenderContext(width=size[0], height=size[1], fps=float(fps), frames=t.out_frames,
                                  seed=effects.seed_for(f"{project.name}/reel-{reel}/{c.id}"),
                                  beat_phase=effects.beat_phase(t.start_s, beats_reel, period),
                                  beat_period=period, pixel_format="yuv420p")
                    for c, t in zip(plan.clips, timings)]
        try:
            coefficients = coefficients_for(library_root(cfg), project.root / "library")
            from dataclasses import replace as _replace
            from editz.tier2.reel import is_tier2, pending_transition, split_filters, split_stack
            for asset in assets.values():
                if asset.manifest.constraints.needs_beats and not info.beats:
                    raise ValueError(f"{asset.ref} requires a beat grid")
            for r in trs:
                tr = plan.clips[r.clip].transition
                if tr.asset and assets[tr.asset.ref].manifest.constraints.same_source:
                    if plan.clips[r.clip - 1].source != plan.clips[r.clip].source:
                        raise ValueError(f"{tr.asset.ref} requires clips from the same source")
            tier2_trs, compiled = {}, []
            for r in trs:
                use = plan.clips[r.clip].transition.asset if r.type == "asset" else None
                if use is not None and is_tier2(assets[use.ref]):
                    if use.keyframes:
                        raise ValueError(f"{use.ref}: Tier 2 parameters cannot be keyframed")
                    tier2_trs[r.clip] = {"use": use, "context": contexts[r.clip].model_copy(update={"kind": "transition"})}
                    compiled.append(_replace(r, asset=use.ref, graph=pending_transition(r.clip)))
                elif use is not None:
                    compiled.append(transition_program(r, assets[use.ref], use,
                                                       contexts[r.clip].model_copy(update={"kind": "transition"}),
                                                       caps=cfg.library.cost, coefficients=coefficients))
                else:
                    compiled.append(r)
            trs = compiled
            splits = {i: split for i, c in enumerate(plan.clips) if (split := split_stack(c.effects, assets))}
            graph_filters, filter_steps = split_filters(plan.filters, assets)
            if splits or tier2_trs or filter_steps:
                tier2 = {"clips": {i: {"split": split, "context": contexts[i], "start_s": timings[i].start_s,
                                       "salt": f"{project.name}/reel-{reel}/{plan.clips[i].id}"}
                                   for i, split in splits.items()},
                         "transitions": tier2_trs, "filters": filter_steps,
                         "filter_context": contexts[0].model_copy(update={
                             "kind": "filter", "frames": frames, "duration": duration,
                             "beat_phase": effects.beat_phase(0., beats_reel, period)}),
                         "beats": beats_reel, "bpm": info.bpm}
            fx = [effect_stack(splits[i].suffix if i in splits else c.effects, assets, i, context, t.start_s,
                               beats_reel, info.bpm, f"{project.name}/reel-{reel}/{c.id}", caps=cfg.library.cost,
                               coefficients=coefficients)
                  for i, (c, t, context) in enumerate(zip(plan.clips, timings, contexts))]
            for i, use in enumerate(graph_filters):
                context = contexts[0].model_copy(update={"kind": "filter", "frames": frames, "duration": duration,
                                                         "beat_phase": effects.beat_phase(0., beats_reel, period)})
                filters += compile_program(assets[use.ref], use, context, [f"af{i}"],
                                           f"af{i + 1}" if i + 1 < len(graph_filters) else "v", f"arf{i}",
                                           caps=cfg.library.cost, whole_reel=True, coefficients=coefficients)
            asset_cost = check_plan_cost(expansion, timings, trs, contexts, cfg.library.cost, coefficients=coefficients)
        except (ValueError, KeyError) as e:
            raise ComposeError(f"asset rendering: {e}") from e
    placed_sfx = []
    if plan.sfx:
        from editz.sfxcue import SfxCueError, anchors_for, resolve_cues
        try:
            placed_sfx = resolve_cues(plan.sfx, anchors_for(plan, timings, info.beats, info.downbeats, info.drops,
                                                            duration))
        except SfxCueError as e:
            raise PlanProblem(str(e)) from e
    beats_ok, cuts = check_beats(cut_times(timings), info.beats, plan.music.start_s, fps,
                                 cfg.compose.beat_tolerance_frames)
    if not beats_ok and not allow_off_beat:
        off = ", ".join(f"{c.t:g}s ({'no beats' if c.off_frames is None else f'{c.off_frames:+g} frames'})"
                        for c in cuts if c.off_frames is None or abs(c.off_frames) > cfg.compose.beat_tolerance_frames)
        raise PlanProblem(f"cuts off the beat grid of {track.name} (start {plan.music.start_s:g}s, "
                           f"{info.bpm:g} BPM): {off}; fix the clip in/out points or pass --allow-off-beat")
    rect = safe_rect(safe_zone_for(cfg, names, aspect), *size)
    applied, cube_sha = _look(project, plan, cfg, assets)
    look = look_filter(applied)
    text = "none" if not plan.cues else ("skipped" if no_text else "rendered")  # graphics are drawn either way
    video_fp = _sha({"v": COMPOSE_VERSION, "clips": {c: m["fingerprint"] for c, m in rmeta["clips"].items()},
                     "timings": [[t.clip_id, t.out_frames, [vars(p) for p in t.pieces]] for t in timings],
                     "look": [plan.look, cube_sha, applied.seed if applied else None], "fps": fps_str(fps),
                     **({"transitions": [{**r.as_dict(), **({"graph": list(r.graph)} if r.graph else {})}
                                         for r in trs]} if trs else {}),
                     **({"effects": fx} if any(fx) else {}),
                     **({"filters": filters} if filters else {}),
                     "compose": cfg.compose.model_dump(mode="json")})
    # subject track files steer caption placement: their content (not just their path) is part of the draft's identity
    track_shas = {cid: _file_sha(project.root / p.track) for cid, p in camera.clips.items() if p.track}
    # this format's view of the plan: not its other formats, nor any placement (those are what compose decides)
    unplaced = plan.model_copy(update={"cues": [c.model_copy(update={"placed": None, "placements": {}})
                                                for c in plan.cues], "formats": [], "aspect": aspect})
    graphics_fp = None
    if plan.graphics:
        lib = graphics_library(cfg, assets)
        graphics_fp = [lib.digest(g.template for g in plan.graphics), gfx.telemetry_stamp(
            project.root, [i.clip.source for i in inputs]) if any(gfx.uses_telemetry(g) for g in plan.graphics) else None]
    from editz.assetlib.plan import render_plan_data
    fp = _sha({"video": video_fp, "plan": render_plan_data(unplaced), "music": info.sha256, "graphics": graphics_fp,
               "fonts": _file_sha(catalog_path(fonts_root(cfg))), "mode": mode.model_dump() if isinstance(mode, Point)
               else mode, "text": text, "platforms": names, "rect": [rect.x0, rect.y0, rect.x1, rect.y1],
               "placement": cfg.placement.model_dump(mode="json"), "tracks": track_shas, "min_contrast": cfg.text.min_contrast,
               **({"sfx": [cfg.sfx.model_dump(mode="json"), sfx_version()]} if plan.sfx else {})})
    return Prepared(plan, camera, aspect, inputs, rgen, rmeta, size, fps, timings, frames, duration, track, info, names, beats_ok, cuts, rect, applied, look, text, video_fp, track_shas, fp, trs, fx, filters, assets, asset_cost, tier2, placed_sfx)


def sfx_version() -> int:
    from editz.sfx import SYNTH_VERSION
    return SYNTH_VERSION


def compose_current(project: Project, reel: int, cfg: Config, aspect: str, mode: str | Point | None = None) -> bool:
    """The live draft of this format is the one compose would make now (same fingerprint, files there): a resumed
    `editz run` skips compose only then. Any change that compose would notice (a safe zone, the font catalog,
    [placement], the look, a resized format, ...) makes it run again."""
    try:
        fp = prepare(project, reel, cfg, mode, allow_off_beat=True, aspect=aspect).fp
    except (ComposeError, EditError, ReelError, ReframeError, OSError, ValueError, KeyError):
        return False
    live = generations.current(compose_base(project, reel, aspect))
    if live is None or not (live / "draft.mp4").is_file() or not (live / "compose.json").is_file():
        return False
    return read_json(live / "compose.json").get("fingerprint") == fp


def run_compose(project: Project, reel: int, cfg: Config, mode: str | Point | None = None, replace_text: bool = False,
                no_text: bool = False, allow_off_beat: bool = False, force: bool = False,
                run: BytesRunner = run_bytes, aspect: str | None = None) -> dict:
    """One format (default: the plan's own)."""
    p = prepare(project, reel, cfg, mode, no_text, allow_off_beat, aspect)
    plan, camera, aspect, inputs, rgen, rmeta = p.plan, p.camera, p.aspect, p.inputs, p.rgen, p.rmeta
    size, fps, timings, frames, duration = p.size, p.fps, p.timings, p.frames, p.duration
    track, info, names, beats_ok, cuts, rect = p.track, p.info, p.names, p.beats_ok, p.cuts, p.rect
    look, text, video_fp, track_shas, fp = p.look, p.text, p.video_fp, p.track_shas, p.fp
    base = compose_base(project, reel, aspect)
    live = generations.current(base)
    if live and not force and not replace_text and (live / "draft.mp4").is_file() and (live / "compose.json").is_file():
        old = read_json(live / "compose.json")
        if old.get("fingerprint") == fp:
            return {**old, "cached": True}
    binary = "ffmpeg"
    if text == "rendered":
        try:
            binary = libass_ffmpeg(cfg.text.ffmpeg, run)
        except TextError as e:
            raise ComposeError(f"{e}; or pass --no-text for a draft without text") from e
    gen = generations.new(base)
    try:
        video = gen / "video.mp4"
        clip_files = [rgen / rmeta["clips"][i.clip.id]["file"] for i in inputs]
        graph_timings, transitions = timings, p.transitions
        try:  # Tier 2 intermediates are lossless and large: gone once video.mp4 exists, or on any failure
            if p.tier2:
                clip_files, graph_timings = _tier2_clips(project, p, cfg, clip_files, gen / "tier2", run)
                if p.tier2["transitions"]:
                    clip_files, transitions = _tier2_transitions(project, p, cfg, clip_files, graph_timings, look,
                                                                 gen / "tier2", run)
            graph = video_graph(graph_timings, look, transitions, size[0], p.effects, p.filters)
            render_to(video, lambda t: video_cmd(clip_files, graph, t, fps, cfg), run, timeout=TIMEOUT)
            if p.tier2 and p.tier2["filters"]:
                _tier2_filters(project, p, cfg, video, gen / "tier2", run)
            got = count_frames(video, run)
        except (RasterError, MediaError) as e:
            raise ComposeError(f"compose video failed: {e}") from e
        finally:
            shutil.rmtree(gen / "tier2", ignore_errors=True)
        if got != frames:
            raise ComposeError(f"compose video has {got} frames, the timeline {frames}")
        bed = gen / "music.m4a"
        bus_cues, sfx_qa = [], None
        try:
            if p.sfx:  # v0.9: the sfx bus, mixed with the ducked bed through the same master
                from editz import sfxbus
                bus_cues = sfxbus.render_cues(p.sfx, p.assets, project.root / "cache" / "sfx", info.bpm)
                lift = sfxbus.write_bus(sfxbus.mix_bus(bus_cues, duration), gen / "sfx.wav")
                audio = render_mix(track, plan.music, duration, gen / "sfx.wav", bed, cfg.compose.loudness_lufs,
                                   cfg.compose.true_peak_db, cfg.compose.audio_kbps, cfg.sfx, lift, run)
                audio["sfx_lift_db"] = lift
                from editz import sfxqa
                from editz.audio import decode_bed
                bus_np = sfxbus.mix_bus(bus_cues, duration) * 10 ** (cfg.sfx.level_db / 20)
                sfx_qa = sfxqa.check(bus_cues, bus_np, decode_bed(track, plan.music, duration, audio["bed_gain_db"],
                                                                  run), duration)
            else:
                audio = render_bed(track, plan.music, duration, bed, cfg.compose.loudness_lufs,
                                   cfg.compose.true_peak_db, cfg.compose.audio_kbps, run)
        except AudioError as e:
            if "is silent" in str(e):  # the passage (past the track's end, or a gap) has no sound: another plan
                raise PlanProblem(str(e)) from e
            raise ComposeError(str(e)) from e
        captions = None
        if text == "rendered":
            subjects = subject_lookup(project, camera, inputs, timings, size, cfg.reframe.angle_step, aspect)
            try:
                captions = build_captions(plan, cfg, fonts_root(cfg), video, video_fp, duration, rect, size,
                                          subjects, mode, replace_text, run, track_shas=track_shas, aspect=aspect,
                                          beats=[b - plan.music.start_s for b in info.beats],
                                          text_styles=text_programs(p.assets))
            except CaptionError as e:
                raise PlanProblem(str(e)) from e
            (gen / "text.ass").write_text(captions.ass)
        overlays, graphic_items = [], []
        if plan.graphics:
            text_boxes = [(c["start_s"], c["end_s"], tuple(c["box"])) for c in (captions.items if captions else [])]
            subjects = subjects if text == "rendered" else subject_lookup(project, camera, inputs, timings, size,
                                                                          cfg.reframe.angle_step, aspect)
            try:
                overlays = build_overlays(project, plan, cfg, gen / "graphics", size, rect, fps, timings, inputs,
                                          video, text_boxes, subjects, run, p.assets)
            except gfx.GraphicsError as e:
                raise PlanProblem(f"graphics: {e}") from e
            graphic_items = [gfx.report_item(ov, rect, text_boxes) for ov in overlays]
        draft = gen / "draft.mp4"
        with tempfile.TemporaryDirectory(prefix="editz-compose-") as tmp:
            ass_file = fonts_dir = None
            if captions is not None:
                ass_file = Path(tmp) / "text.ass"
                ass_file.write_text(captions.ass)
                fonts_dir = Path(tmp) / "fonts"
                fonts_dir.mkdir()
                for k, f in enumerate(captions.fonts):  # only the fonts this reel uses (Plan 2c's rule)
                    os.symlink(f, fonts_dir / f"f{k}{f.suffix.lower()}")
            try:
                render_to(draft, lambda t: draft_cmd(binary, video, bed, t, ass_file, fonts_dir, cfg, overlays),
                          run, timeout=TIMEOUT)
                got = count_frames(draft, run)
                measured = loudness(draft, run)
            except (RasterError, MediaError, AudioError) as e:
                raise ComposeError(f"draft failed: {e}") from e
        if got != frames:
            raise ComposeError(f"draft has {got} frames, the timeline {frames}")
        if abs(measured["lufs"] - cfg.compose.loudness_lufs) > LOUDNESS_TOLERANCE:
            raise PlanProblem(f"the draft's music measures {measured['lufs']:g} LUFS, more than {LOUDNESS_TOLERANCE:g} LU "
                               f"from the target {cfg.compose.loudness_lufs:g}; the track is too peaky or too short "
                               "for that loudness here (pick another passage or track)")
        try:  # no black frames or edges (the export refuses them; QA sees them here first)
            black = check_video(draft, float(fps), size, run)
        except BlackFrames as e:
            raise ComposeError(str(e)) from e
        try:
            framing = framing_report(project, camera, inputs, plan, cfg, aspect, size)
        except CaptionError as e:
            raise ComposeError(str(e)) from e
        report = {
            "version": COMPOSE_VERSION, "reel": reel, "aspect": aspect, "fingerprint": fp, "video_fingerprint": video_fp,
            "draft": str(draft), "fps": fps_json(fps), "fps_exact": fps_str(fps), "frames": frames, "duration_s": round(duration, 4),
            "size": list(size), "look": plan.look, "text": text, "renderer": binary,
            "clips": [{"id": t.clip_id, "start_s": round(t.start_s, 4), "end_s": round(t.end_s, 4),
                       "frames": t.out_frames, "pieces": [vars(p) for p in t.pieces]} for t in timings],
            "transitions": [r.as_dict() for r in p.transitions or []],
            **({"asset_cost": p.asset_cost} if p.asset_cost else {}),
            "beats": {"ok": beats_ok, "track": track.name, "bpm": info.bpm, "start_s": plan.music.start_s,
                      "cuts": [vars(c) for c in cuts]},
            "plan_digest": plan_digest(plan),
            "music": {**audio, "track": str(track), "track_id": plan.music.track, "start_s": plan.music.start_s, "track_sha256": info.sha256, "draft_lufs": measured["lufs"],
                      "draft_true_peak": measured["true_peak"],
                      "short_by_s": round(max(0.0, plan.music.start_s + duration - info.duration_s), 3)},
            **({"sfx": {"bus": "sfx.wav", "config": cfg.sfx.model_dump(mode="json"),
                        "cues": [c.report() for c in bus_cues], "qa": sfx_qa}} if bus_cues else {}),
            "platforms": names, "safe_rect": [rect.x0, rect.y0, rect.x1, rect.y1],
            "fits": {n: duration <= cfg.platforms[n].max_duration_s for n in names},
            "captions": captions.items if captions else [],
            "graphics": graphic_items,
            "framing": framing,
            "black": {**black, "summary": describe(black)},
            "capped_frames": sum(m.get("capped_frames", 0) for m in rmeta["clips"].values()),
        }
        write_json(gen / "compose.json", report)
        generations.commit(base, gen)
    except BaseException:
        generations.discard(gen)
        raise
    if captions is not None and captions.placed:
        _write_back(project, reel, plan, captions.placed, aspect)
    return report
