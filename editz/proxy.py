"""editz proxy: one 2:1 equirect proxy per video source -> proxy/<id>/gen-<n>/{proxy.mp4,meta.json}.

Three ways, all giving proxy time t == source time t:
- "lrv": ffmpeg re-projects the LRV (v360 dual-fisheye -> equirect) on the Mac.
- "insv" (no LRV, default): the same, straight from the .insv, whose two lenses an X5 stores as two square
  HEVC streams (checked on a real X5 file: 24.4 s in 11 s with VideoToolbox, 30 s in software).
- "sdk" (no LRV, `[proxy] no_lrv = "sdk"`): MediaSDK TEMPLATE frames through ins-stitch-frames, every n-th
  frame, encoded by ffmpeg. Calibrated geometry, but ~1 s of CPU per *source* frame under Rosetta (the SDK
  decodes every frame whatever the stride), i.e. ~25x slower than real time for a 25 fps clip.

Proxies are unstabilised camera-frame views, for scouting only (see the coordinate contract in track.py).
meta.json carries a provenance fingerprint (inputs, LRV, every projection/encode setting, code version):
a proxy is reused only when it matches, and downstream fingerprints include it. Each build goes into a
new generation folder that proxy/<id>/current.json points at only once it is complete (generations.py),
so a failed or interrupted rebuild leaves the previous proxy live.
"""
import hashlib
import json
import os
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from editz import generations
from editz.config import Config, ProxyConfig, SdkConfig
from editz.ff import BytesRunner, FFmpegError, ffmpeg, gray_frame, run_bytes, run_ffmpeg, video_streams
from editz.ffprobe import probe_file
from editz.fsutil import read_json, write_json
from editz.probe import SourceProbe, load_probe
from editz.proc import run_capture, run_streaming
from editz.project import Project, Source, source_dir
from editz.runtime import build_run_cmd, runtime_cli
from editz.sdkrun import CaptureRunner, explain_exit, json_lines, layout_for
from editz.stitch import StitchError, StitchParams, build_shim_job, frame_files, require_probe

Layout = Literal["dfisheye", "dfisheye_tb", "two_streams", "equirect"]
Via = Literal["lrv", "insv", "sdk"]
Streamer = Callable[[list[str], Callable[[str], None]], int]
Progress = Callable[[str, int], None]

BLACK = 24.0  # mean luma (0-255) below which a corner counts as outside the fisheye circles
FLAT = 4.0  # luma std below which a sample frame says nothing about the layout (black/blank frame)
SAMPLE_AT = (0.1, 0.3, 0.5, 0.7, 0.9)  # fractions of the clip sampled for layout detection
PROXY_VERSION = 3


class ProxyError(Exception):
    pass


class ProxyMeta(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str
    via: Via
    layout: Layout | None = None  # layout of the LRV/.insv ffmpeg read (None for SDK proxies)
    width: int
    height: int
    fps: float
    duration_s: float
    stride: int = 1  # SDK proxies: every stride-th source frame
    fingerprint: str = ""  # provenance: see proxy_fingerprint()


def proxy_dir(project: Project, source_id: str) -> Path:
    return source_dir(project.root, "proxy", source_id)


def _live(project: Project, source_id: str) -> Path:
    gen = generations.current(proxy_dir(project, source_id))
    if gen is None or not (gen / "proxy.mp4").is_file() or not (gen / "meta.json").is_file():
        raise ProxyError(f"no proxy for {source_id}; run `editz proxy {project.name}` first")
    return gen


def proxy_path(project: Project, source_id: str) -> Path:
    """The live proxy.mp4 (raises ProxyError if there is none)."""
    return _live(project, source_id) / "proxy.mp4"


def publish_proxy(project: Project, source_id: str, video: Path, meta: ProxyMeta) -> Path:
    """Copy an already-made equirect video in as the live proxy (also used by tests and imports)."""
    base = proxy_dir(project, source_id)
    gen = generations.new(base)
    try:
        shutil.copyfile(video, gen / "proxy.mp4")
        write_json(gen / "meta.json", meta.model_dump(mode="json"))
        generations.commit(base, gen)
    except BaseException:
        generations.discard(gen)
        raise
    return gen / "proxy.mp4"


def proxy_via(source: Source, cfg: ProxyConfig) -> Via:
    if source.lrv:
        return "lrv"
    return "insv" if cfg.no_lrv == "insv" and len(source.files) == 1 else "sdk"


def sdk_image_id(cfg: SdkConfig, capture: CaptureRunner = run_capture) -> str:
    """The SDK image's id (so rebuilding the image invalidates SDK proxies); the tag if it can't be read."""
    code, out, _ = capture([runtime_cli(cfg), "image", "inspect", cfg.image], 30)
    try:
        info = json.loads(out)
        entry = info[0] if isinstance(info, list) else info
        return str(entry.get("id") or entry.get("Id") or entry.get("digest") or cfg.image)
    except (ValueError, AttributeError, IndexError):
        return cfg.image


def proxy_fingerprint(project: Project, source: Source, cfg: ProxyConfig, sdk_image: str = "") -> str:
    """Hash of what decides the proxy's pixels and orientation: inputs (name, size, mtime), LRV, settings,
    code version and, for SDK proxies, the SDK image id."""
    def sized(name: str) -> list:
        st = project.host_path(name).stat()
        return [name, st.st_size, st.st_mtime_ns]

    via = proxy_via(source, cfg)
    settings = cfg.model_dump(include={"width", "crf", "preset"} | (
        {"layout", "fisheye_fov", "yaw", "v360_extra"} if via != "sdk" else {"sdk_fps"}))
    payload = {"v": PROXY_VERSION, "via": via, "inputs": [sized(n) for n in source.files],
               "lrv": sized(source.lrv) if source.lrv else None, "settings": settings,
               "sdk_image": sdk_image if via == "sdk" else None}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]


