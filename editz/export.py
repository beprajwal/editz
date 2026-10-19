"""editz export: the draft -> one upload-ready MP4 per platform, a silent twin of each, and the audio cue.

Each platform's [platforms.<name>] preset (Plan 2c's table, extended here) sets the size, frame rate, H.264
High level and bitrate, closed GOP, AAC bitrate, loudness target and file name. Video is re-encoded once per
platform (scaled / re-timed only if the preset differs from the draft); the music keeps the draft's
loudness when the targets match (re-encoded at the preset's AAC bitrate) and is re-normalised (two-pass
loudnorm) when they don't. `<name>_silent.mp4` is the same video stream with no audio, for attaching the
track inside the app; `audio_cue.txt` says which track and from where.

Every file is checked with ffprobe before the generation is published: H.264 High at the preset's level,
yuv420p, size, constant frame rate, duration within one frame of the draft and under the platform's cap,
`moov` before `mdat` (+faststart), AAC-LC 48 kHz stereo at the target loudness +-1 LU, or no audio at all.

Layout: reels/<n>/final/current.json -> gen-<k>/{<name>.mp4, <name>_silent.mp4, audio_cue.txt, export.json}.
"""
import hashlib
import json
import struct
from fractions import Fraction
from pathlib import Path

from editz import generations
from editz.aspects import DEFAULT_ASPECT
from editz.audio import AudioError, loudness, renormalise
from editz.compose import ComposeError, load_draft, plan_digest
from editz.config import Config, PlatformConfig, music_root
from editz.fsutil import write_json
from editz.mediainfo import MediaError, ffprobe_json
from editz.music import load_catalog
from editz.platforms import PlatformError, select_platforms
from editz.project import Project
from editz.rate import exact_fps, fps_str
from editz.raster import BytesRunner, RasterError, chain, ffmpeg_argv, render_to, run_bytes
from editz.edit import EditError
from editz.reel import ReelError, load_reel, reel_dir

EXPORT_VERSION = 1
TIMEOUT = 6 * 3600
LOUDNESS_TOLERANCE = 1.0  # LU
TRUE_PEAK_SLACK_DB = 0.5  # AAC may overshoot the ceiling a little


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
    return ffmpeg_argv(*inputs, "-map", "0:v:0", "-map", amap, "-vf", video_filter(size, fps, p, target), *video_args(p, out_fps(p, fps)),
                       "-c:a", "aac", "-b:a", f"{p.audio_kbps}k", "-ar", "48000", "-ac", "2",
                       "-movflags", "+faststart", "-f", "mp4", str(out))


def silent_cmd(src: Path, out: Path) -> list[str]:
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
          fps: int | Fraction, run: BytesRunner = run_bytes) -> dict:
    """ffprobe the file against the preset: {check: {"ok", "got"}}."""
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
    if silent:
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
             "",
             "Post a *_silent.mp4 and add this sound in the app starting at the offset above: the cuts sit on its "
             "beats, and an in-app sound counts towards the trend."]
    return "\n".join(lines) + "\n"


def final_base(project: Project, reel: int) -> Path:
    return reel_dir(project, reel) / "final"


