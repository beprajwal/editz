import json
import subprocess
from pathlib import Path

import numpy as np
import pytest
from media import SID, dual_fisheye, equirect_clip, needs_ffmpeg, new_project, two_stream_insv, write_probe

from editz.config import Config, ProxyConfig
from editz.ff import gray_frame, video_streams
from editz.ffprobe import probe_file
from editz import generations
from editz.fsutil import read_json
from editz.proxy import (
    ProxyError, ProxyMeta, detect_layout, layout_samples, load_meta, lrv_filter, proxy_fingerprint, proxy_path,
    publish_proxy, run_proxy, sdk_ranges,
)

CFG = Config(proxy=ProxyConfig(width=480))
SDK = Config(proxy=ProxyConfig(width=480, no_lrv="sdk"))


def _streams(*sizes):
    return [{"codec_type": "video", "width": w, "height": h} for w, h in sizes]


def no_samples():
    raise AssertionError("frame samples not expected")


FISHEYE, EQUIRECT, BLANK = (3.0, 120.0, 40.0), (90.0, 120.0, 40.0), (0.0, 0.0, 0.0)


def test_detect_layout():
    assert detect_layout(_streams((1440, 1440), (1440, 1440)), no_samples) == "two_streams"
    assert detect_layout(_streams((736, 1472)), no_samples) == "dfisheye_tb"
    assert detect_layout(_streams((1472, 736)), lambda: [BLANK, FISHEYE, FISHEYE]) == "dfisheye"  # blank abstains
    assert detect_layout(_streams((1472, 736)), lambda: [EQUIRECT] * 5) == "equirect"
    with pytest.raises(ProxyError, match="ambiguous: every sampled frame is black"):
        detect_layout(_streams((1472, 736)), lambda: [BLANK] * 5)
    with pytest.raises(ProxyError, match="ambiguous: sampled frames disagree"):
        detect_layout(_streams((1472, 736)), lambda: [FISHEYE, EQUIRECT])
    with pytest.raises(ProxyError, match="layout"):
        detect_layout(_streams((1440, 1440)), no_samples)


@needs_ffmpeg
def test_black_opening_does_not_misclassify_dual_fisheye_lrv(tmp_path: Path):
    """Reviewer regression B6: a dual-fisheye LRV that opens with 2 s of black."""
    eq = tmp_path / "eq.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=black:s=480x240:r=10:d=2",
                    "-f", "lavfi", "-i", "testsrc2=s=480x240:r=10:d=2", "-filter_complex", "[0][1]concat=n=2:v=1:a=0",
                    "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast", str(eq)], check=True)
    lrv = dual_fisheye(eq, tmp_path / "lrv.mp4")
    assert detect_layout(video_streams(lrv), lambda: layout_samples(lrv, 4.0)) == "dfisheye"


def test_lrv_filter():
    cfg = ProxyConfig(width=1920, fisheye_fov=200, yaw=90, v360_extra="ih_flip=1")
    assert lrv_filter("dfisheye", cfg) == (
        "[0:v:0]v360=input=dfisheye:output=e:ih_fov=200:iv_fov=200:yaw=90:w=1920:h=960:ih_flip=1,format=yuv420p[out]")
    assert lrv_filter("equirect", cfg) == "[0:v:0]scale=1920:960,format=yuv420p[out]"
    assert lrv_filter("two_streams", cfg).startswith("[0:v:0][0:v:1]hstack,v360=input=dfisheye")
    assert "vstack" not in lrv_filter("dfisheye_tb", cfg) and "[t][u]hstack" in lrv_filter("dfisheye_tb", cfg)


def test_sdk_ranges():
    assert sdk_ranges(10, 1) == [(0, 10)]
    assert sdk_ranges(7, 3) == [(0, 1), (3, 4), (6, 7)]


def _band_diff(a: Path, b: Path, t: float) -> float:
    """Mean absolute luma difference over the horizon band (pitch +-45), where fisheye seams matter least."""
    fa, fb = gray_frame(a, t, 240, 120), gray_frame(b, t, 240, 120)
    return float(np.abs(fa[30:90] - fb[30:90]).mean())