def load_meta(project: Project, source_id: str) -> ProxyMeta:
    return ProxyMeta.model_validate(read_json(_live(project, source_id) / "meta.json"))


def corner_stats(path: Path, t: float, run: BytesRunner = run_bytes) -> tuple[float, float, float]:
    """(brightest corner patch, mean of the two circle centres, frame luma std) of a 64x32 grey frame."""
    g = gray_frame(path, t, 64, 32, run)
    patches = [g[0:3, 0:4], g[0:3, 60:64], g[29:32, 0:4], g[29:32, 60:64], g[0:3, 30:34], g[29:32, 30:34]]
    inner = (g[12:20, 12:20].mean() + g[12:20, 44:52].mean()) / 2
    return max(float(p.mean()) for p in patches), float(inner), float(g.std())


def layout_samples(path: Path, duration: float, run: BytesRunner = run_bytes) -> list[tuple[float, float, float]]:
    """corner_stats at 10/30/50/70/90% of the clip."""
    return [corner_stats(path, f * duration, run) for f in SAMPLE_AT]


def vote(sample: tuple[float, float, float]) -> Layout | None:
    """One frame's opinion on a 2:1 LRV, or None for a black/blank frame that can't tell."""
    corner, inner, std = sample
    if std < FLAT:
        return None
    return "dfisheye" if corner < BLACK and inner > corner + 8 else "equirect"


def detect_layout(streams: list[dict], samples: Callable[[], list[tuple[float, float, float]]]) -> Layout:
    """Guess the LRV layout from stream count, aspect ratio and (for 2:1) black fisheye corners.

    A 2:1 stream is judged on several frames spread over the clip; black/blank ones abstain, and the rest
    must agree. No usable frame, or disagreement, is an error asking for [proxy] layout.
    """
    hint = "set [proxy] layout in config.toml"
    if not streams:
        raise ProxyError("LRV has no video stream")
    w, h = int(streams[0]["width"]), int(streams[0]["height"])
    if len(streams) >= 2 and (int(streams[1]["width"]), int(streams[1]["height"])) == (w, h):
        return "two_streams"
    ratio = w / h
    if abs(ratio - 2.0) < 0.05:
        votes = [v for v in map(vote, samples()) if v is not None]
        if not votes:
            raise ProxyError(f"LRV layout is ambiguous: every sampled frame is black or blank; {hint}")
        if len(set(votes)) > 1:
            raise ProxyError(f"LRV layout is ambiguous: sampled frames disagree ({', '.join(votes)}); {hint}")
        return votes[0]
    if abs(ratio - 0.5) < 0.05:
        return "dfisheye_tb"
    raise ProxyError(f"cannot tell the LRV layout ({w}x{h}, {len(streams)} video stream(s)); {hint}")


def lrv_filter(layout: Layout, cfg: ProxyConfig) -> str:
    w, h = cfg.width, cfg.width // 2
    v360 = (f"v360=input=dfisheye:output=e:ih_fov={cfg.fisheye_fov:g}:iv_fov={cfg.fisheye_fov:g}:"
            f"yaw={cfg.yaw:g}:w={w}:h={h}")
    if cfg.v360_extra:
        v360 += ":" + cfg.v360_extra
    chains = {
        "equirect": f"[0:v:0]scale={w}:{h}",
        "dfisheye": f"[0:v:0]{v360}",
        "dfisheye_tb": f"[0:v:0]split[a][b];[a]crop=iw:ih/2:0:0[t];[b]crop=iw:ih/2:0:ih/2[u];[t][u]hstack,{v360}",
        "two_streams": f"[0:v:0][0:v:1]hstack,{v360}",
    }
    return chains[layout] + ",format=yuv420p[out]"


