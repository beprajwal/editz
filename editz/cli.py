import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Literal

import typer
from pydantic import ValidationError

from editz import __version__
from editz import config as config_mod
from editz.beats import BeatsError, beats_for
from editz.candidates import CandidatesError, candidates_path, current_candidates, run_candidates
from editz.config import (
    Config, SdkConfig, find_config_path, load_config, models_root, music_root, projects_root,
)
from editz.doctor import analysis_checks, default_runner, run_checks
from editz.ff import FFmpegError
from editz.import_stitched import import_stitched
from editz.jamendo import fetch as jamendo_fetch
from editz.jamendo import parse_bpm_range
from editz.music import (
    MusicError, Track, add_track, cache_dir, catalog_path, license_name, load_catalog, resolve_track, scan,
)
from editz.preview import PreviewError, render_preview
from editz.probe import ProbeError, run_probe
from editz.proc import run_passthrough
from editz.project import AddReport, Project, ProjectError, add_sources, create_project, load_project, relink as relink_sources
from editz.proxy import ProxyError, proxy_is_stale, run_proxy
from editz.runtime import build_build_cmd, build_builder_start_cmd, build_cleanup_cmds, build_run_cmd, parse_mount
from editz.status import stage
from editz.stitch import StitchError, StitchJob, parse_jobs, run_stitch_jobs
from editz.telemetry import TelemetryError, run_telemetry
from editz.track import TrackError, proxy_input, run_track, stitched_input, yaw_range
from editz.views import View, parse_size, wrap_yaw
from editz.vision import VisionMissing

app = typer.Typer(no_args_is_help=True, add_completion=False)


def _print_version(value: bool) -> None:
    if value:
        typer.echo(__version__)
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool,
        typer.Option("--version", callback=_print_version, is_eager=True, help="Show version and exit."),
    ] = False,
) -> None:
    """editz: turn 360° footage into short-form vertical video."""


def _load_config() -> tuple[Config, Path | None]:
    """Resolve and load config; on any problem print one line to stderr and exit 2."""
    path: Path | None = None
    try:
        path = find_config_path()
        return load_config(path), path
    except FileNotFoundError as e:
        msg = str(e)
    except ValidationError as e:
        err = e.errors()[0]
        loc = ".".join(str(x) for x in err["loc"])
        msg = f"invalid config {path}: {loc}: {err['msg']}"
    except tomllib.TOMLDecodeError as e:
        msg = f"cannot parse {path}: {e}"
    typer.echo(f"editz: {msg}", err=True)
    raise typer.Exit(2)


def _sdk_config(gl: str | None) -> SdkConfig:
    cfg, _ = _load_config()
    return cfg.sdk if gl is None else cfg.sdk.model_copy(update={"gl": gl})


def _fail(msg: str, code: int = 1) -> typer.Exit:
    typer.echo(f"editz: {msg}", err=True)
    return typer.Exit(code)


def _project(name: str) -> tuple[Config, Project]:
    cfg, _ = _load_config()
    try:
        return cfg, load_project(projects_root(cfg), name)
    except ProjectError as e:
        raise _fail(str(e)) from e


def _print_report(project: Project, report: AddReport) -> None:
    for sid in report.added:
        src = project.source(sid)
        extra = f" + {src.lrv}" if src.lrv else ""
        typer.echo(f"  + {sid} ({src.kind}: {', '.join(src.files)}{extra})")
    for sid in report.extended:
        typer.echo(f"  ~ {sid}: extended to {', '.join(project.source(sid).files)}")
    for sid in report.lrv_attached:
        typer.echo(f"  ~ {sid}: attached {project.source(sid).lrv}")
    for sid in report.unchanged:
        typer.echo(f"  = {sid} (already in project)")
    for w in report.warnings:
        typer.echo(f"  ! {w}", err=True)