@needs_ffmpeg
def test_lrv_dual_fisheye_proxy_matches_source(tmp_path: Path):
    src = equirect_clip(tmp_path / "eq.mp4")
    project = new_project(tmp_path, lrv=dual_fisheye(src, tmp_path / "lrv.mp4"))
    progress = []
    made, photos = run_proxy(project, CFG, on_progress=lambda sid, pct: progress.append(pct))
    (meta,) = made
    assert (meta.via, meta.layout, meta.width, meta.height, meta.fps) == ("lrv", "dfisheye", 480, 240, 10.0)
    assert meta.duration_s == pytest.approx(12.0, abs=0.05)
    info = probe_file(proxy_path(project, SID))
    assert (info.width, info.height, info.nb_frames) == (480, 240, 120)
    assert progress and progress[-1] >= 90
    assert _band_diff(src, proxy_path(project, SID), 6.0) < 5.0
    assert load_meta(project, SID) == meta
    assert photos == []


@needs_ffmpeg
def test_lrv_already_equirect_is_detected(tmp_path: Path):
    project = new_project(tmp_path, lrv=equirect_clip(tmp_path / "eq.mp4"))
    (meta,), _ = run_proxy(project, CFG)
    assert meta.layout == "equirect"


@needs_ffmpeg
def test_layout_override(tmp_path: Path):
    project = new_project(tmp_path, lrv=equirect_clip(tmp_path / "eq.mp4"))
    cfg = Config(proxy=ProxyConfig(width=480, layout="dfisheye"))
    (meta,), _ = run_proxy(project, cfg)
    assert meta.layout == "dfisheye"


@needs_ffmpeg
def test_existing_proxy_skipped_unless_forced(tmp_path: Path):
    project = new_project(tmp_path, lrv=equirect_clip(tmp_path / "eq.mp4"))
    run_proxy(project, CFG)
    assert run_proxy(project, CFG)[0] == []
    assert len(run_proxy(project, CFG, force=True)[0]) == 1


class FakeSdk:
    """Pretends to be ins-stitch-frames: writes one JPG per selected frame, named <idx>.jpg (unpadded)."""

    def __init__(self, project, src: Path, ok: bool = True):
        self.project, self.src, self.ok = project, src, ok
        self.jobs: list[dict] = []

    def __call__(self, cmd, on_line):
        host = lambda g: self.project.root / Path(g).relative_to("/project")  # noqa: E731
        job = read_json(host(cmd[-1]))
        self.jobs.append(job)
        if not self.ok:
            on_line(json.dumps({"ok": False, "error": "E_CREATE_OFFSCREEN", "message": "no GL"}))
            return 1
        out = host(job["output_dir"])
        frames = [i for start, end in job["frame_ranges"] for i in range(start, end)]
        expr = "+".join(f"eq(n,{i})" for i in frames)
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(self.src), "-vf", f"select='{expr}'", "-fps_mode", "passthrough",
                        "-start_number", "0", str(out / "tmp%d.jpg")], check=True)
        for k, i in enumerate(frames):  # the real shim names frames by unpadded index: 0.jpg, 3.jpg, ...
            (out / f"tmp{k}.jpg").rename(out / f"{i}.jpg")
        on_line('[1/6] chatter')
        on_line(json.dumps({"progress": 100}))
        on_line(json.dumps({"ok": True, "frames": len(frames), "features": {}, "seconds": 1.0}))
        return 0


@needs_ffmpeg
def test_sdk_proxy_without_lrv(tmp_path: Path):
    src = equirect_clip(tmp_path / "eq.mp4")
    project = new_project(tmp_path)
    write_probe(project, fps=10.0, duration_s=12.0)
    fake = FakeSdk(project, src)
    cfg = Config(proxy=ProxyConfig(width=480, sdk_fps=5.0, no_lrv="sdk"))
    (meta,), _ = run_proxy(project, cfg, stream=fake)
    (job,) = fake.jobs
    assert job["stitch_type"] == "template" and job["output_size"] == [480, 240]
    assert job["flowstate"] is False and job["frame_ranges"][:2] == [[0, 1], [2, 3]] and len(job["frame_ranges"]) == 60
    assert (meta.via, meta.stride, meta.fps, meta.duration_s) == ("sdk", 2, 5.0, 12.0)
    info = probe_file(proxy_path(project, SID))
    assert (info.nb_frames, info.width) == (60, 480)
    assert info.duration_s == pytest.approx(12.0, abs=0.05)
    assert _band_diff(src, proxy_path(project, SID), 6.0) < 3.0
    assert not (proxy_path(project, SID).parent / "work").exists()


