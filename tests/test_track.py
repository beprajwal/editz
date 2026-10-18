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


class _SeamDetector:
    """A 20x40 px box that swings between yaw 172 and 188 (across the +-180 seam), drawn in whichever view sees it."""

    names = {0: "box"}

    def __init__(self, views):
        self.views, self.k = views, 0

    def __call__(self, images):
        yaw = 180 + 8 * np.sin(self.k * 0.9)
        self.k += 1
        out = []
        for v in self.views:
            pos = angles_to_flat(v, yaw, 0.0)
            ok = pos is not None and 10 < pos[0] < v.width - 10
            out.append(np.array([[pos[0], pos[1], 20, 40, 0.9, 0]], np.float32) if ok else np.zeros((0, 6), np.float32))
        return out


def test_seam_moves_away_from_a_subject_crossing_180():
    from editz.track import track_subjects
    views = views_for(CFG.track)
    img = np.zeros((256, 256, 3), np.uint8)
    frames = iter([(i * 0.2, [img] * 4) for i in range(30)])
    tracks, seam = track_subjects(frames, views, _SeamDetector(views), NearestTracker(), ["box"])
    assert abs(seam) < 100  # nowhere near the swinging subject at +-180
    assert len(tracks) == 1 and len(tracks[0].samples) == 30  # one id all the way
    # with the old fixed seam the same subject is split in two
    from editz import track as track_mod
    old = track_mod.pick_seam
    try:
        track_mod.pick_seam = lambda yaws: 180.0
        frames = iter([(i * 0.2, [img] * 4) for i in range(30)])
        tracks, seam = track_subjects(frames, views, _SeamDetector(views), NearestTracker(), ["box"])
    finally:
        track_mod.pick_seam = old
    assert seam == 180.0 and len(tracks) > 1


def test_pick_seam_and_canvas_wrap():
    from editz.track import pick_seam
    assert -180 <= pick_seam([]) <= 180
    assert pick_seam([0, 5, 10, 90, -90, 170, -170]) not in (0.0, 5.0, 175.0, -175.0)
    seam = pick_seam([0.0] * 5 + [90.0] * 5)
    for yaw in (0.0, 90.0):
        assert not (abs(((yaw - seam) % 360) - 0) < 10 or abs(((yaw - seam) % 360) - 360) < 10)  # never at the seam
    a = to_canvas([{"yaw": 179.0, "pitch": 0.0, "w_deg": 10.0, "h_deg": 5.0, "conf": 0.9, "cls": 0}], seam_yaw=0.0)
    b = to_canvas([{"yaw": -179.0, "pitch": 0.0, "w_deg": 10.0, "h_deg": 5.0, "conf": 0.9, "cls": 0}], seam_yaw=0.0)
    assert abs(a[0, 0] - b[0, 0]) < 30  # adjacent on a canvas whose seam is elsewhere
    wide = to_canvas([{"yaw": 0.0, "pitch": 60.0, "w_deg": 10.0, "h_deg": 5.0, "conf": 0.9, "cls": 0}])
    assert wide[0, 2] == pytest.approx(200.0, rel=0.01)  # 10 deg / cos(60) = 20 deg = 200 px


def test_yaw_range_is_circular():
    from editz.track import yaw_range
    assert yaw_range([-10, 5, 12]) == (-10, 12)
    assert yaw_range([170, 180, -170, -175]) == (170, -170)


def test_stitched_input_empty_frame_map_is_a_clear_error(tmp_path: Path):
    project = _stitched_entry(tmp_path, "frames")
    from editz.project import source_dir
    entry = source_dir(project.root, "stitched", KEY)
    result = read_json(entry / "result.json")
    result["frame_map"] = []
    result["files"] = []
    write_json(entry / "result.json", result)
    for f in (entry / "frames").glob("*"):
        f.unlink()
    import editz.track as track_mod
    orig = track_mod.cached_result
    track_mod.cached_result = lambda project, key: result
    try:
        with pytest.raises(TrackError, match="no frames"):
            stitched_input(project, KEY)
    finally:
        track_mod.cached_result = orig


