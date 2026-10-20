"""Exact native push-in/whip previews on a deterministic spherical reference.

The fixture is a moving reference image wrapped around a 2:1 equirectangular
sphere. Camera movement is delegated to reframe.render_clip; whip blur and joining
are delegated to transitions.join_graph. No flat-image substitute is used.
"""
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
import hashlib
import math
import re
import time

from editz.assetlib.builtins import builtin_asset
from editz.assetlib.canonical import canonical_json, verify_content
from editz.assetlib.models import resolve_params
from editz.camera import Pose, poses_for
from editz.config import ReframeConfig
from editz.edit import CameraPath, ClipPlan, Keyframe
from editz.effects import apply_push
from editz.fx.graph import RenderContext
from editz.fx.reference import ReferencePair, RenderError, file_hash
from editz.raster import RasterError, ffmpeg_argv, render_to, run_bytes
from editz.rate import fps_str
from editz.reel import ClipInput
from editz.reframe import ReframeError, render_clip
from editz.transitions import Resolved, Sweep, apply_sweep, join_graph, sweep_total

CAMERA_PREVIEW_VERSION = 'native-camera-v1'
_FOV = 62.0
_REFRAME = ReframeConfig(crf=0, preset='ultrafast')
_MAX_LOG_BYTES = 2 * 1024 * 1024


@dataclass(frozen=True)
class CameraPreview:
    video: Path
    reference: ReferencePair
    processing_s: float
    elapsed_s: float


@dataclass(frozen=True)
class CameraClip:
    start: int
    end: int
    yaw: float = 0.0
    push: float = 0.0
    sweep: Sweep | None = None

    def path(self) -> CameraPath:
        return CameraPath(space='stitched', source='camera-reference', smoothing_s=0.,
                          keyframes=[Keyframe(t=0., yaw=self.yaw, pitch=0., fov=_FOV)])

    def poses(self, context: RenderContext) -> list[Pose]:
        """Expose the exact native pose sequence for golden verification."""
        times = [frame / context.fps for frame in range(self.start, self.end)]
        base = poses_for(self.path(), times, context.fps, _REFRAME.angle_step)
        return apply_sweep(apply_push(base, self.push), self.sweep)

    def input(self, sphere: Path, context: RenderContext) -> ClipInput:
        clip = ClipPlan(id='camera-preview', source='camera-reference', frames=(self.start, self.end))
        return ClipInput(clip=clip, key='0' * 16, kind='video', fps=context.fps,
                         f0=self.start, f1=self.end, files=(), video=sphere, video_offset=self.start,
                         stabilization={}, stamp=CAMERA_PREVIEW_VERSION,
                         rate_hint=str(Fraction(str(context.fps))))


def camera_plan(name: str, params: dict, context: RenderContext, baseline: bool = False) -> tuple[CameraClip, ...]:
    if name not in {'push-in', 'whip'}:
        raise RenderError('camera preview supports only package-owned push-in and whip')
    manifest, _ = builtin_asset(name)
    values = resolve_params(manifest.params, params)
    if context.kind != manifest.kind or context.frames < 2:
        raise RenderError('camera preview context does not match the primitive')
    if name == 'push-in':
        return (CameraClip(0, context.frames, push=0. if baseline else values['strength']),)
    if context.frames > 30:
        raise RenderError('native whip preview is limited to 30 frames')
    half = context.frames // 2
    yaw = -70. if values['direction'] == 'left' else 70.
    turn = sweep_total(0., yaw, values['direction'])
    return (CameraClip(0, half, sweep=None if baseline else Sweep(tail=half, tail_deg=turn / 2)),
            CameraClip(half, context.frames, yaw=yaw,
                       sweep=None if baseline else Sweep(head=half, head_deg=-turn / 2)))


def _bounded_runner(run, deadline, max_video_bytes, measurements):
    """Preserve native command construction while bounding processes and recording rtime."""
    def bounded(command, timeout, stdin=None):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RenderError('camera preview exceeded its wall-clock timeout')
        argv = list(command)
        is_ffmpeg = Path(argv[0]).name == 'ffmpeg'
        if is_ffmpeg:
            # Decoder and encoder threading are both fixed. Native filter arguments
            # and pose scripts stay exactly as reframe/join_graph generated them.
            fixed = []
            for argument in argv:
                if argument == '-i':
                    fixed.extend(['-threads', '1'])
                fixed.append(argument)
            argv = fixed[:-1] + ['-loglevel', 'info', '-benchmark', '-filter_threads', '1',
                                '-filter_complex_threads', '1', '-threads', '1', '-qp', '0',
                                '-video_track_timescale', '90000', '-fs', str(max_video_bytes)] + fixed[-1:]
        code, output, error = run(argv, min(timeout, remaining), stdin)
        if len(output) > _MAX_LOG_BYTES or len(error.encode()) > _MAX_LOG_BYTES:
            raise RenderError('camera preview process output exceeded its limit')
        if code == 0 and is_ffmpeg:
            target = Path(argv[-1])
            if not target.is_file() or not 0 < target.stat().st_size < max_video_bytes:
                raise RenderError('camera preview video is missing or exceeds its output cap')
            match = re.search(r'bench:.*rtime=([0-9.]+)s', error)
            if match is None:
                raise RenderError('ffmpeg omitted camera processing-time measurement')
            measurements.append(float(match[1]))
        return code, output, error
    return bounded