def test_sdk_proxy_needs_probe(tmp_path: Path):
    project = new_project(tmp_path)
    with pytest.raises(ProxyError, match="editz probe"):
        run_proxy(project, SDK, stream=lambda c, f: 0)


def test_sdk_failure_reported(tmp_path: Path):
    project = new_project(tmp_path)
    write_probe(project)
    with pytest.raises(ProxyError, match="E_CREATE_OFFSCREEN: no GL"):
        run_proxy(project, SDK, stream=FakeSdk(project, tmp_path / "unused.mp4", ok=False))
    assert generations.current(project.root / "proxy" / SID) is None
    assert [p for p in (project.root / "proxy" / SID).iterdir() if p.name != ".lock"] == []  # the failed generation was discarded


def test_photos_are_skipped(tmp_path: Path):
    project = new_project(tmp_path, "IMG_20250709_164528_00_005.insp")
    assert run_proxy(project, CFG) == ([], ["IMG_20250709_164528_005"])


def test_load_meta_missing(tmp_path: Path):
    project = new_project(tmp_path)
    with pytest.raises(ProxyError, match="editz proxy trip"):
        load_meta(project, SID)


@needs_ffmpeg
def test_insv_proxy_from_two_lens_streams(tmp_path: Path):
    src = equirect_clip(tmp_path / "eq.mp4")
    project = new_project(tmp_path, insv=two_stream_insv(src, tmp_path / "x5.insv"))
    (meta,), _ = run_proxy(project, CFG)
    assert (meta.via, meta.layout, meta.width, meta.fps) == ("insv", "two_streams", 480, 10.0)
    assert _band_diff(src, proxy_path(project, SID), 6.0) < 5.0


def test_changed_projection_config_rebuilds_proxy(tmp_path: Path, monkeypatch):
    """Reviewer regression B4: a proxy made with other settings (or before fingerprints) is rebuilt."""
    import editz.proxy as proxy_module

    project = new_project(tmp_path)
    meta = ProxyMeta(source=SID, via="sdk", width=480, height=240, fps=10, duration_s=12)
    (tmp_path / "old.mp4").write_bytes(b"old-proxy")
    publish_proxy(project, SID, tmp_path / "old.mp4", meta)
    calls = []

    def fake_sdk(project, source, cfg, probe, out_dir, *rest):
        calls.append(1)
        (out_dir / "proxy.mp4").write_bytes(b"new-proxy")
        return meta

    monkeypatch.setattr(proxy_module, "load_probe", lambda p: object())
    monkeypatch.setattr(proxy_module, "require_probe", lambda p, s: object())
    monkeypatch.setattr(proxy_module, "make_sdk_proxy", fake_sdk)
    cfg = Config(proxy=ProxyConfig(width=960, no_lrv="sdk"))
    image = {"id": "img1"}
    capture = lambda cmd, t: (0, json.dumps([image]), "")  # noqa: E731  (container image inspect)
    run_proxy(project, cfg, capture=capture)  # meta.json has no fingerprint: rebuilt
    expected = proxy_fingerprint(project, project.source(SID), cfg.proxy, "img1")
    assert len(calls) == 1 and load_meta(project, SID).fingerprint == expected
    run_proxy(project, cfg, capture=capture)  # now current: skipped
    assert len(calls) == 1
    image["id"] = "img2"  # the SDK image was rebuilt: SDK proxies are stale
    run_proxy(project, cfg, capture=capture)
    assert len(calls) == 2
    run_proxy(project, Config(proxy=ProxyConfig(width=480, no_lrv="sdk")), capture=capture)  # width changed
    assert len(calls) == 3


