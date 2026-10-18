from pathlib import Path

import subprocess

import numpy as np
import pytest
from media import SID, install_proxy, moving_box_clip, needs_ffmpeg, new_project, write_probe

from editz.config import Config, TrackConfig
from editz.fsutil import read_json, write_json
from editz.proxy import ProxyMeta, publish_proxy
from editz.stitch import StitchParams
from editz.track import (
    SubjectTrack, TrackError, TrackSample, merge_views, primary_track, proxy_input, run_track, stitched_input,
    to_canvas, views_for,
)
from editz.views import angles_to_flat


class BrightBlobDetector:
    """Stands in for YOLO: one 'box' detection around the bright pixels of each view."""

    names = {0: "box", 1: "other"}

    def __call__(self, images):
        out = []
        for img in images:
            ys, xs = np.nonzero(img[:, :, 1] > 200)
            if len(xs) < 4:
                out.append(np.zeros((0, 6), np.float32))
                continue
            x0, x1, y0, y1 = xs.min(), xs.max() + 1, ys.min(), ys.max() + 1
            out.append(np.array([[(x0 + x1) / 2, (y0 + y1) / 2, x1 - x0, y1 - y0, 0.9, 0]], np.float32))
        return out


class NearestTracker:
    """Stands in for ByteTrack: same id when the box is within 100 canvas px (10 deg) of a known track."""

    def __init__(self):
        self.last: dict[int, np.ndarray] = {}

    def update(self, dets):
        out = []
        for i, d in enumerate(dets):
            near = [tid for tid, p in self.last.items() if np.hypot(*(p - d[:2])) < 100]
            tid = near[0] if near else len(self.last) + 1
            self.last[tid] = d[:2].copy()
            out.append((tid, i))
        return out


CFG = Config(track=TrackConfig(fps=5.0, view_size=256, classes=["box"]))


def _project(tmp_path: Path, **box):
    project = new_project(tmp_path)
    install_proxy(project, SID, moving_box_clip(tmp_path / "box.mp4", **box))
    return project


def test_views_cover_the_horizon():
    views = views_for(TrackConfig())
    assert [v.yaw for v in views] == [0, 90, 180, -90] and all(v.fov == 100 for v in views)


def test_merge_views_dedupes_overlap():
    views = views_for(TrackConfig(view_size=200))
    # the same object at yaw 45 (inside both view 0 and view 90), plus another class at the same spot
    u0, v0 = angles_to_flat(views[0], 45, 0)
    u1, v1 = angles_to_flat(views[1], 45, 0)
    per_view = [np.array([[u0, v0, 20, 20, 0.6, 0], [u0, v0, 20, 20, 0.5, 1]], np.float32),
                np.array([[u1, v1, 20, 20, 0.8, 0]], np.float32), np.zeros((0, 6)), np.zeros((0, 6))]
    kept = merge_views(per_view, views)
    assert sorted((d["cls"], d["conf"]) for d in kept) == [(0, pytest.approx(0.8)), (1, pytest.approx(0.5))]
    assert all(d["yaw"] == pytest.approx(45, abs=0.01) for d in kept)


def test_to_canvas():
    rows = to_canvas([{"yaw": 0.0, "pitch": 0.0, "w_deg": 10.0, "h_deg": 5.0, "conf": 0.9, "cls": 2}])
    assert rows.tolist() == [[1800.0, 900.0, 100.0, 50.0, pytest.approx(0.9), 2.0]]
    assert to_canvas([]).shape == (0, 6)


def test_primary_track():
    s = lambda c: TrackSample(t=0, yaw=0, pitch=0, w_deg=10, h_deg=10, conf=c)  # noqa: E731
    tracks = [SubjectTrack(id=1, label="person", score=5.0, samples=[s(0.9)] * 2),
              SubjectTrack(id=2, label="person", score=3.0, samples=[s(0.5)] * 3)]
    assert primary_track(tracks) == 2  # id 1 is too short
    assert primary_track([]) is None


@needs_ffmpeg
def test_track_follows_moving_box(tmp_path: Path):
    project = _project(tmp_path)
    result, path = run_track(project, proxy_input(project, SID), CFG, detector=BrightBlobDetector(),
                             tracker=NearestTracker())
    assert path == project.root / "tracks" / SID / "proxy-proxy_0.00-4.00.json"
    assert read_json(path)["primary"] == result.primary == 1
    assert (result.space, result.stabilization["flowstate"]) == ("proxy", False)
    (track,) = result.tracks
    assert track.label == "box" and len(track.samples) == 20
    for s in track.samples:
        assert s.yaw == pytest.approx(-30 + 60 * s.t / 4, abs=2.0)
        assert s.pitch == pytest.approx(0, abs=1.0)
        assert s.w_deg == pytest.approx(15, abs=3)  # the box is 1/24 of 360 degrees wide


@needs_ffmpeg
def test_track_across_view_overlap_and_subrange(tmp_path: Path):
    project = _project(tmp_path, yaw_from=30, yaw_to=60)  # crosses the 40-50 deg overlap of views 0 and 90
    result, _ = run_track(project, proxy_input(project, SID), CFG, from_s=1.0, to_s=3.0,
                          detector=BrightBlobDetector(), tracker=NearestTracker())
    (track,) = result.tracks
    assert [s.t for s in track.samples] == [1.0, 1.2, 1.4, 1.6, 1.8, 2.0, 2.2, 2.4, 2.6, 2.8]
    assert all(s.yaw == pytest.approx(30 + 30 * s.t / 4, abs=2.0) for s in track.samples)