@app.command("build-image")
def build_image(
    keep_builder: Annotated[
        bool, typer.Option("--keep-builder", help="Keep the builder and its cache after a successful build.")
    ] = False,
) -> None:
    """Build the amd64 SDK image from container/Containerfile."""
    cfg, _ = _load_config()
    container_dir = config_mod.REPO_ROOT / "container"
    containerfile = container_dir / "Containerfile"
    if not containerfile.exists():
        typer.echo(f"editz must run from a git checkout: {containerfile} not found", err=True)
        raise typer.Exit(1)
    start = build_builder_start_cmd(cfg.sdk)
    if start:
        typer.echo(" ".join(start))
        if run_passthrough(start) != 0:
            typer.echo(
                "note: could not start the builder with the configured resources (already running?); continuing",
                err=True,
            )
    cmd = build_build_cmd(cfg.sdk, container_dir)
    typer.echo(" ".join(cmd))
    code = run_passthrough(cmd)
    if code != 0:
        typer.echo(
            "build failed. To reclaim the builder's cache run: "
            "container builder stop; container builder delete; container image prune",
            err=True,
        )
        raise typer.Exit(code)
    if keep_builder:
        raise typer.Exit(0)
    for cleanup in build_cleanup_cmds(cfg.sdk):
        typer.echo(" ".join(cleanup))
        run_passthrough(cleanup)  # best effort: a failed cleanup must not fail a good build
    raise typer.Exit(0)


@app.command(context_settings={"allow_interspersed_args": False})
def sdk(
    cmd: Annotated[list[str], typer.Argument(help="Command to run inside the SDK image.")],
    mount: Annotated[list[str] | None, typer.Option("--mount", "-m", help="HOST:GUEST[:ro]")] = None,
    gl: Annotated[Literal["xvfb", "egl"] | None, typer.Option(help="Override GL mode.")] = None,
) -> None:
    """Run a command inside the SDK container, e.g. `editz sdk MediaSDKTest -help`."""
    try:
        mounts = [parse_mount(m) for m in mount or []]
    except ValueError as e:
        raise typer.BadParameter(str(e)) from e
    raise typer.Exit(run_passthrough(build_run_cmd(_sdk_config(gl), cmd, mounts)))


@app.command()
def doctor() -> None:
    """Check the runtime, Rosetta, SDK image, ffmpeg, software GL, librosa and the vision extra."""
    cfg, path = _load_config()
    typer.echo(f"config: {path}" if path else "config: defaults (no config.toml found)")
    checks = run_checks(cfg.sdk) + analysis_checks(models_root(cfg) / cfg.track.model, run=default_runner)
    for c in checks:
        mark = "ok  " if c.ok else "FAIL"
        typer.echo(f"[{mark}] {c.name}" + (f"  {c.detail}" if c.detail else ""))
    raise typer.Exit(0 if all(c.ok for c in checks) else 1)


@app.command()
def new(
    name: Annotated[str, typer.Argument(help="Project name (folder under [paths] projects_dir).")],
    src: Annotated[list[Path], typer.Argument(help=".insv/.insp/.lrv files or folders of them.")],
) -> None:
    """Create a project and link its source footage."""
    cfg, _ = _load_config()
    try:
        project, report = create_project(projects_root(cfg), name, src)
    except ProjectError as e:
        raise _fail(str(e)) from e
    typer.echo(f"created {project.root} with {len(project.manifest.sources)} source(s)")
    _print_report(project, report)


@app.command()
def add(
    name: Annotated[str, typer.Argument(help="Existing project name or path.")],
    src: Annotated[list[Path], typer.Argument(help=".insv/.insp/.lrv files or folders of them.")],
) -> None:
    """Add more footage to an existing project."""
    _, project = _project(name)
    try:
        report = add_sources(project, src)
    except ProjectError as e:
        raise _fail(str(e)) from e
    typer.echo(
        f"{project.name}: {len(report.added)} added, {len(report.extended)} extended, "
        f"{len(report.lrv_attached)} LRV attached"
    )
    _print_report(project, report)