def _project(sphere, clip, context, target, run):
    render_clip(clip.input(sphere, context), clip.path(), _REFRAME,
                (context.width, context.height), target, run=run, sweep=clip.sweep, push=clip.push)
    return target


def camera_preview(manifest, params, reference_pair: ReferencePair, workdir, context: RenderContext,
                   baseline=False, *, timeout=30, max_video_bytes=64 * 1024 * 1024, run=run_bytes) -> CameraPreview:
    """Render a native camera asset and return neutral projections for validation.

    processing_s sums only the output reframe/join benchmarks, excluding fixture
    and neutral-reference preparation. Baselines repeat those same output stages
    with the effect suppressed, so G9 can subtract ordinary camera-render work.
    """
    start = time.monotonic()
    if (type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 < timeout <= 120
            or type(max_video_bytes) is not int or not 1024 <= max_video_bytes <= 256 * 1024 * 1024):
        raise RenderError('invalid camera preview timeout or output cap')
    if not isinstance(context, RenderContext) or not isinstance(reference_pair, ReferencePair):
        raise RenderError('camera preview requires trusted render context and references')
    if manifest.name not in {'push-in', 'whip'} or manifest.engine != 'builtin':
        raise RenderError('camera preview supports only package-owned camera primitives')
    packaged, payload = builtin_asset(manifest.name)
    verify_content(manifest, payload)
    if manifest.content_sha256 != packaged.content_sha256 or manifest.provenance.origin != 'builtin':
        raise RenderError('camera preview manifest does not match the packaged primitive')
    values = resolve_params(packaged.params, params)
    clips = camera_plan(manifest.name, values, context, baseline)
    if (not 2 <= context.width <= 1080 or not 2 <= context.height <= 1920
            or context.width % 2 or context.height % 2 or not 1 <= context.fps <= 60
            or not 2 <= context.frames <= 240 or context.pixel_format not in {None, 'yuv420p'}):
        raise RenderError('camera preview context exceeds output limits')
    fixture = (reference_pair.width, reference_pair.height, reference_pair.fps, reference_pair.frames)
    if fixture != (context.width, context.height, context.fps, context.frames):
        raise RenderError('camera preview reference dimensions, rate or frames do not match context')
    if not reference_pair.a.is_file():
        raise RenderError('camera preview input reference is missing')
    directory = Path(workdir).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    measurements = []
    bounded = _bounded_runner(run, start + timeout, max_video_bytes, measurements)
    sphere = directory / 'source-equirect.mp4'
    try:
        # Rescaling a moving trusted fixture creates the equirectangular texture;
        # all effect movement then happens on the sphere in native v360 projection.
        render_to(sphere, lambda out: ffmpeg_argv(
            '-i', str(reference_pair.a.resolve()), '-vf',
            f'scale={context.width * 4}:{context.width * 2}:flags=bicubic,setsar=1,format=yuv420p',
            '-frames:v', str(context.frames), '-an', '-c:v', 'libx264', '-preset', 'ultrafast',
            '-crf', '0', '-pix_fmt', 'yuv420p', '-f', 'mp4', str(out)), run=bounded, timeout=timeout)
        a = _project(sphere, CameraClip(0, context.frames), context, directory / 'reference-a.mp4', bounded)
        incoming_yaw = clips[-1].yaw
        b = (_project(sphere, CameraClip(0, context.frames, yaw=incoming_yaw), context,
                      directory / 'reference-b.mp4', bounded) if manifest.name == 'whip' else a)
        references = ReferencePair(a, b, context.width, context.height, context.fps, context.frames,
                                   hashlib.sha256(canonical_json([file_hash(a), file_hash(b)])).hexdigest())
        measured_start = len(measurements)
        video = directory / ('baseline.mp4' if baseline else 'clip.mp4')
        if manifest.name == 'push-in':
            _project(sphere, clips[0], context, video, bounded)
        else:
            prefix = 'baseline-' if baseline else ''
            parts = [_project(sphere, clip, context, directory / f'{prefix}{name}.mp4', bounded)
                     for name, clip in zip(('outgoing', 'incoming'), clips)]
            half = context.frames // 2
            transitions = [] if baseline else [Resolved(1, 'whip', half * 2, values['direction'])]
            graph = '[0:v]null[c0];[1:v]null[c1];' + join_graph(
                2, [0, half], fps_str(Fraction(str(context.fps))), transitions, context.frames, '', context.width)
            render_to(video, lambda out: ffmpeg_argv(
                '-i', str(parts[0]), '-i', str(parts[1]), '-filter_complex', graph, '-map', '[v]',
                '-an', '-frames:v', str(context.frames), '-c:v', 'libx264', '-preset', 'ultrafast',
                '-crf', '0', '-pix_fmt', 'yuv420p', '-f', 'mp4', str(out)), run=bounded, timeout=timeout)
        return CameraPreview(video, references, sum(measurements[measured_start:]), time.monotonic() - start)
    except (RasterError, ReframeError) as exc:
        raise RenderError(f'native camera preview failed: {exc}') from exc