def _encode_args(cfg: ProxyConfig, fps: float, out: Path) -> list[str]:
    return ["-an", "-c:v", "libx264", "-preset", cfg.preset, "-crf", str(cfg.crf), "-g", str(max(1, round(fps))),
            "-movflags", "+faststart", "-f", "mp4", str(out)]


def ffmpeg_proxy_cmd(src: Path, out: Path, layout: Layout, cfg: ProxyConfig, fps: float) -> list[str]:
    hw = ["-hwaccel", "auto"] if cfg.hwaccel == "auto" else []
    return ffmpeg(*hw, "-i", str(src), "-filter_complex", lrv_filter(layout, cfg), "-map", "[out]",
                  "-progress", "pipe:1", "-nostats", *_encode_args(cfg, fps, out))


def progress_seconds(line: str) -> float | None:
    """Seconds encoded so far from an ffmpeg `-progress` line (out_time_us=...)."""
    if line.startswith("out_time_us="):
        try:
            return int(line.split("=", 1)[1]) / 1e6
        except ValueError:
            return None
    return None


def make_ffmpeg_proxy(
    project: Project, source: Source, cfg: ProxyConfig, via: Via, out_dir: Path,
    stream: Streamer = run_streaming, capture: CaptureRunner = run_capture, frames: BytesRunner = run_bytes,
    on_progress: Progress = lambda sid, pct: None,
) -> ProxyMeta:
    """Re-project the LRV (via "lrv") or the single .insv (via "insv") with ffmpeg v360."""
    name = source.lrv if via == "lrv" else source.files[0]
    src = project.host_path(name)
    try:
        info = probe_file(src, capture)
        streams = video_streams(src, capture)
    except (ValueError, FFmpegError) as e:
        raise ProxyError(f"{source.id}: cannot read {name}: {e}") from e
    if not info.fps or not info.duration_s:
        raise ProxyError(f"{source.id}: {name} reports no frame rate or duration")
    fps, duration = info.fps, info.duration_s
    layout: Layout = cfg.layout if cfg.layout != "auto" else detect_layout(
        streams, lambda: layout_samples(src, duration, frames))
    out = out_dir / "proxy.mp4"
    part = out.with_suffix(".part.mp4")

    def on_line(line: str) -> None:
        done = progress_seconds(line)
        if done is not None and duration > 0:
            on_progress(source.id, min(100, int(100 * done / duration)))

    code = stream(ffmpeg_proxy_cmd(src, part, layout, cfg, fps), on_line)
    if 0 < code < 128 and cfg.hwaccel == "auto":  # not a signal: maybe the hardware decoder choked; retry once
        part.unlink(missing_ok=True)
        code = stream(ffmpeg_proxy_cmd(src, part, layout, cfg.model_copy(update={"hwaccel": "none"}), fps), on_line)
    if code != 0:
        part.unlink(missing_ok=True)
        raise ProxyError(f"{source.id}: ffmpeg failed on {name} ({explain_exit(code)})")
    os.replace(part, out)
    on_progress(source.id, 100)
    return ProxyMeta(source=source.id, via=via, layout=layout, width=cfg.width, height=cfg.width // 2,
                     fps=fps, duration_s=duration)


def sdk_ranges(frame_count: int, stride: int) -> list[tuple[int, int]]:
    """Frame ranges selecting every stride-th frame (one range when stride is 1)."""
    if stride == 1:
        return [(0, frame_count)]
    return [(i, i + 1) for i in range(0, frame_count, stride)]