@app.command()
def relink(
    name: Annotated[str, typer.Argument(help="Existing project name or path.")],
    folder: Annotated[list[Path], typer.Argument(help="Folders to search (non-recursive) for moved footage.")],
) -> None:
    """Re-point source links whose files moved (e.g. a card copied to another drive)."""
    _, project = _project(name)
    try:
        relink_warnings: list[str] = []
        relinked, missing = relink_sources(project, folder, relink_warnings)
    except ProjectError as e:
        raise _fail(str(e)) from e
    for w in relink_warnings:
        typer.echo(f"  ! {w}", err=True)
    for n in relinked:
        typer.echo(f"  relinked {n}")
    for n in missing:
        typer.echo(f"  still missing {n}", err=True)
    typer.echo(f"{project.name}: {len(relinked)} relinked, {len(missing)} still missing")


ProjectArg = Annotated[str, typer.Argument(help="Project name or path.")]
ForceOpt = Annotated[bool, typer.Option("--force", help="Redo work even if outputs exist.")]


@app.command()
def probe(project_name: ProjectArg, force: ForceOpt = False) -> None:
    """Read media info per source (ins-probe in the container) -> probe.json."""
    cfg, project = _project(project_name)
    result = None
    try:
        with stage(project.root, "probe") as run:
            result, probed = run_probe(project, cfg.sdk, force=force)
            if not probed:
                run.skip("probe.json already covers every source")
            bad = [p.id for p in result.sources.values() if not p.ok]
            if bad:
                raise ProbeError(f"probe failed for: {', '.join(bad)}")
    except (ProbeError, ProjectError) as e:
        for p in result.sources.values() if result else []:
            if not p.ok:
                typer.echo(f"  {p.id}: {p.error}", err=True)
        raise _fail(str(e)) from e
    for p in result.sources.values():
        mark = "*" if p.id in probed else " "
        typer.echo(f"{mark} {p.id}: {p.kind} {p.width}x{p.height} {p.fps:g} fps {p.duration_ms / 1000:g} s "
                   f"({p.frame_count} frames)")


@app.command()
def telemetry(project_name: ProjectArg, force: ForceOpt = False) -> None:
    """Extract gyro/GPS/exposure per source -> telemetry/<id>/*.parquet."""
    cfg, project = _project(project_name)
    try:
        with stage(project.root, "telemetry") as run:
            done = run_telemetry(project, cfg.sdk, force=force)
            if not done:
                run.skip("telemetry exists for every source")
    except (TelemetryError, ProjectError) as e:
        if isinstance(e, TelemetryError):
            _print_telemetry(e.done)
        raise _fail(str(e)) from e
    _print_telemetry(done)
    if not done:
        typer.echo("telemetry up to date")


def _print_telemetry(done: list[dict]) -> None:
    for s in done:
        c = s["counts"]
        for w in s.get("warnings", []):
            typer.echo(f"  ! {s['source']}: {w}", err=True)
        typer.echo(f"{s['source']}: {s['camera_type']} fw {s['firmware']}: gyro {c['gyro']}, gps {c['gps']}, "
                   f"exposure {c['exposure']}")


def _read_jobs(path: Path) -> list[StitchJob]:
    try:
        return parse_jobs(path.read_text())
    except OSError as e:
        raise _fail(f"cannot read {path}: {e}") from e
    except ValueError as e:  # pydantic ValidationError is a ValueError
        raise _fail(f"invalid job file {path}: {e}") from e


def _is_video_entry(r: dict) -> bool:
    return r.get("kind") == "video" or (r.get("kind") is None and bool(r.get("imported")))


