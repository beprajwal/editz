"""editz export: the draft -> one upload-ready MP4 per platform, a silent twin of each, and the audio cue.

Each platform's [platforms.<name>] preset (Plan 2c's table, extended here) sets the size, frame rate, H.264
High level and bitrate, closed GOP, AAC bitrate, loudness target and file name. Video is re-encoded once per
platform (scaled / re-timed only if the preset differs from the draft); the audio is never transcoded twice: the
draft's AAC is copied when it meets the preset's loudness target and true-peak ceiling, and otherwise re-mastered
once for the preset (gain to its target, 4x-oversampled true-peak limiter, AAC at its bitrate, measured after the
encode and redone with more headroom while it overshoots: editz.audio, issue #53). `<name>_silent.mp4` is the same video stream with no audio, for attaching the
track inside the app; `audio_cue.txt` says which track and from where.

Every file is checked with ffprobe before the generation is published: H.264 High at the preset's level,
yuv420p, size, constant frame rate, duration within one frame of the draft and under the platform's cap,
`moov` before `mdat` (+faststart), AAC-LC 48 kHz stereo at the target loudness +-1 LU with the true peak at or under the ceiling, or no audio
at all; and the file has no black frames or black edges (editz.blackcheck: blackdetect + an edge-band check).

Output formats (Plan 5): every (platform, format) pair is one file, made from that format's draft at its
[output.sizes] size: a platform's own format keeps the plain name (reels.mp4, youtube.mp4, feed.mp4), another
format gets its slug (feed-1x1.mp4, master-4x3.mp4). All of them live in one generation and one export.json
(`aspects`, `outputs` per format); a file whose draft, preset and size are unchanged is hard-linked from the live
generation, so adding a format or deleting one file re-encodes only what is new or missing. A requested format
without a current draft fails the export: it never publishes a subset.

Layout: reels/<n>/final/current.json -> gen-<k>/{<name>.mp4, <name>_silent.mp4, audio_cue.txt, export.json}.
"""
import hashlib
import json
import os
import shutil
import struct
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from editz import generations
from editz.aspects import DEFAULT_ASPECT
from editz.audio import AudioError, loudness, render_stem, renormalise
from editz.blackcheck import BlackFrames, check_video, describe
from editz.compose import ComposeError, load_draft, plan_digest
from editz.config import Config, PlatformConfig, music_root
from editz.fsutil import write_json
from editz.mediainfo import MediaError, ffprobe_json
from editz.music import load_catalog
from editz.platforms import PlatformError, output_key, output_stem, select_outputs
from editz.project import Project
from editz.rate import exact_fps, fps_str
from editz.raster import BytesRunner, RasterError, chain, ffmpeg_argv, render_to, run_bytes
from editz.edit import EditError
from editz.reel import ReelError, load_reel, reel_dir
from editz.reframe import aspect_flag

EXPORT_VERSION = 3  # 3: audio re-mastered per preset with a verified true-peak ceiling (issue #53)
TIMEOUT = 6 * 3600
LOUDNESS_TOLERANCE = 1.0  # LU
TRUE_PEAK_SLACK_DB = 0.0  # the mastering verifies the encoded file, so the ceiling is the ceiling


class ExportError(Exception):
    pass


def out_fps(p: PlatformConfig, draft_fps: int | Fraction) -> Fraction:
    """The file's frame rate: the preset's, or ("source", the default) the draft's own, exactly."""
    return Fraction(draft_fps) if p.fps == "source" else Fraction(p.fps)


def gop(p: PlatformConfig, fps: int | Fraction) -> int:
    return max(1, round(float(fps) * p.gop_s))


def video_args(p: PlatformConfig, fps: int | Fraction) -> list[str]:
    k = p.video_kbps
    return ["-c:v", "libx264", "-preset", "medium", "-profile:v", "high", "-level:v", p.level,
            "-b:v", f"{k}k", "-maxrate", f"{k * 3 // 2}k", "-bufsize", f"{k * 2}k",
            "-g", str(gop(p, fps)), "-keyint_min", str(gop(p, fps)), "-sc_threshold", "0", "-bf", "2", "-flags", "+cgop",
            "-pix_fmt", "yuv420p", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
            "-color_range", "tv"]


def video_filter(size: tuple[int, int], fps: int | Fraction, p: PlatformConfig, target: tuple[int, int]) -> str:
    """Scale only when the draft isn't already the output size (its format's [output.sizes] entry)."""
    return chain(f"scale={target[0]}:{target[1]}:flags=lanczos,setsar=1" if tuple(size) != tuple(target) else "",
                 f"fps={fps_str(out_fps(p, fps))}" if Fraction(fps) != out_fps(p, fps) else "", "format=yuv420p")