def make_sdk_proxy(
    project: Project, source: Source, cfg: Config, probe: SourceProbe, out_dir: Path,
    stream: Streamer = run_streaming, capture: CaptureRunner = run_capture,
    on_progress: Progress = lambda sid, pct: None,
) -> ProxyMeta:
    stride = max(1, round(probe.fps / cfg.proxy.sdk_fps))
    ranges = sdk_ranges(probe.frame_count, stride)
    expected = sum(end - start for start, end in ranges)
    work = out_dir / "work"
    shutil.rmtree(work, ignore_errors=True)
    frames_dir = work / "frames"
    frames_dir.mkdir(parents=True)
    layout = layout_for(project, [source])
    params = StitchParams(stitch_type="template", output_width=cfg.proxy.width, output_height=cfg.proxy.width // 2,
                          flowstate=False, denoise=False)
    shim_job = build_shim_job(params, [layout.guest(project.host_path(n)) for n in source.files],
                              layout.project_guest(project, frames_dir), ranges)
    write_json(work / "shim-job.json", shim_job.model_dump(mode="json"))
    final: dict = {}

    def on_line(line: str) -> None:
        for obj in json_lines(line):
            if "progress" in obj:
                on_progress(source.id, int(obj["progress"]))
            if "ok" in obj:
                final.clear()
                final.update(obj)

    args = ["ins-stitch-frames", "--job", layout.project_guest(project, work / "shim-job.json")]
    code = stream(build_run_cmd(cfg.sdk, args, layout.mounts), on_line)
    if code != 0 or not final.get("ok"):
        detail = f"{final.get('error')}: {final.get('message')}" if final else explain_exit(code)
        raise ProxyError(f"{source.id}: SDK proxy stitch failed: {detail}")
    names = frame_files(frames_dir, "jpg")  # the SDK names frames by unpadded index (0.jpg, 3.jpg, ...)
    if len(names) != expected:
        raise ProxyError(f"{source.id}: expected {expected} frames from the SDK, found {len(names)}")
    for i, name in enumerate(names):
        os.replace(frames_dir / name, frames_dir / f"seq{i:06d}.jpg")
    fps = probe.fps / stride
    out = out_dir / "proxy.mp4"
    part = out.with_suffix(".part.mp4")
    try:
        run_ffmpeg(ffmpeg("-framerate", f"{fps:.6f}", "-i", str(frames_dir / "seq%06d.jpg"),
                          "-vf", "format=yuv420p", *_encode_args(cfg.proxy, fps, part)), capture)
    except FFmpegError as e:
        part.unlink(missing_ok=True)
        raise ProxyError(f"{source.id}: encoding the SDK frames failed: {e}") from e
    os.replace(part, out)
    shutil.rmtree(work)
    on_progress(source.id, 100)
    return ProxyMeta(source=source.id, via="sdk", width=cfg.proxy.width, height=cfg.proxy.width // 2,
                     fps=round(fps, 6), duration_s=round(len(names) / fps, 6), stride=stride)


def _current(project: Project, source_id: str, fingerprint: str) -> bool:
    try:
        meta = load_meta(project, source_id)
    except (ProxyError, ValueError):  # none yet, or an older/hand-edited meta.json
        return False
    return meta.fingerprint == fingerprint and proxy_path(project, source_id).stat().st_size > 0


def run_proxy(
    project: Project, cfg: Config, force: bool = False,
    stream: Streamer = run_streaming, capture: CaptureRunner = run_capture, frames: BytesRunner = run_bytes,
    on_progress: Progress = lambda sid, pct: None,
) -> tuple[list[ProxyMeta], list[str]]:
    """Make missing or stale proxies (all with force). Returns (proxies made now, source ids skipped as photos).

    A proxy is stale when its meta.json fingerprint differs from proxy_fingerprint() (new inputs, LRV
    attached, or any projection/encode setting changed)."""
    made: list[ProxyMeta] = []
    photos: list[str] = []
    probe = None
    for source in project.manifest.sources:
        if source.kind == "photo":
            photos.append(source.id)
            continue
        fingerprint = proxy_fingerprint(project, source, cfg.proxy,
                                        sdk_image_id(cfg.sdk, capture) if proxy_via(source, cfg.proxy) == "sdk" else "")
        if not force and _current(project, source.id, fingerprint):
            continue
        via = proxy_via(source, cfg.proxy)
        if via == "sdk":
            probe = probe or load_probe(project)
            try:
                sp = require_probe(probe, source)
            except StitchError as e:
                raise ProxyError(str(e)) from e
        base = proxy_dir(project, source.id)
        gen = generations.new(base)
        try:
            if via != "sdk":
                meta = make_ffmpeg_proxy(project, source, cfg.proxy, via, gen, stream, capture, frames, on_progress)
            else:
                meta = make_sdk_proxy(project, source, cfg, sp, gen, stream, capture, on_progress)
            meta = meta.model_copy(update={"fingerprint": fingerprint})
            write_json(gen / "meta.json", meta.model_dump(mode="json"))
            generations.commit(base, gen)
        except BaseException:
            generations.discard(gen)
            raise
        made.append(meta)
    return made, photos


def proxy_is_stale(project: Project, cfg: Config, source: Source, capture: CaptureRunner = run_capture) -> bool:
    """True when the live proxy was made with different inputs/settings than the current [proxy] config."""
    try:
        meta = load_meta(project, source.id)
    except (ProxyError, ValueError):
        return False  # none at all: a different problem, reported elsewhere
    via = proxy_via(source, cfg.proxy)
    image = sdk_image_id(cfg.sdk, capture) if via == "sdk" else ""
    return meta.fingerprint != proxy_fingerprint(project, source, cfg.proxy, image)
