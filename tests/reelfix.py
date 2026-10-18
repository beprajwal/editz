"""Test fixtures for reels: Plan 2a stitched/<key>/ entries made from synthetic equirect clips, and plan/camera
files written as JSON text (the way agents and humans write them).

frames_entry() writes what `editz stitch-frames` leaves behind: frames/<source index>.jpg, job.json with the
stitch params, and result.json with kind "frames", files and frame_map. video_entry() writes what
`editz import-stitched --job` leaves: clip.mp4 and result.json with kind "video" and the frame range.
"""
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from media import SID, new_project, write_probe

from editz.fsutil import write_json
from editz.project import Project
from editz.stitch import StitchParams

KEY_A = "00000000000000aa"
KEY_B = "00000000000000bb"


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y", *args], check=True)


def dot_clip(path: Path, width: int = 480, fps: int = 10, seconds: float = 4.0) -> Path:
    """A black equirect with one white 6 px dot at yaw 0, pitch 0 (the frame centre), all the way through."""
    h = width // 2
    _ffmpeg("-f", "lavfi", "-i", f"color=c=black:s={width}x{h}:r={fps}:d={seconds:g},"
            f"drawbox=x={width // 2 - 3}:y={h // 2 - 3}:w=6:h=6:c=white:t=fill",
            "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast", "-qp", "0", str(path))
    return path


def project_with_probe(tmp_path: Path, fps: float = 10.0, duration_s: float = 12.0) -> Project:
    project = new_project(tmp_path)
    write_probe(project, fps=fps, duration_s=duration_s)
    return project


def frames_entry(project: Project, key: str, clip: Path, ranges: list[tuple[int, int]], sid: str = SID,
                 params: StitchParams | None = None) -> Path:
    params = params or StitchParams(output_width=480, output_height=240)
    entry = project.root / "stitched" / key
    (entry / "frames").mkdir(parents=True)
    indices = [i for a, b in ranges for i in range(a, b)]
    with tempfile.TemporaryDirectory() as tmp:
        _ffmpeg("-i", str(clip), "-q:v", "2", "-start_number", "0", f"{tmp}/%d.jpg")
        for i in indices:
            shutil.copy(Path(tmp) / f"{i}.jpg", entry / "frames" / f"{i}.jpg")
    write_json(entry / "job.json", {"job": {"source": sid, "frame_ranges": [list(r) for r in ranges],
                                            "params": params.model_dump(mode="json")},
                                    "frames": [list(r) for r in ranges], "key": key})
    write_json(entry / "result.json", {
        "ok": True, "kind": "frames", "key": key, "source": sid, "frame_range": [ranges[0][0], ranges[-1][1]],
        "frame_ranges": [list(r) for r in ranges], "frames": len(indices), "files": [f"{i}.jpg" for i in indices],
        "frame_map": [{"file": f"{i}.jpg", "frame": i} for i in indices], "mapping": "by-name",
        "first": f"{indices[0]}.jpg", "last": f"{indices[-1]}.jpg", "features": {}, "seconds": 1.0})
    return entry


def video_entry(project: Project, key: str, clip: Path, frame_range: tuple[int, int], fps: float,
                sid: str = SID) -> Path:
    """An imported Studio export standing in for source frames [a, b): clip.mp4 holds exactly those frames."""
    entry = project.root / "stitched" / key
    entry.mkdir(parents=True)
    a, b = frame_range
    _ffmpeg("-i", str(clip), "-vf", f"trim=start_frame={a}:end_frame={b},setpts=PTS-STARTPTS",
            "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast", "-qp", "0", str(entry / "clip.mp4"))
    write_json(entry / "result.json", {"ok": True, "imported": True, "kind": "video", "key": key, "source": sid,
                                       "frame_range": [a, b], "file": "clip.mp4",
                                       "video": {"codec": "h264", "width": 480, "height": 240, "fps": fps}})
    return entry


def plan_dict(clips: list[dict], **over) -> dict:
    data = {"version": 1, "reel": 1, "clips": clips, "music": {"track": "click", "start_s": 0.0, "fade_out_s": 0.5}}
    data.update(over)
    return data


def camera_dict(paths: dict[str, list[dict]], sid: str = SID, **over) -> dict:
    return {"version": 1, "reel": 1, "clips": {cid: {"space": "stitched", "source": sid, "keyframes": kfs, "smoothing_s": 0.0,
                                       **over} for cid, kfs in paths.items()}}


def write_reel(project: Project, plan: dict, camera: dict, reel: int = 1) -> Path:
    folder = project.root / "reels" / str(reel)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "plan.json").write_text(json.dumps(plan, indent=2))
    (folder / "camera.json").write_text(json.dumps(camera, indent=2))
    return folder
