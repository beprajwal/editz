"""Native spherical camera asset previews, checked against reel rendering primitives."""
from pathlib import Path
import shutil

import pytest

from editz.assetlib.builtins import builtin_asset
from editz.assetlib.camera_preview import camera_plan, camera_preview
from editz.camera import sendcmd_script
from editz.fx.graph import RenderContext
from editz.fx.reference import reference_pair
from editz.fx.render import ValidationConfig, decode_video


def context(name, **changes):
    return RenderContext(**({'width': 54, 'height': 96, 'fps': 10., 'frames': 8,
                             'kind': 'transition' if name == 'whip' else 'effect', 'pixel_format': 'yuv420p'} | changes))


def test_camera_plan_matches_golden_native_push_and_whip_poses():
    push_context = context('push-in', frames=5)
    push = camera_plan('push-in', {'strength': .2}, push_context)
    assert [p.fov for p in push[0].poses(push_context)] == [62.0, 60.0625, 55.8, 51.5375, 49.6]
    whip_context = context('whip')
    right = camera_plan('whip', {'direction': 'right'}, whip_context)
    assert [p.yaw for p in right[0].poses(whip_context)] == [2.1875, 8.75, 19.6875, 35.0]
    assert [p.yaw for p in right[1].poses(whip_context)] == [35.0, 50.3125, 61.25, 67.8125]
    left = camera_plan('whip', {'direction': 'left'}, whip_context)
    assert [p.yaw for p in left[0].poses(whip_context)] == [-2.1875, -8.75, -19.6875, -35.0]
    neutral = camera_plan('whip', {'direction': 'right'}, whip_context, baseline=True)
    assert {p.yaw for p in neutral[0].poses(whip_context)} == {0.0}
    assert {p.yaw for p in neutral[1].poses(whip_context)} == {70.0}


def config(ctx):
    return ValidationConfig(width=ctx.width, height=ctx.height, fps=ctx.fps,
                            duration=ctx.duration, transition_frames=ctx.frames)


def assert_contract(video, ctx):
    frames, probe, digest = decode_video(video, config(ctx))
    assert len(frames) == ctx.frames
    assert probe['width'] == ctx.width and probe['height'] == ctx.height
    assert probe['pix_fmt'] == 'yuv420p' and probe['time_base'] == '1/90000'
    assert float(__import__('fractions').Fraction(probe['avg_frame_rate'])) == ctx.fps
    return frames, digest


@pytest.mark.skipif(shutil.which('ffmpeg') is None, reason='ffmpeg required')
def test_push_preview_is_native_spherical_and_zero_strength_is_identity(tmp_path):
    manifest, _ = builtin_asset('push-in')
    ctx = context('push-in')
    refs = reference_pair(tmp_path / 'references', width=ctx.width, height=ctx.height,
                          fps=ctx.fps, duration=ctx.duration)
    result = camera_preview(manifest, {'strength': .2}, refs, tmp_path / 'push', ctx)
    frames, digest = assert_contract(result.video, ctx)
    assert result.processing_s >= 0 and result.elapsed_s > 0
    expected = sendcmd_script(camera_plan('push-in', {'strength': .2}, ctx)[0].poses(ctx), ctx.fps, ctx.width, ctx.height)
    assert result.video.with_suffix('.cmd').read_text() == expected
    zero = camera_preview(manifest, {'strength': 0.}, refs, tmp_path / 'zero', ctx)
    assert assert_contract(zero.video, ctx)[1] == assert_contract(zero.reference.a, ctx)[1]
    baseline = camera_preview(manifest, {'strength': .2}, refs, tmp_path / 'baseline', ctx, baseline=True)
    assert assert_contract(baseline.video, ctx)[1] == assert_contract(result.reference.a, ctx)[1]
    assert digest != assert_contract(baseline.video, ctx)[1]


@pytest.mark.skipif(shutil.which('ffmpeg') is None, reason='ffmpeg required')
def test_whip_preview_keeps_frames_native_scripts_and_determinism(tmp_path):
    manifest, _ = builtin_asset('whip')
    ctx = context('whip')
    refs = reference_pair(tmp_path / 'references', width=ctx.width, height=ctx.height,
                          fps=ctx.fps, duration=ctx.duration)
    first = camera_preview(manifest, {'direction': 'right'}, refs, tmp_path / 'first', ctx)
    second = camera_preview(manifest, {'direction': 'right'}, refs, tmp_path / 'second', ctx)
    assert assert_contract(first.video, ctx)[1] == assert_contract(second.video, ctx)[1]
    for name, clip in zip(('outgoing', 'incoming'), camera_plan('whip', {'direction': 'right'}, ctx)):
        assert (first.video.parent / f'{name}.cmd').read_text() == sendcmd_script(clip.poses(ctx), ctx.fps, ctx.width, ctx.height)
    assert assert_contract(first.reference.a, ctx)[1] != assert_contract(first.reference.b, ctx)[1]
    left = camera_preview(manifest, {'direction': 'left'}, refs, tmp_path / 'left', ctx)
    assert assert_contract(left.video, ctx)[1] != assert_contract(first.video, ctx)[1]