def export_cmd(draft: Path, out: Path, p: PlatformConfig, size: tuple[int, int], fps: int | Fraction,
               audio: Path | None, target: tuple[int, int]) -> list[str]:
    inputs = ["-i", str(draft)] + (["-i", str(audio)] if audio else [])
    amap = "1:a:0" if audio else "0:a:0"
    # the audio is never transcoded here: it is the draft's own AAC, or the AAC editz.audio mastered for this
    # preset (and measured after its encode). A second AAC generation overshoots the true peak again (#53: a
    # file mastered to -0.3 dBTP came out at +4.3 after the re-encode).
    return ffmpeg_argv(*inputs, "-map", "0:v:0", "-map", amap, "-vf", video_filter(size, fps, p, target), *video_args(p, out_fps(p, fps)),
                       "-c:a", "copy", "-movflags", "+faststart", "-f", "mp4", str(out))


def silent_cmd(src: Path, out: Path, sfx: Path | None = None) -> list[str]:
    """The same video stream; no audio, or (v0.9, decision 8) only the sfx stem, so the in-app track replaces the
    music bed and the whooshes stay."""
    if sfx is not None:
        return ffmpeg_argv("-i", str(src), "-i", str(sfx), "-map", "0:v:0", "-map", "1:a:0", "-c", "copy",
                           "-movflags", "+faststart", "-f", "mp4", str(out))
    return ffmpeg_argv("-i", str(src), "-map", "0:v:0", "-c", "copy", "-an", "-movflags", "+faststart", "-f", "mp4",
                       str(out))


def atoms(path: Path) -> list[str]:
    """Top-level MP4 box types in file order."""
    out = []
    with path.open("rb") as f:
        while True:
            head = f.read(8)
            if len(head) < 8:
                break
            size, kind = struct.unpack(">I4s", head)
            skip = size - 8
            if size == 1:
                skip = struct.unpack(">Q", f.read(8))[0] - 16
            out.append(kind.decode("latin-1"))
            if size == 0 or skip < 0:
                break
            f.seek(skip, 1)
    return out


def faststart(path: Path) -> bool:
    a = atoms(path)
    return "moov" in a and "mdat" in a and a.index("moov") < a.index("mdat")


def _same_rate(text: str | None, want: Fraction) -> bool:
    try:
        return Fraction(text or "0/1") == want
    except (ValueError, ZeroDivisionError):
        return False


def check(path: Path, p: PlatformConfig, target: tuple[int, int], duration_s: float, silent: bool,
          fps: int | Fraction, run: BytesRunner = run_bytes, stem: bool = False) -> dict:
    """ffprobe the file against the preset: {check: {"ok", "got"}}. A silent twin has no audio, or with `stem` the
    sfx stem: AAC-LC 48 kHz stereo under the true-peak ceiling (its loudness is the cues', not a target)."""
    try:
        info = ffprobe_json(path, run)
    except MediaError as e:
        raise ExportError(str(e)) from e
    v = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), {})
    a = [s for s in info.get("streams", []) if s.get("codec_type") == "audio"]
    dur = float(info.get("format", {}).get("duration", 0))
    level = round(float(p.level) * 10)
    rate = out_fps(p, fps)
    got = {
        "codec": (v.get("codec_name") == "h264" and v.get("profile") == "High",
                  f"{v.get('codec_name')} {v.get('profile')}"),
        "level": (v.get("level") == level, v.get("level")),
        "size": ((v.get("width"), v.get("height")) == tuple(target), f"{v.get('width')}x{v.get('height')}"),
        "pix_fmt": (v.get("pix_fmt") == "yuv420p", v.get("pix_fmt")),
        "fps": (_same_rate(v.get("avg_frame_rate"), rate) and _same_rate(v.get("r_frame_rate"), rate),
                v.get("avg_frame_rate")),
        "duration": (abs(dur - duration_s) <= 1 / float(rate) + 0.03 and dur <= p.max_duration_s, round(dur, 3)),
        "faststart": (faststart(path), " ".join(atoms(path))),
    }
    if silent and not stem:
        got["audio"] = (not a, f"{len(a)} audio stream(s)")
    else:
        s = a[0] if a else {}
        got["audio"] = ((len(a), s.get("codec_name"), s.get("profile"), s.get("sample_rate"), s.get("channels"))
                        == (1, "aac", "LC", "48000", 2), f"{s.get('codec_name')} {s.get('sample_rate')} Hz "
                                                         f"{s.get('channels')} ch")
        try:
            measured = loudness(path, run) if a else {"lufs": None, "true_peak": None}
            lufs, peak = measured["lufs"], measured["true_peak"]
        except AudioError as e:
            raise ExportError(str(e)) from e
        if not silent:
            got["loudness"] = (lufs is not None and abs(lufs - p.loudness_lufs) <= LOUDNESS_TOLERANCE, lufs)
        got["true_peak"] = (peak is not None and peak <= p.true_peak_db + TRUE_PEAK_SLACK_DB, peak)
    return {k: {"ok": bool(ok), "got": g} for k, (ok, g) in got.items()}