def export_fingerprint(cfg: Config, names: list[str], report: dict) -> str:
    presets = {n: cfg.platforms[n].model_dump(mode="json") for n in names}
    blob = json.dumps({"v": EXPORT_VERSION, "draft": report["fingerprint"], "presets": presets,
                       "size": list(cfg.output.size(DEFAULT_ASPECT)),
                       "music": [report["music"]["track_id"], report["music"]["start_s"]]}, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def _nonempty(path: Path) -> bool:
    return path.is_file() and path.stat().st_size > 0


def _complete(live: Path, fp: str) -> dict | None:
    """The live generation's export.json when it is for this fingerprint and every file it lists (each
    platform's video and silent twin, audio_cue.txt) exists and is not empty."""
    try:
        old = json.loads((live / "export.json").read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(old, dict) or old.get("fingerprint") != fp or not old.get("platforms"):
        return None
    files = [f for e in old["platforms"].values() for f in (e.get("file"), e.get("silent"))]
    files.append(old.get("audio_cue") or "audio_cue.txt")
    return old if all(f and _nonempty(live / f) for f in files) else None


def export_current(project: Project, reel: int, cfg: Config, platforms: str | None = None,
                   platform: str | None = None) -> dict | None:
    """The finished export of this reel for these platforms (None when it has to be made again): the files are
    all there and non-empty, and the export is of the live draft and the selected platforms' presets."""
    try:
        plan, _ = load_reel(project, reel)
        _, report = load_draft(project, reel)
        if platforms or platform:
            names = select_platforms(cfg, platforms=platforms, platform=platform)
        else:
            names = select_platforms(cfg, platforms=",".join(plan.platforms) or None, platform=plan.platform)
        live = generations.current(final_base(project, reel))
        if live is None or report.get("plan_digest") != plan_digest(plan):
            return None
        return _complete(live, export_fingerprint(cfg, names, report))
    except (ComposeError, EditError, ReelError, PlatformError, OSError, ValueError, KeyError):
        return None


def run_export(project: Project, reel: int, cfg: Config, platforms: str | None = None, platform: str | None = None,
               force: bool = False, run: BytesRunner = run_bytes) -> dict:
    plan, _ = load_reel(project, reel)
    try:
        draft_dir, report = load_draft(project, reel)
    except ComposeError as e:
        raise ExportError(str(e)) from e
    draft = draft_dir / "draft.mp4"
    if report.get("plan_digest") != plan_digest(plan):
        raise ExportError("plan.json's clips or music changed since the draft was composed; "
                          f"re-run `editz compose {project.name} --reel {reel}` first")
    try:
        if platforms or platform:
            names = select_platforms(cfg, platforms=platforms, platform=platform)
        else:
            names = select_platforms(cfg, platforms=",".join(plan.platforms) or None, platform=plan.platform)
    except PlatformError as e:
        raise ExportError(str(e)) from e
    duration = report["duration_s"]
    too_long = [f"{n} ({cfg.platforms[n].max_duration_s:g}s)" for n in names
                if duration > cfg.platforms[n].max_duration_s]
    if too_long:
        raise ExportError(f"the draft is {duration:g}s, longer than the cap of {', '.join(too_long)}; shorten the plan")
    stems = {n: cfg.platforms[n].filename or n for n in names}
    if len(set(stems.values())) != len(stems):
        raise ExportError(f"two platforms would write the same file name: {stems}")
    fp = export_fingerprint(cfg, names, report)
    base = final_base(project, reel)
    live = generations.current(base)
    if live and not force:
        old = _complete(live, fp)
        if old is not None:
            return {**old, "cached": True}
    gen = generations.new(base)
    try:
        out: dict = {}
        size, fps = tuple(report["size"]), exact_fps(report["fps_exact"])
        out_size = cfg.output.size(DEFAULT_ASPECT)
        target = report["music"]["target_lufs"]
        exact_duration = float(Fraction(report["frames"]) / fps)  # frames / rate: not the report's rounded seconds
        for n in names:
            p = cfg.platforms[n]
            audio = None
            if abs(p.loudness_lufs - target) > 0.05:
                audio = gen / f".{stems[n]}.audio.m4a"
                try:
                    renormalise(draft, audio, p.loudness_lufs, p.true_peak_db, p.audio_kbps, run, exact_duration)
                except AudioError as e:
                    raise ExportError(str(e)) from e
            file, silent = gen / f"{stems[n]}.mp4", gen / f"{stems[n]}_silent.mp4"
            try:
                render_to(file, lambda t: export_cmd(draft, t, p, size, fps, audio, out_size), run, timeout=TIMEOUT)
                render_to(silent, lambda t: silent_cmd(file, t), run, timeout=TIMEOUT)
            except RasterError as e:
                raise ExportError(f"export for {n} failed: {e}") from e
            if audio:
                audio.unlink()
            checks = {"file": check(file, p, out_size, duration, False, fps, run),
                      "silent": check(silent, p, out_size, duration, True, fps, run)}
            bad = [f"{which}.{k}: {v['got']}" for which, c in checks.items() for k, v in c.items() if not v["ok"]]
            if bad:
                raise ExportError(f"{n}: the export doesn't meet its preset: {'; '.join(bad)}")
            out[n] = {"file": file.name, "silent": silent.name, "checks": checks}
        (gen / "audio_cue.txt").write_text(audio_cue(reel, music_root(cfg), report))
        result = {"version": EXPORT_VERSION, "reel": reel, "fingerprint": fp, "draft": str(draft),
                  "duration_s": duration, "platforms": out, "audio_cue": "audio_cue.txt", "dir": str(gen)}
        write_json(gen / "export.json", result)
        generations.commit(base, gen)
    except BaseException:
        generations.discard(gen)
        raise
    return result