@needs_ffmpeg
def test_frame_count_mismatch_is_an_error_not_a_truncation(tmp_path: Path):
    from editz.track import iter_view_frames
    project = _project(tmp_path)
    inp = proxy_input(project, SID)
    views = views_for(CFG.track)
    fake = lambda cmd, n: iter([b"\0" * n] * 3)  # noqa: E731  (3 frames where ~20 are expected)
    with pytest.raises(TrackError, match="produced 3 frames"):
        list(iter_view_frames(inp, 0.0, 4.0, 5.0, views, reader=fake))
    too_many = lambda cmd, n: iter([b"\0" * n] * 99)  # noqa: E731
    with pytest.raises(TrackError, match="more frames"):
        list(iter_view_frames(inp, 0.0, 4.0, 5.0, views, reader=too_many))


@needs_ffmpeg
def test_stitched_frame_links_are_per_run_and_cleaned_up(tmp_path: Path):
    from editz.track import frames_cmd
    project = _stitched_entry(tmp_path, "frames")
    inp = stitched_input(project, KEY)
    views = views_for(CFG.track)
    _, _, a = frames_cmd(inp, 1.0, 2.0, 5.0, views)
    _, _, b = frames_cmd(inp, 1.0, 2.0, 5.0, views)
    assert a != b and a.parent == b.parent and a.is_dir() and b.is_dir()
    run_track(project, inp, CFG, detector=BrightBlobDetector(), tracker=NearestTracker())
    leftovers = sorted(p for p in a.parent.iterdir())
    assert leftovers == sorted([a, b])  # run_track removed its own folder only


@needs_ffmpeg
@pytest.mark.parametrize(("a", "b"), [(None, None), (0.13, 3.37), (21.0, None), (0.1, 2.6), (5.0, 9.0)])
def test_real_ffmpeg_frame_counts_match_for_fractional_ranges(tmp_path: Path, a, b):
    """Regression (real X5 proxy, 24.44 s @ 5 fps): the expected frame count must be what ffmpeg emits."""
    from editz.track import iter_view_frames
    clip = tmp_path / "long.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x160:r=25:d=24.44",
                    "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast", str(clip)], check=True)
    project = new_project(tmp_path)
    install_proxy(project, SID, clip)
    inp = proxy_input(project, SID)
    views = views_for(CFG.track)
    end = inp.t0 + inp.duration_s
    lo, hi = (0.0 if a is None else a), (end if b is None else min(b, end))
    notes: list[str] = []
    got = list(iter_view_frames(inp, lo, hi, 5.0, views, notes=notes))  # must not raise
    assert len(got) + len(notes) == int((hi - lo) * 5 + 0.5 + 1e-9) and len(notes) <= 1
    assert got[0][0] == pytest.approx(lo, abs=1e-3)


def test_one_short_frame_is_trimmed_with_a_note_two_short_is_an_error(tmp_path: Path):
    from editz.track import iter_view_frames
    inp = TrackInput_for_tests()
    views = views_for(CFG.track)
    n = len(views) * 256 * 256 * 3
    notes: list[str] = []
    got = list(iter_view_frames(inp, 0.0, 4.0, 5.0, views, reader=lambda c, k: iter([b"\0" * k] * 19), notes=notes))
    assert len(got) == 19 and "last sample" in notes[0]
    with pytest.raises(TrackError, match="produced 18 frames"):
        list(iter_view_frames(inp, 0.0, 4.0, 5.0, views, reader=lambda c, k: iter([b"\0" * k] * 18)))
    notes.clear()
    got = list(iter_view_frames(inp, 0.0, 4.0, 5.0, views, reader=lambda c, k: iter([b"\0" * k] * 21), notes=notes))
    assert len(got) == 20 and "one frame more" in notes[0]  # one extra: dropped with a note
    with pytest.raises(TrackError, match="more frames"):
        list(iter_view_frames(inp, 0.0, 4.0, 5.0, views, reader=lambda c, k: iter([b"\0" * k] * 22)))


def TrackInput_for_tests():
    from editz.track import TrackInput
    return TrackInput(space="proxy", source=SID, ref="proxy", args=["-i", "x.mp4"], t0=0.0, duration_s=4.0,
                      stabilization={}, fingerprint="f")
