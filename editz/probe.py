"""editz probe: ins-probe in the container -> probe.json (one entry per source id)."""
import math
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from editz.config import SdkConfig
from editz.ff import video_streams
from editz.ffprobe import VideoInfo, probe_file
from editz.fsutil import read_json, write_json
from editz.proc import run_capture
from editz.project import Project, Source
from editz.runtime import build_run_cmd
from editz.sdkrun import SHIM_TIMEOUT, CaptureRunner, explain_exit, last_result, layout_for


class MediaType(BaseModel):
    name: str
    value: int


Layout = Literal["raw", "eac", "equirect"]


def classify_layout(streams: list[dict]) -> Layout:
    """raw: SDK-readable dual-fisheye (several streams, or anything unrecognised). eac / equirect: ONE video
    stream the camera/app already stitched (3:2 = 3x2 equi-angular cubemap faces; 2:1 = equirect)."""
    if len(streams) != 1:
        return "raw"
    w, h = int(streams[0].get("width") or 0), int(streams[0].get("height") or 0)
    if w > 0 and h > 0 and 2 * w == 3 * h:
        return "eac"
    if w > 0 and h > 0 and w == 2 * h:
        return "equirect"
    return "raw"


class SourceProbe(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    kind: Literal["video", "photo"]
    ok: bool
    error: str | None = None
    media_type: MediaType | None = None
    width: int = 0
    height: int = 0
    fps: float = 0.0
    fps_exact: str | None = None  # "30000/1001", when ffprobe measured it (the SDK reports a float only)
    bitrate: int = 0
    duration_ms: int = 0
    frame_count: int = 0
    via: Literal["sdk", "sdk+ffprobe"] = "sdk"
    layout: Layout = "raw"  # how the pixels are stored; eac/equirect are pre-stitched (MediaSDK can't read them)
    stream_width: int = 0  # the video stream's real size (the SDK reports its own logical size in width/height)
    stream_height: int = 0
    inputs: list[str] = []  # sorted file names probed; a recording that gained streams is probed again

    def size_label(self) -> str:
        """The picture's real size; the SDK's own logical size in brackets when it differs (#45: an X5 EAC .insv
        is a 3264x2176 stream that the SDK reports as 1920x1920)."""
        if self.stream_width and self.stream_height and (self.stream_width, self.stream_height) != (
                self.width, self.height):
            return f"{self.stream_width}x{self.stream_height} (SDK {self.width}x{self.height})"
        return f"{self.width}x{self.height}"


class ProbeFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sources: dict[str, SourceProbe] = {}


class ProbeError(Exception):
    pass


def load_probe(project: Project) -> ProbeFile:
    if not project.probe_path.exists():
        return ProbeFile()
    return ProbeFile.model_validate(read_json(project.probe_path))


def frame_count(fps: float, duration_ms: int) -> int:
    # +0.01 frame tolerance: SDKs report 29.97 for 30000/1001, so 10.010 s gives 299.9997 frames
    return max(0, math.floor(fps * duration_ms / 1000 + 0.01))


def from_shim(source: Source, r: dict, ffprobe: Callable[[], VideoInfo]) -> SourceProbe:
    """Turn one ins-probe result into a SourceProbe, using ffprobe when the SDK reports nothing."""
    inputs = sorted(source.files)
    if not r.get("ok"):
        return SourceProbe(id=source.id, kind=source.kind, ok=False, error=f"{r.get('error')}: {r.get('message')}",
                           inputs=inputs)
    p = SourceProbe(
        id=source.id, kind=source.kind, ok=True, media_type=MediaType(**r["media_type"]),
        width=r["width"], height=r["height"], fps=r["fps"], bitrate=r["bitrate"], duration_ms=r["duration_ms"],
        inputs=inputs,
    )
    if r.get("empty"):
        try:
            info = ffprobe()
        except ValueError as e:  # one unreadable file must not lose the other sources' results
            return SourceProbe(id=source.id, kind=source.kind, ok=False, error=str(e), inputs=inputs)
        p.media_type = None  # the SDK's value is meaningless when everything else is zero
        p.width, p.height, p.via = info.width, info.height, "sdk+ffprobe"
        if source.kind == "video":
            p.fps = info.fps or 0.0
            p.fps_exact = info.fps_exact
            p.duration_ms = round((info.duration_s or 0.0) * 1000)
    p.frame_count = 1 if source.kind == "photo" else frame_count(p.fps, p.duration_ms)
    if source.kind == "video" and p.frame_count == 0:
        p.ok, p.error = False, "no frames: fps or duration is zero"
    return p


def run_probe(
    project: Project,
    cfg: SdkConfig,
    force: bool = False,
    capture: CaptureRunner = run_capture,
    ffprobe: Callable[[Path], VideoInfo] = probe_file,
    overrides: dict[str, str | None] | None = None,
    streams: Callable[[Path], list[dict]] = video_streams,
) -> tuple[ProbeFile, list[str]]:
    """Probe sources missing from probe.json (all with force). Returns (probe file, ids probed now)."""
    current = ProbeFile() if force else load_probe(project)
    todo = [
        s for s in project.manifest.sources
        if force or s.id not in current.sources or not current.sources[s.id].ok
        or current.sources[s.id].inputs != sorted(s.files)
        or ((overrides or {}).get(s.id) or current.sources[s.id].layout) != current.sources[s.id].layout
    ]
    if not todo:
        return current, []
    layout = layout_for(project, todo)
    args = ["ins-probe"] + [",".join(layout.guest(project.host_path(n)) for n in s.files) for s in todo]
    code, out, err = capture(build_run_cmd(cfg, args, layout.mounts), SHIM_TIMEOUT)
    result = last_result(out)
    if result is None or len(result.get("results", [])) != len(todo):
        raise ProbeError(f"ins-probe gave no usable result ({explain_exit(code)}): {err.strip()[-400:]}")
    for source, r in zip(todo, result["results"]):
        p = from_shim(source, r, lambda s=source: ffprobe(project.host_path(s.files[0])))
        if p.ok and source.kind == "video":
            try:
                vs = streams(project.host_path(source.files[0]))
                p.layout = classify_layout(vs)
                if len(vs) == 1:
                    p.stream_width, p.stream_height = int(vs[0].get("width") or 0), int(vs[0].get("height") or 0)
            except Exception:  # noqa: BLE001 - ffprobe trouble must not lose the SDK's answer: stay "raw"
                pass
        if (forced := (overrides or {}).get(source.id)):
            p.layout = forced  # type: ignore[assignment]
        current.sources[source.id] = p
    write_json(project.probe_path, current.model_dump(mode="json"))
    return current, [s.id for s in todo]