def audio_cue(reel: int, music_dir: Path, draft_report: dict) -> str:
    """From the draft's own report (the track and offset it was composed with), never from a later plan.json."""
    m = draft_report["music"]
    track = load_catalog(music_dir).find(m["track_id"])
    if track is not None:
        title = track.title + (f" - {track.artist}" if track.artist else "")
    else:
        title = Path(m["track"]).stem
    lines = [f"editz audio cue: reel {reel}",
             f"track: {title}",
             f"id: {m['track_id']}",
             f"file: {m['track']}",
             f"start: {m['start_s']:.3f} s into the track",
             f"length: {draft_report['duration_s']:.3f} s",
             f"bpm: {draft_report['beats']['bpm']:g}",
             *([f"licence: {track.license_url}"] if track is not None and track.license_url else []),
             *([f"credit: {track.attribution}"] if track is not None and track.attribution else []),
             "",
             "Post a *_silent.mp4 and add this sound in the app starting at the offset above: the cuts sit on its "
             "beats, and an in-app sound counts towards the trend."]
    cues = (draft_report.get("sfx") or {}).get("cues", [])
    if cues:
        lines += ["", f"sfx: {len(cues)} sound effect(s) stay on the *_silent.mp4 files (only the music is removed):",
                  *[f"  {c['at_s']:7.3f} s  {c['ref'].split('#')[0]} ({c['align']}, {c['gain_db']:+g} dB"
                    f"{', auto' if c.get('auto') else ''})" for c in cues]]
    return "\n".join(lines) + "\n"


def final_base(project: Project, reel: int) -> Path:
    return reel_dir(project, reel) / "final"


@dataclass(frozen=True)
class Output:
    """One file to make: a platform's preset at one format, from that format's draft."""

    key: str  # export.json key: "reels", "feed-1x1"
    platform: str
    aspect: str
    stem: str  # file name stem
    draft: Path
    report: dict  # the format's compose.json
    fingerprint: str  # what the file is made from: its draft, preset, size and music


