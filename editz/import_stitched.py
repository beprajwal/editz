"""Fallback when local stitching is unusable: import equirectangular MP4s exported from Insta360 Studio.

With jobs, each MP4 fills that job's cache entry (stitched/<key>/clip.<ext> + result.json with
"imported": true, "kind": "video"), so later stages find it exactly where a stitch would have put it. Without
jobs, MP4s land in stitched/imported/<name>.mp4 with a <name>.json sidecar.

Imports are all-or-nothing and never destroy a good entry first: every clip is validated, then staged in a
sibling temp folder, and only then swapped into place (old entry renamed aside, kept until the swap succeeded).
"""
import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from editz.ffprobe import VideoInfo, probe_file
from editz.fsutil import write_json
from editz.probe import load_probe
from editz.project import Project, check_mountable, source_dir
from editz.stitch import StitchError, StitchJob, resolve_job

VIDEO_EXTS = (".mp4", ".mov")
MIN_WIDTH = 1920  # smallest usable equirectangular export (1920x960)
FPS_TOLERANCE = 0.01  # relative; Studio writes 29.97 for a 30000/1001 source reported as 30


def check_equirect(path: Path, info: VideoInfo) -> None:
    if info.width != 2 * info.height:
        raise StitchError(f"{path.name} is {info.width}x{info.height}, not equirectangular 2:1; export 360 video")
    if info.width < MIN_WIDTH:
        raise StitchError(f"{path.name} is only {info.width}x{info.height}; need at least {MIN_WIDTH}x{MIN_WIDTH // 2}")


def check_matches_job(path: Path, info: VideoInfo, frames: tuple[int, int], source_fps: float) -> None:
    """The clip must be the job's range: same frame count (+-1) and frame rate. No silent resampling."""
    expected = frames[1] - frames[0]
    if source_fps <= 0:
        return  # nothing to compare against (e.g. a photo source)
    if info.fps is None or info.duration_s is None:
        raise StitchError(f"{path.name}: cannot read fps/duration, so it can't be checked against the job")
    if abs(info.fps - source_fps) > FPS_TOLERANCE * source_fps:
        raise StitchError(f"{path.name} is {info.fps:g} fps but the source is {source_fps:g} fps; re-export at the "
                          "source frame rate (editz does not resample)")
    if abs(info.duration_s - expected / source_fps) > 1 / source_fps:
        raise StitchError(f"{path.name} lasts {info.duration_s:g} s but the job covers {expected} frames "
                          f"({expected / source_fps:g} s); export exactly that range")
    if info.nb_frames is not None and abs(info.nb_frames - expected) > 1:
        raise StitchError(f"{path.name} has {info.nb_frames} frames but the job covers {expected}")


@dataclass
class _Plan:
    video: Path
    dest_dir: Path  # final folder
    dest_name: str  # clip file name inside it
    meta_name: str  # metadata file name inside it
    meta: dict
    is_entry: bool  # a whole cache entry (jobs) vs files inside stitched/imported/


def _collides(plan: _Plan) -> bool:
    """Cache-entry level for jobs (any result.json or clip, whatever its extension); file level otherwise."""
    if plan.is_entry:
        d = plan.dest_dir
        return (d / "result.json").exists() or any((d / f"clip{e}").exists() for e in VIDEO_EXTS)
    return (plan.dest_dir / plan.dest_name).exists() or (plan.dest_dir / plan.meta_name).exists()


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

    # 1. Plan and validate everything before touching the disk.
    plans: list[_Plan] = []
    probe_data = load_probe(project) if jobs is not None else None
    for i, (v, info) in enumerate(zip(videos, infos)):
        base = {"ok": True, "imported": True, "kind": "video", "video": info.model_dump(mode="json"),
                "from": str(v.resolve())}
        if jobs is not None:
            job = jobs[i]
            _, frames, key = resolve_job(project, probe_data, job)
            if not isinstance(frames, tuple):
                raise StitchError("an imported clip can stand in for one contiguous range, not several")
            check_matches_job(v, info, frames, probe_data.sources[job.source].fps)
            name = f"clip{v.suffix.lower()}"
            meta = {**base, "key": key, "source": job.source, "frame_range": list(frames), "file": name}
            plans.append(_Plan(v, source_dir(project.root, "stitched", key), name, "result.json", meta, True))
        else:
            meta = {**base, "file": v.name}
            plans.append(_Plan(v, project.stitched_dir / "imported", v.name, f"{v.stem}.json", meta, False))
    seen: set[str] = set()
    for plan in plans:
        target = plan.dest_dir if plan.is_entry else plan.dest_dir / plan.dest_name
        # every file written (clip AND sidecar), case-insensitively: studio.mp4 and studio.mov share studio.json,
        # and foo.MP4 / foo.mp4 are one file on case-insensitive APFS
        written = [plan.dest_dir] if plan.is_entry else [plan.dest_dir / plan.dest_name, plan.dest_dir / plan.meta_name]
        for w in written:
            if str(w).lower() in seen:
                raise StitchError(f"two inputs would write {w}; import them separately or rename one")
            seen.add(str(w).lower())
        if _collides(plan) and not force:
            raise StitchError(f"{target} already exists (use --force to replace)")

    # 2. Stage every import in a sibling temp folder; any failure removes only the staged folders.
    staged: list[Path] = []
    try:
        for n, plan in enumerate(plans):
            stage = project.stitched_dir / f".staging-{os.getpid()}-{n}"
            shutil.rmtree(stage, ignore_errors=True)
            stage.mkdir(parents=True)
            staged.append(stage)
            copy(plan.video, stage / plan.dest_name)
            clip = stage / plan.dest_name
            if not clip.is_file() or clip.stat().st_size == 0:
                raise StitchError(f"copy of {plan.video} produced an empty file")
            write_json(stage / plan.meta_name, plan.meta)
        # 3. Publish. Old entries are renamed aside first and removed only after every swap succeeded.
        results = []
        aside: list[tuple[Path, Path]] = []  # (renamed-aside old, its final path)
        published: list[Path] = []
        try:
            for plan, stage in zip(plans, staged):
                _publish(plan, stage, aside, published)
                results.append({**plan.meta, "path": str(plan.dest_dir / plan.dest_name)})
        except BaseException:  # undo: remove what was published, put the old entries back
            for final in published:
                _remove(final)
            for old, final in aside:
                if old.exists():
                    os.replace(old, final)
            raise
        for old, _ in aside:
            _remove(old)
        return results
    finally:
        for stage in staged:
            shutil.rmtree(stage, ignore_errors=True)


def _remove(path: Path) -> None:
    if path.is_dir():
        shutil.rmtree(path, ignore_errors=True)
    else:
        path.unlink(missing_ok=True)


def _swap_in(src: Path, final: Path, aside: list[tuple[Path, Path]], published: list[Path]) -> None:
    if final.exists():
        old = final.with_name(f"{final.name}.old-{os.getpid()}")
        _remove(old)
        os.replace(final, old)
        aside.append((old, final))
    os.replace(src, final)
    published.append(final)


def _publish(plan: _Plan, stage: Path, aside: list[tuple[Path, Path]], published: list[Path]) -> None:
    if plan.is_entry:
        _swap_in(stage, plan.dest_dir, aside, published)
        return
    plan.dest_dir.mkdir(parents=True, exist_ok=True)
    for name in (plan.dest_name, plan.meta_name):
        _swap_in(stage / name, plan.dest_dir / name, aside, published)
