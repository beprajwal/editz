"""Does one camera path frame every output format? (Plan 5)

Formats share the camera path, and every format keeps the main format's vertical field of view, so most framings
carry over. Two cases don't: a format narrower than the main one (1:2 from 9:16; 9:16 from a 16:9 main), and
16:9, whose horizontal field is capped at 120 degrees and so loses some of the vertical field. Then a subject the
main format keeps in frame can fall outside the other format's frame.

lost_subjects() finds that: for each tracked subject (stitched space), the source frames where its centre is
inside the main format's frame but outside this format's frame. editz does not re-centre on its own (that
would change the shot the Cameraman chose): compose reports it (compose.json `framing`), QA turns it into a
Cameraman issue, and the Cameraman's own check refuses a path that loses a subject in a format for more than
LOST_LIMIT of a clip, until it gives that format `overrides` keyframes.
"""
from collections.abc import Sequence
from dataclasses import dataclass

from editz.camera import frame_point, path_for, poses_for
from editz.edit import CameraPath
from editz.placement import _interp
from editz.track import SubjectTrack

LOST_LIMIT = 0.1  # share of a clip's frames (where the main format shows the subject) that counts as a problem


@dataclass(frozen=True)
class Lost:
    clip: str
    aspect: str
    track: int
    label: str
    frames: int  # frames this format loses the subject
    shown: int  # frames the main format shows it
    first_t: float  # source seconds

    @property
    def share(self) -> float:
        return self.frames / self.shown if self.shown else 0.0

    def as_dict(self) -> dict:
        return {"clip": self.clip, "aspect": self.aspect, "track": self.track, "label": self.label,
                "frames": self.frames, "shown": self.shown, "share": round(self.share, 3),
                "first_t": round(self.first_t, 3), "major": self.share > LOST_LIMIT}

    def message(self) -> str:
        return (f"clip {self.clip}: subject #{self.track} ({self.label}) leaves the {self.aspect} frame in "
                f"{self.frames} of {self.shown} frames from {self.first_t:.2f}s (source); give "
                f"overrides[\"{self.aspect}\"] keyframes for this clip")


def _inside(p: tuple[float, float] | None, size: tuple[int, int]) -> bool:
    return p is not None and 0 <= p[0] <= size[0] and 0 <= p[1] <= size[1]


def lost_subjects(clip: str, path: CameraPath, tracks: Sequence[SubjectTrack], track_fps: float,
                  times: Sequence[float], fps: float, main: str, main_size: tuple[int, int], aspect: str,
                  size: tuple[int, int], step: float = 0.05) -> list[Lost]:
    """Subjects shown by format `main` but outside format `aspect`'s frame, per track (only those it loses)."""
    poses_main = poses_for(path_for(path, main), times, fps, step)
    poses = poses_for(path_for(path, aspect), times, fps, step)
    out = []
    for tr in tracks:
        shown = lost = 0
        first = None
        for t, pm, po in zip(times, poses_main, poses):
            at = _interp(tr.samples, t, 1.5 / track_fps)
            if at is None:
                continue
            yaw, pitch = at[0], at[1]
            if not _inside(frame_point(pm, *main_size, yaw, pitch), main_size):
                continue
            shown += 1
            if not _inside(frame_point(po, *size, yaw, pitch), size):
                lost += 1
                first = t if first is None else first
        if lost:
            out.append(Lost(clip, aspect, tr.id, tr.label, lost, shown, first))
    return out
