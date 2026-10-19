import json

from editz.edit import CameraPath
from editz.framing import LOST_LIMIT, lost_subjects
from editz.track import SubjectTrack, TrackSample

SID = "VID_20261012_101500_007"
TIMES = [k / 10 for k in range(20)]


def path(**over) -> CameraPath:
    data = {"space": "stitched", "source": SID, "smoothing_s": 0.0,
            "keyframes": [{"t": 0.0, "yaw": 0.0, "pitch": 0.0, "fov": 70.0}], **over}
    return CameraPath.model_validate_json(json.dumps(data))


def still(tid: int, yaw: float, pitch: float, label: str = "person") -> SubjectTrack:
    return SubjectTrack(id=tid, label=label, score=1.0, samples=[
        TrackSample(t=t, yaw=yaw, pitch=pitch, w_deg=5, h_deg=10, conf=0.9) for t in TIMES])


def test_two_subjects_near_the_edges():
    """9:16 at fov 70 shows yaw +-35 and pitch +-51. A rider at yaw 30 stays in every wider format; a kite at
    pitch 47 is cut by 16:9 (its 120-degree cap leaves pitch +-44) but not by 4:5 or 1:1."""
    tracks = [still(1, 30.0, 0.0), still(2, -5.0, 47.0, "kite")]
    for aspect, size in (("4:5", (1080, 1350)), ("1:1", (1080, 1080)), ("4:3", (1440, 1080))):
        assert lost_subjects("a", path(), tracks, 10.0, TIMES, 10.0, "9:16", (1080, 1920), aspect, size) == []
    (lost,) = lost_subjects("a", path(), tracks, 10.0, TIMES, 10.0, "9:16", (1080, 1920), "16:9", (1920, 1080))
    assert (lost.track, lost.label, lost.frames, lost.shown, lost.first_t) == (2, "kite", 20, 20, 0.0)
    assert lost.share > LOST_LIMIT and lost.as_dict()["major"]
    assert 'give overrides["16:9"] keyframes' in lost.message()


def test_a_narrower_format_and_an_override_that_fixes_it():
    tracks = [still(1, 33.0, 0.0)]  # inside 9:16's +-35, outside 1:2's +-31.9
    (lost,) = lost_subjects("a", path(), tracks, 10.0, TIMES, 10.0, "9:16", (1080, 1920), "1:2", (1080, 2160))
    assert lost.frames == 20
    fixed = path(overrides={"1:2": [{"t": 0.0, "yaw": 10.0, "pitch": 0.0, "fov": 70.0}]})
    assert lost_subjects("a", fixed, tracks, 10.0, TIMES, 10.0, "9:16", (1080, 1920), "1:2", (1080, 2160)) == []


def test_subjects_the_main_format_never_shows_are_ignored():
    tracks = [still(1, 120.0, 0.0)]  # behind the camera's side in every format
    assert lost_subjects("a", path(), tracks, 10.0, TIMES, 10.0, "9:16", (1080, 1920), "16:9", (1920, 1080)) == []