@app.command("stitch-frames")
def stitch_frames(
    project_name: ProjectArg,
    job: Annotated[Path, typer.Option("--job", help="JSON file: one StitchJob or a list of them.")],
    force: ForceOpt = False,
) -> None:
    """Stitch selected frame ranges in the container -> stitched/<key>/frames/."""
    cfg, project = _project(project_name)
    jobs = _read_jobs(job)

    def progress(key: str, pct: int) -> None:
        typer.echo(f"\rstitch {key}: {pct:3d}%", nl=pct >= 100, err=True)

    try:
        with stage(project.root, "stitch-frames"):
            results = run_stitch_jobs(project, cfg.sdk, jobs, force=force, on_progress=progress)
    except (StitchError, ProjectError) as e:
        raise _fail(str(e)) from e
    for r in results:
        state = "cached" if r.get("cached") else "stitched"
        if _is_video_entry(r):  # imported Studio export: a clip, not a frame sequence
            typer.echo(f"{r['key']}: {state} imported {r.get('file', 'clip.mp4')} of {r['source']}")
            continue
        failed = [k for k, v in r.get("features", {}).items() if v == "failed"]
        warn = f"  (features failed: {', '.join(failed)})" if failed else ""
        typer.echo(f"{r['key']}: {state} {r['frames']} frame(s) of {r['source']}{warn}")


@app.command("import-stitched")
def import_stitched_cmd(
    project_name: ProjectArg,
    videos: Annotated[list[Path], typer.Argument(help="Equirectangular MP4s exported from Insta360 Studio.")],
    job: Annotated[Path | None, typer.Option("--job", help="Jobs these videos stand in for, in order.")] = None,
    force: ForceOpt = False,
) -> None:
    """Fallback: import Studio-exported 360 MP4s into stitched/."""
    _, project = _project(project_name)
    jobs = _read_jobs(job) if job else None
    try:
        results = import_stitched(project, videos, jobs=jobs, force=force)
    except (StitchError, ProjectError, ValueError) as e:
        raise _fail(str(e)) from e
    for r in results:
        v = r["video"]
        typer.echo(f"imported {r['path']} ({v['width']}x{v['height']}, {v['codec']})")


def _progress(label: str) -> Callable[[str, int], None]:
    def show(item: str, pct: int) -> None:
        typer.echo(f"\r{label} {item}: {pct:3d}%", nl=pct >= 100, err=True)

    return show


@app.command()
def proxy(project_name: ProjectArg, force: ForceOpt = False) -> None:
    """Make a 2:1 equirect proxy per video source (LRV via ffmpeg, else an SDK stitch) -> proxy/<id>.mp4."""
    cfg, project = _project(project_name)
    try:
        with stage(project.root, "proxy") as run:
            made, photos = run_proxy(project, cfg, force=force, on_progress=_progress("proxy"))
            if not made:
                run.skip("every video source has a proxy")
    except (ProxyError, ProjectError, FFmpegError) as e:
        raise _fail(str(e)) from e
    for m in made:
        how = f"SDK TEMPLATE, every {m.stride} frame(s)" if m.via == "sdk" else f"{m.via.upper()} {m.layout}"
        typer.echo(f"{m.source}: {m.width}x{m.height} {m.fps:g} fps {m.duration_s:g} s ({how})")
    for sid in photos:
        typer.echo(f"{sid}: photo, no proxy")
    if not made:
        typer.echo("proxies up to date")


@app.command("preview-view")
def preview_view(
    project_name: ProjectArg,
    source_id: Annotated[str, typer.Argument(help="Source id, as in project.json.")],
    t: Annotated[float, typer.Option("--t", "-t", min=0, help="Time in seconds.")],
    yaw: Annotated[float, typer.Option(help="Degrees; + looks right.")] = 0.0,
    pitch: Annotated[float, typer.Option(min=-90, max=90, help="Degrees; + looks up.")] = 0.0,
    fov: Annotated[float, typer.Option(min=1, max=179, help="Horizontal field of view, degrees.")] = 90.0,
    size: Annotated[str, typer.Option(help="WIDTHxHEIGHT of the PNG.")] = "1080x1920",
    out: Annotated[Path | None, typer.Option(help="Output PNG (default: previews/<id>_t.._y.._p.._f.._WxH.png).")] = None,
) -> None:
    """Render a flat view of a source's proxy at time t to a PNG and print its path (agent tool)."""
    _, project = _project(project_name)
    try:
        w, h = parse_size(size)
        project.source(source_id)
        path = render_preview(project, source_id, t, View(wrap_yaw(yaw), pitch, fov, w, h), out)
    except (ValueError, PreviewError, ProxyError, FFmpegError, ProjectError) as e:
        raise _fail(str(e)) from e
    typer.echo(str(path))