def entry_fingerprint(cfg: Config, name: str, aspect: str, report: dict) -> str:
    blob = json.dumps({"v": EXPORT_VERSION, "draft": report["fingerprint"], "preset": cfg.platforms[name].model_dump(
        mode="json"), "aspect": aspect, "size": list(cfg.output.size(aspect)),
        "music": [report["music"]["track_id"], report["music"]["start_s"]]}, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def export_fingerprint(outputs: list[Output]) -> str:
    """The whole export: every requested (platform, format) file and what it is made from."""
    blob = json.dumps({"v": EXPORT_VERSION, "files": sorted([o.key, o.fingerprint] for o in outputs)})
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def plan_outputs(project: Project, reel: int, cfg: Config, platforms: str | None = None, platform: str | None = None,
                 aspects: list[str] | None = None) -> list[Output]:
    """Every (platform, format) file the export must hold: `aspects` (default: every format of the plan) times
    the platforms (default: the plan's, else each format's own, platforms.select_outputs). Each format needs a
    draft made from the current plan.json; a missing format is an error, never a smaller export."""
    plan, _ = load_reel(project, reel)
    from editz.assetlib.expand import expand_project
    try:
        plan = expand_project(project, reel, cfg, plan=plan).plan
    except (ValueError, OSError) as e:
        raise ExportError(f"asset expansion: {e}") from e
    aspects = aspects or plan.outputs()
    missing = [a for a in aspects if a not in plan.outputs()]
    if missing:
        raise ExportError(f"reel {reel} is made in {', '.join(plan.outputs())}, not {', '.join(missing)}")
    try:
        if platforms or platform:
            chosen = select_outputs(cfg, aspects, platforms=platforms, platform=platform)
        else:  # the plan's platforms cover all its formats: select over all of them, keep the ones asked for
            chosen = select_outputs(cfg, plan.outputs(), platforms=",".join(plan.platforms) or None,
                                    platform=plan.platform)
    except PlatformError as e:
        raise ExportError(str(e)) from e
    out = []
    for a in aspects:
        try:
            draft_dir, report = load_draft(project, reel, a)
        except ComposeError as e:
            raise ExportError(str(e)) from e
        if report.get("plan_digest") != plan_digest(plan):
            which = "the draft" if a == DEFAULT_ASPECT else f"the {a} draft"
            raise ExportError(f"plan.json's clips or music changed since {which} was composed; re-run "
                              f"`editz compose {project.name} --reel {reel}{aspect_flag(a)}` first")
        if tuple(report["size"]) != tuple(cfg.output.size(a)):  # never an upscaled old draft
            w, h = cfg.output.size(a)
            raise ExportError(f"the {a} draft is {report['size'][0]}x{report['size'][1]}, but {a} is now {w}x{h} "
                              f"([output.sizes]); re-run `editz reframe` and `editz compose {project.name} --reel "
                              f"{reel}{aspect_flag(a)}`")
        for n in chosen[a]:
            out.append(Output(output_key(cfg, n, a), n, a, output_stem(cfg, n, a), draft_dir / "draft.mp4", report,
                              entry_fingerprint(cfg, n, a, report)))
    stems = [o.stem for o in out]
    if len(set(stems)) != len(stems):
        raise ExportError(f"two outputs would write the same file name: {sorted(stems)}")
    return out


def _nonempty(path: Path) -> bool:
    return path.is_file() and path.stat().st_size > 0


def _live(live: Path | None) -> dict:
    """The live export.json (empty when there is none or it can't be read)."""
    try:
        old = json.loads((live / "export.json").read_text()) if live else {}
    except (OSError, ValueError):
        return {}
    return old if isinstance(old, dict) else {}


def _complete(live: Path, fp: str) -> dict | None:
    """The live generation's export.json when it is for this fingerprint and every file it lists (each
    output's video and silent twin, audio_cue.txt) exists and is not empty."""
    old = _live(live)
    if old.get("fingerprint") != fp or not old.get("platforms"):
        return None
    files = [f for e in old["platforms"].values() for f in (e.get("file"), e.get("silent"))]
    files.append(old.get("audio_cue") or "audio_cue.txt")
    return old if all(f and _nonempty(live / f) for f in files) else None


def export_current(project: Project, reel: int, cfg: Config, platforms: str | None = None,
                   platform: str | None = None, aspects: list[str] | None = None) -> dict | None:
    """The finished export of this reel (None when it has to be made again): every requested (platform, format)
    file is there and non-empty, made from the live drafts and the presets as they are now."""
    try:
        outputs = plan_outputs(project, reel, cfg, platforms, platform, aspects)
        live = generations.current(final_base(project, reel))
        return _complete(live, export_fingerprint(outputs)) if live else None
    except (ExportError, ComposeError, EditError, ReelError, PlatformError, OSError, ValueError, KeyError):
        return None


def _link(src: Path, dst: Path) -> None:
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def run_export(project: Project, reel: int, cfg: Config, platforms: str | None = None, platform: str | None = None,
               force: bool = False, run: BytesRunner = run_bytes, aspects: list[str] | None = None) -> dict:
    outputs = plan_outputs(project, reel, cfg, platforms, platform, aspects)
    too_long = [f"{o.key} ({cfg.platforms[o.platform].max_duration_s:g}s)" for o in outputs
                if o.report["duration_s"] > cfg.platforms[o.platform].max_duration_s]
    if too_long:
        raise ExportError(f"the draft is {outputs[0].report['duration_s']:g}s, longer than the cap of "
                          f"{', '.join(too_long)}; shorten the plan")
    fp = export_fingerprint(outputs)
    base = final_base(project, reel)
    live = generations.current(base)
    if live and not force:
        old = _complete(live, fp)
        if old is not None:
            return {**old, "cached": True}
    previous = _live(live).get("platforms", {}) if live and not force else {}
    gen = generations.new(base)
    try:
        out: dict = {}
        for o in outputs:
            p, report = cfg.platforms[o.platform], o.report
            file, silent = gen / f"{o.stem}.mp4", gen / f"{o.stem}_silent.mp4"
            old = previous.get(o.key)
            if (old and old.get("fingerprint") == o.fingerprint and old.get("file") == file.name
                    and old.get("silent") == silent.name and _nonempty(live / file.name)
                    and _nonempty(live / silent.name)):  # unchanged: the same file, not a new encode
                _link(live / file.name, file)
                _link(live / silent.name, silent)
                out[o.key] = {**old, "reused": True}
                continue
            size, fps = tuple(report["size"]), exact_fps(report["fps_exact"])
            out_size = cfg.output.size(o.aspect)
            target = report["music"]["target_lufs"]
            duration = report["duration_s"]
            exact_duration = float(Fraction(report["frames"]) / fps)  # frames / rate: not the rounded seconds
            # The draft's AAC is copied when it already meets this preset (target loudness, true peak under the
            # ceiling): no second lossy generation. Otherwise it is re-mastered for the preset (#53: re-encoding
            # it at 192 kbps overshot to +0.1 dBTP); the mastering measures its own encode.
            music = report["music"]
            draft_peak = music.get("draft_true_peak")
            audio, mastered = None, {"copied": True}
            if not (abs(p.loudness_lufs - target) <= 0.05 and draft_peak is not None
                    and draft_peak <= p.true_peak_db + TRUE_PEAK_SLACK_DB):
                audio = gen / f".{o.stem}.audio.m4a"
                try:
                    mastered = renormalise(o.draft, audio, p.loudness_lufs, p.true_peak_db, p.audio_kbps, run,
                                           exact_duration)
                except AudioError as e:
                    raise ExportError(str(e)) from e
            stem, stem_report = None, None
            if report.get("sfx"):  # the silent twin keeps the sfx bus, at its level in this preset's master
                from editz.config import SfxConfig
                stem = gen / f".{o.stem}.sfx.m4a"
                try:
                    stem_report = render_stem(
                        o.draft.parent / report["sfx"]["bus"], stem,
                        music["gain_db"] + p.loudness_lufs - target, p.true_peak_db, p.audio_kbps,
                        SfxConfig.model_validate(report["sfx"]["config"]), music.get("sfx_lift_db", 0.0), run,
                        exact_duration)
                except AudioError as e:
                    raise ExportError(str(e)) from e
            try:
                render_to(file, lambda t: export_cmd(o.draft, t, p, size, fps, audio, out_size), run, timeout=TIMEOUT)
                render_to(silent, lambda t: silent_cmd(file, t, stem), run, timeout=TIMEOUT)
            except RasterError as e:
                raise ExportError(f"export for {o.key} failed: {e}") from e
            if audio:
                audio.unlink()
            if stem:
                stem.unlink()
            checks = {"file": check(file, p, out_size, duration, False, fps, run),
                      "silent": check(silent, p, out_size, duration, True, fps, run, stem=stem is not None)}
            try:  # no black frames or black edges anywhere (the owner's rule for every export)
                black = check_video(file, float(out_fps(p, fps)), out_size, run)
            except BlackFrames as e:
                raise ExportError(f"{o.key}: {e}") from e
            checks["file"]["black"] = {"ok": black["ok"], "got": describe(black)}
            bad = [f"{which}.{k}: {v['got']}" for which, c in checks.items() for k, v in c.items() if not v["ok"]]
            if bad:
                raise ExportError(f"{o.key}: the export doesn't meet its preset: {'; '.join(bad)}")
            out[o.key] = {"file": file.name, "silent": silent.name, "platform": o.platform, "aspect": o.aspect,
                          "fingerprint": o.fingerprint, "checks": checks,
                          "audio": {k: mastered.get(k) for k in ("copied", "gain_db", "headroom_db", "attempts", "kbps")
                                    if k in mastered},
                          "draft_lufs": target,
                          **({"silent_sfx": {k: stem_report[k] for k in ("gain_db", "true_peak_out", "lufs_out",
                                                                          "attempts")}} if stem_report else {})}
        main = outputs[0].report  # the music is the same in every format's draft
        (gen / "audio_cue.txt").write_text(audio_cue(reel, music_root(cfg), main))
        formats = list(dict.fromkeys(o.aspect for o in outputs))
        result = {"version": EXPORT_VERSION, "reel": reel, "fingerprint": fp, "draft": str(outputs[0].draft),
                  "drafts": {o.aspect: str(o.draft) for o in outputs}, "duration_s": main["duration_s"],
                  "aspects": formats, "outputs": {a: [o.key for o in outputs if o.aspect == a] for a in formats},
                  "platforms": out, "audio_cue": "audio_cue.txt", "dir": str(gen)}
        write_json(gen / "export.json", result)
        generations.commit(base, gen)
    except BaseException:
        generations.discard(gen)
        raise
    return result