def test_fingerprint_covers_geometry_inputs_and_lrv(tmp_path: Path):
    project = new_project(tmp_path)
    src = project.source(SID)
    base = proxy_fingerprint(project, src, ProxyConfig())
    assert base == proxy_fingerprint(project, src, ProxyConfig())
    for change in ({"yaw": 10}, {"fisheye_fov": 200}, {"width": 960}, {"v360_extra": "ih_flip=1"},
                   {"layout": "dfisheye"}, {"no_lrv": "sdk"}):
        assert proxy_fingerprint(project, src, ProxyConfig(**change)) != base, change
    assert proxy_fingerprint(project, src, ProxyConfig(hwaccel="none")) == base  # decode path, same pixels
    project.host_path(src.files[0]).write_bytes(b"other footage")
    assert proxy_fingerprint(project, src, ProxyConfig()) != base


def test_fingerprint_covers_mtime_and_sdk_image(tmp_path: Path):
    import os
    project = new_project(tmp_path)
    src = project.source(SID)
    base = proxy_fingerprint(project, src, ProxyConfig())
    path = project.host_path(src.files[0])
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))  # same size, newer content
    assert proxy_fingerprint(project, src, ProxyConfig()) != base
    sdk = ProxyConfig(no_lrv="sdk")
    assert proxy_fingerprint(project, src, sdk, "img1") != proxy_fingerprint(project, src, sdk, "img2")
    assert proxy_fingerprint(project, src, ProxyConfig(), "img1") == proxy_fingerprint(project, src, ProxyConfig(), "img2")
    from editz.proxy import sdk_image_id
    from editz.config import SdkConfig
    assert sdk_image_id(SdkConfig(), lambda c, t: (0, '[{"id": "abc"}]', "")) == "abc"
    assert sdk_image_id(SdkConfig(), lambda c, t: (1, "", "no such image")) == SdkConfig().image


@needs_ffmpeg
def test_hwaccel_failure_retries_in_software(tmp_path: Path):
    project = new_project(tmp_path, lrv=equirect_clip(tmp_path / "eq.mp4"))
    seen = []

    def stream(cmd, on_line):
        seen.append("-hwaccel" in cmd)
        if "-hwaccel" in cmd:
            return 1  # the hardware decoder choked
        return subprocess.run(cmd, capture_output=True).returncode

    made, _ = run_proxy(project, CFG, stream=stream)
    assert seen == [True, False] and len(made) == 1 and proxy_path(project, SID).stat().st_size > 0
    seen.clear()
    with pytest.raises(ProxyError):
        run_proxy(project, CFG, force=True, stream=lambda cmd, on_line: (seen.append(1), 130)[1])  # Ctrl-C: no retry
    assert seen == [1]


@needs_ffmpeg
def test_proxy_is_stale_when_settings_change(tmp_path: Path):
    from editz.proxy import proxy_is_stale
    project = new_project(tmp_path, lrv=equirect_clip(tmp_path / "eq.mp4"))
    assert not proxy_is_stale(project, CFG, project.source(SID))  # no proxy yet: nothing to warn about
    run_proxy(project, CFG)
    assert not proxy_is_stale(project, CFG, project.source(SID))
    assert proxy_is_stale(project, Config(proxy=ProxyConfig(width=480, yaw=30)), project.source(SID))


@needs_ffmpeg
def test_missing_proxy_file_is_rebuilt(tmp_path: Path):
    project = new_project(tmp_path, lrv=equirect_clip(tmp_path / "eq.mp4"))
    run_proxy(project, CFG)
    proxy_path(project, SID).unlink()
    assert len(run_proxy(project, CFG)[0]) == 1


@needs_ffmpeg
def test_failed_rebuild_keeps_the_previous_proxy(tmp_path: Path):
    project = new_project(tmp_path, lrv=equirect_clip(tmp_path / "eq.mp4"))
    run_proxy(project, CFG)
    old = proxy_path(project, SID)
    with pytest.raises(ProxyError, match="ffmpeg failed"):
        run_proxy(project, CFG, force=True, stream=lambda cmd, on_line: 1)
    assert proxy_path(project, SID) == old and old.is_file()
    assert sorted(p.name for p in (project.root / "proxy" / SID).iterdir() if p.name != ".lock") == ["current.json", old.parent.name]
