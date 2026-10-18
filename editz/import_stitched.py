"""Fallback when local stitching is unusable: import equirectangular MP4s exported from Insta360 Studio.

With jobs, each MP4 fills that job's cache entry (stitched/<key>/clip.mp4 + result.json with
"imported": true), so later stages find it exactly where a stitch would have put it. Without jobs,
MP4s land in stitched/imported/<name>.mp4 with a <name>.json sidecar.
"""
import shutil
from collections.abc import Callable
from pathlib import Path

from editz.ffprobe import VideoInfo, probe_file
from editz.fsutil import write_json
from editz.probe import load_probe
from editz.project import Project, check_mountable
from editz.stitch import StitchError, StitchJob, resolve_job

VIDEO_EXTS = (".mp4", ".mov")


def check_equirect(path: Path, info: VideoInfo) -> None:
    if info.width != 2 * info.height:
        raise StitchError(f"{path.name} is {info.width}x{info.height}, not equirectangular 2:1; export 360 video")


def import_stitched(
    project: Project,
    videos: list[Path],
    jobs: list[StitchJob] | None = None,
    force: bool = False,
    probe: Callable[[Path], VideoInfo] = probe_file,
    copy: Callable[[Path, Path], object] = shutil.copy2,
) -> list[dict]:
    if jobs is not None and len(jobs) != len(videos):
        raise StitchError(f"{len(videos)} video(s) but {len(jobs)} job(s); give one video per job, in order")
    for v in videos:
        if not v.is_file():
            raise StitchError(f"not found: {v}")
        if v.suffix.lower() not in VIDEO_EXTS:
            raise StitchError(f"not an .mp4/.mov: {v}")
        check_mountable(v.resolve())
    infos = [probe(v) for v in videos]
    for v, info in zip(videos, infos):
        check_equirect(v, info)

    results = []
    probe_file_data = load_probe(project) if jobs is not None else None
    for i, (v, info) in enumerate(zip(videos, infos)):
        if jobs is not None:
            job = jobs[i]
            _, frames, key = resolve_job(project, probe_file_data, job)
            dest_dir = project.stitched_dir / key
            dest, meta_path = dest_dir / f"clip{v.suffix.lower()}", dest_dir / "result.json"
            meta = {"ok": True, "imported": True, "key": key, "source": job.source, "frame_range": list(frames),
                    "file": dest.name, "video": info.model_dump(mode="json"), "from": str(v.resolve())}
        else:
            dest_dir = project.stitched_dir / "imported"
            dest, meta_path = dest_dir / v.name, dest_dir / f"{v.stem}.json"
            meta = {"ok": True, "imported": True, "file": dest.name, "video": info.model_dump(mode="json"),
                    "from": str(v.resolve())}
        if dest.exists() and not force:
            raise StitchError(f"{dest} already exists (use --force to replace)")
        if force and jobs is not None:
            shutil.rmtree(dest_dir, ignore_errors=True)
        dest_dir.mkdir(parents=True, exist_ok=True)
        copy(v, dest)
        write_json(meta_path, meta)
        results.append({**meta, "path": str(dest)})
    return results