@app.command()
def candidates(project_name: ProjectArg, force: ForceOpt = False) -> None:
    """Rank 2-8 s windows across all sources -> candidates.json + keyframes/ (needs `editz proxy`)."""
    cfg, project = _project(project_name)
    for source in project.manifest.sources:
        if source.kind != "photo" and proxy_is_stale(project, cfg, source):
            typer.echo(f"  ! {source.id}: the proxy was made from other inputs or [proxy] settings than the current "
                       f"ones; run `editz proxy {project.name}` to refresh it", err=True)
    try:
        with stage(project.root, "candidates") as run:
            result = None if force else current_candidates(project, cfg)
            if result is not None:
                run.skip("candidates.json is up to date (use --force to redo)")
            else:
                result = run_candidates(project, cfg)
    except (CandidatesError, ProjectError, ProxyError, FFmpegError) as e:
        raise _fail(str(e)) from e
    for s in result.sources:
        typer.echo(f"{s.id}: {s.content_type} ({s.reason}); {s.windows} window(s)")
        for note in s.notes:
            typer.echo(f"  ! {s.id}: {note}", err=True)
    for c in result.candidates[:10]:
        golden = "  golden hour" if c.golden_hour else ""
        typer.echo(f"#{c.rank} {c.id}  {c.in_s:g}-{c.out_s:g} s  score {c.score:.3f}  yaw {c.active_yaw:g}{golden}")
    typer.echo(f"{len(result.candidates)} candidate(s) -> {candidates_path(project)}")


music_app = typer.Typer(no_args_is_help=True, help="The music library: music/ + music/music.json.")
app.add_typer(music_app, name="music")


def _track_line(t: Track) -> str:
    where = f" on {', '.join(t.platforms)}" if t.platforms else ""
    return f"{t.id}: {t.bpm:g} BPM, {t.duration_s:g} s [{', '.join(t.tags + t.mood)}]{where}"


@music_app.command("scan")
def music_scan() -> None:
    """Analyse every audio file under music/ (BPM, beats, energy) and update music.json."""
    cfg, _ = _load_config()
    music = music_root(cfg)
    try:
        catalog, report = scan(music)
    except (BeatsError, MusicError) as e:
        raise _fail(str(e)) from e
    for tid in report.added:
        typer.echo(f"+ {_track_line(catalog.find(tid))}")
    for tid in report.updated:
        typer.echo(f"~ {tid}: re-analysed (file changed)")
    for tid in report.removed:
        typer.echo(f"- {tid}: file gone")
    for msg in report.skipped:
        typer.echo(f"  skipped {msg}")
    typer.echo(f"{len(catalog.tracks)} track(s) in {catalog_path(music)}")


@music_app.command("fetch")
def music_fetch(
    mood: Annotated[str, typer.Option(help="Jamendo tag to match, e.g. chill, energetic, happy, epic.")],
    bpm: Annotated[str | None, typer.Option(help="BPM range, e.g. 100-130 (half/double time counts).")] = None,
    limit: Annotated[int, typer.Option(min=1, max=200, help="Tracks to request.")] = 5,
) -> None:
    """Download Creative Commons tracks from Jamendo into music/jamendo/ and catalogue them."""
    cfg, _ = _load_config()
    try:
        added, skipped = jamendo_fetch(music_root(cfg), cfg.music.jamendo_client_id, mood, limit,
                                       parse_bpm_range(bpm) if bpm else None,
                                       max_pages=cfg.music.fetch_max_pages,
                                       max_bytes=cfg.music.max_download_mb * 1024 * 1024)
    except (BeatsError, MusicError) as e:
        raise _fail(str(e)) from e
    for t in added:
        typer.echo(f"+ {_track_line(t)}  {t.title} by {t.artist}  {license_name(t.license_url)} {t.license_url}")
    for s in skipped:
        typer.echo(f"  skipped {s}")
    typer.echo(f"{len(added)} track(s) added")