def test_track_rejects_bad_range(tmp_path: Path):
    project = new_project(tmp_path)
    (tmp_path / "empty.mp4").write_bytes(b"")
    publish_proxy(project, SID, tmp_path / "empty.mp4", ProxyMeta(source=SID, via="lrv", layout="equirect", width=960,
                                                                  height=480, fps=10.0, duration_s=4.0))
    with pytest.raises(TrackError, match="bad range"):
        run_track(project, proxy_input(project, SID), CFG, from_s=3.0, to_s=2.0, detector=BrightBlobDetector(),
                  tracker=NearestTracker())


KEY = "00000000000000aa"


def _stitched_entry(tmp_path: Path, kind: str, ranges: tuple = ((10, 30),)):
    """A Plan 2a stitched/<key>/ entry for source frames `ranges` (default 10-30: 1-3 s) of the moving box,
    stitched with the spec defaults (DYNAMICSTITCH + FlowState), as Plan 2a's result.json describes it."""
    project = new_project(tmp_path)
    write_probe(project, fps=10.0, duration_s=4.0)
    clip = moving_box_clip(tmp_path / "box.mp4")
    entry = project.root / "stitched" / KEY
    (entry / "frames").mkdir(parents=True)
    params = StitchParams(output_width=960, output_height=480)  # spec defaults: dynamicstitch + FlowState
    indices = [i for a, b in ranges for i in range(a, b)]
    write_json(entry / "job.json", {"job": {"source": SID, "frame_ranges": [list(r) for r in ranges],
                                            "params": params.model_dump(mode="json")},
                                    "frames": [list(r) for r in ranges], "key": KEY})
    result = {"ok": True, "key": KEY, "source": SID, "frame_range": [ranges[0][0], ranges[-1][1]],
              "frame_ranges": [list(r) for r in ranges], "frames": len(indices)}
    if kind == "frames":  # the real shim names frames by unpadded source index
        for i in indices:
            subprocess.run(["ffmpeg", "-v", "error", "-i", str(clip), "-vf", f"select='eq(n,{i})'", "-frames:v", "1",
                            str(entry / "frames" / f"{i}.jpg")], check=True)
        result |= {"kind": "frames", "files": [f"{i}.jpg" for i in indices],
                   "frame_map": [{"file": f"{i}.jpg", "frame": i} for i in indices], "mapping": "by-name"}
    else:
        subprocess.run(["ffmpeg", "-v", "error", "-ss", "1", "-t", "2", "-i", str(clip), "-c:v", "libx264",
                        "-preset", "ultrafast", str(entry / "clip.mp4")], check=True)
        result |= {"kind": "video", "imported": True, "file": "clip.mp4"}
    write_json(entry / "result.json", result)
    return project


@needs_ffmpeg
def test_track_on_stitched_frames_records_space_and_stabilization(tmp_path: Path):
    project = _stitched_entry(tmp_path, "frames")
    inp = stitched_input(project, KEY)
    assert (inp.space, inp.t0, inp.duration_s) == ("stitched", 1.0, 2.0)
    result, path = run_track(project, inp, CFG, detector=BrightBlobDetector(), tracker=NearestTracker())
    assert path == project.root / "tracks" / SID / f"stitched-{KEY}_1.00-3.00.json"
    assert result.space == "stitched" and result.input == KEY
    assert result.stabilization == {"by": "mediasdk", "stitch_type": "dynamicstitch", "flowstate": True,
                                    "direction_lock": False}
    (track,) = result.tracks
    assert [s.t for s in track.samples][:3] == [1.0, 1.2, 1.4] and len(track.samples) == 10  # source seconds
    assert all(s.yaw == pytest.approx(-30 + 60 * s.t / 4, abs=2.0) for s in track.samples)


@needs_ffmpeg
def test_track_on_imported_clip(tmp_path: Path):
    project = _stitched_entry(tmp_path, "video")
    result, _ = run_track(project, stitched_input(project, KEY), CFG, from_s=1.5, detector=BrightBlobDetector(),
                          tracker=NearestTracker())
    assert result.space == "stitched" and result.stabilization["by"].startswith("import-stitched")
    (track,) = result.tracks
    assert track.samples[0].t == 1.5
    assert all(s.yaw == pytest.approx(-30 + 60 * s.t / 4, abs=2.0) for s in track.samples)


@needs_ffmpeg
def test_track_on_a_multi_range_stitched_entry(tmp_path: Path):
    project = _stitched_entry(tmp_path, "frames", ranges=((10, 15), (25, 30)))  # 1.0-1.5 s and 2.5-3.0 s
    result, _ = run_track(project, stitched_input(project, KEY), CFG, detector=BrightBlobDetector(),
                          tracker=NearestTracker())
    samples = [s for tr in result.tracks for s in tr.samples]
    # sample times 2.4 and 2.6 take the frames at 2.5 and 2.6 (within half a sample); nothing comes from the gap
    assert sorted(s.t for s in samples) == [1.0, 1.2, 1.4, 2.5, 2.6, 2.8]
    assert all(s.yaw == pytest.approx(-30 + 60 * s.t / 4, abs=2.0) for s in samples)


def test_stitched_input_needs_a_usable_entry(tmp_path: Path):
    project = new_project(tmp_path)
    with pytest.raises(TrackError, match="no usable stitched entry"):
        stitched_input(project, KEY)