@music_app.command("list")
def music_list() -> None:
    """List the catalogue: id, BPM, tags, mood and licence."""
    cfg, _ = _load_config()
    try:
        catalog = load_catalog(music_root(cfg))
    except (OSError, ValueError) as e:
        raise _fail(f"cannot read {catalog_path(music_root(cfg))}: {e}") from e
    for t in catalog.tracks:
        typer.echo(f"{t.id}  {t.bpm:g} BPM  {','.join(t.tags)}  {','.join(t.mood) or '-'}  {license_name(t.license_url)}")
    typer.echo(f"{len(catalog.tracks)} track(s)")


@music_app.command("add")
def music_add(
    file: Annotated[Path, typer.Argument(help="An audio file (copied into music/ unless already there).")],
    trending: Annotated[bool, typer.Option(help="Tag as trending (copied into music/trending/).")] = False,
    mood: Annotated[str | None, typer.Option(help="Comma-separated mood tags, e.g. upbeat,happy.")] = None,
    title: Annotated[str | None, typer.Option(help="Display title.")] = None,
    platforms: Annotated[str | None, typer.Option(help="Comma-separated: reels, shorts, tiktok (default: any).")] = None,
) -> None:
    """Add one track to the library."""
    cfg, _ = _load_config()
    split = lambda s: [x.strip() for x in s.split(",") if x.strip()] if s else None  # noqa: E731
    try:
        track = add_track(music_root(cfg), file, trending=trending, mood=split(mood), title=title,
                          platforms=split(platforms))
    except (BeatsError, MusicError) as e:
        raise _fail(str(e)) from e
    typer.echo(f"+ {_track_line(track)}")


@app.command()
def beats(track: Annotated[str, typer.Argument(help="Catalogue id, path under music/, or any audio file.")]) -> None:
    """Print a track's beat grid, downbeats, phrases, drops and energy curve as JSON (cached; agent tool)."""
    cfg, _ = _load_config()
    music = music_root(cfg)
    try:
        info = beats_for(resolve_track(music, track), cache_dir(music))
    except (BeatsError, MusicError) as e:
        raise _fail(str(e)) from e
    typer.echo(info.model_dump_json(indent=2))


@app.command()
def track(
    project_name: ProjectArg,
    source_id: Annotated[str | None, typer.Argument(help="Source id: track on its proxy (scouting hints).")] = None,
    stitched: Annotated[str | None, typer.Option(help="stitched/<key>: track on final stitched frames.")] = None,
    from_s: Annotated[float | None, typer.Option("--from", min=0, help="Start, source seconds.")] = None,
    to_s: Annotated[float | None, typer.Option("--to", min=0, help="End, source seconds.")] = None,
) -> None:
    """Track subjects (YOLO + ByteTrack) on flat views of a proxy or a stitched range -> tracks/<id>/*.json.

    Proxy angles are camera-frame scouting hints; camera paths must come from --stitched (FlowState) frames.
    """
    cfg, project = _project(project_name)
    if (source_id is None) == (stitched is None):
        raise _fail("give either a source id (proxy) or --stitched <key>, not both")
    try:
        inp = proxy_input(project, source_id) if stitched is None else stitched_input(project, stitched)
        result, path = run_track(project, inp, cfg, from_s, to_s)
    except (TrackError, ProxyError, ProjectError, FFmpegError, VisionMissing) as e:
        raise _fail(str(e)) from e
    typer.echo(str(path))
    for note in result.notes:
        typer.echo(f"  ! {note}", err=True)
    main = next((t for t in result.tracks if t.id == result.primary), None)
    if main is None:
        typer.echo(f"no subject followed for 3+ samples in {result.from_s:g}-{result.to_s:g} s ({result.space})")
    else:
        lo, hi = yaw_range([s.yaw for s in main.samples])
        typer.echo(f"primary #{main.id} {main.label}: {len(main.samples)} samples, yaw {lo:g}..{hi:g}"
                   f"{' (across +-180)' if lo > hi else ''} ({result.space})")
