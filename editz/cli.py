import functools
import sys
import json
import os
import re
import shutil
import tempfile
import tomllib
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Annotated, Literal

import typer
from pydantic import ValidationError

from editz import __version__
from editz import config as config_mod
from editz.assets import VENDOR_REQUIRED, bundled_container_dir
from editz.beats import BeatsError, beats_for
from editz.candidates import CandidatesError, candidates_path, current_candidates, run_candidates
from editz.config import (
    Config, SdkConfig, find_config_path, fonts_root, load_config, luts_root, models_root, music_root, projects_root,
)
from editz.doctor import analysis_checks, default_runner, fx_checks, run_checks, text_checks
from editz.ff import FFmpegError
from editz.fonts import GOOGLE_FONTS_COMMIT, FontError, add_font, find_family, sync_fonts
from editz.fonts import load_catalog as load_font_catalog
from editz.grade import AppliedLook, GradeError, grade, grade_preview, stitched_still, thumbnail
from editz.import_stitched import import_stitched
from editz.jamendo import fetch as jamendo_fetch
from editz.jamendo import parse_bpm_range
from editz.library import LibraryError, bake_look, cube_path, entry_paths, list_entries, load_entry
from editz.looks import Look, colour_filter, look_seed
from editz.lut import bake_table, cube_text
from editz.music import (
    MusicError, Track, add_track, cache_dir, catalog_path, license_name, load_catalog, resolve_track, scan,
)
from editz.preview import PreviewError, render_preview
from editz.aspects import AspectError, check_aspect
from editz.platforms import PlatformError, safe_zone_for, select_outputs
from editz.probe import ProbeError, run_probe
from editz.proc import run_passthrough
from editz.project import AddReport, Project, ProjectError, add_sources, create_project, load_project, relink as relink_sources
from editz.proxy import ProxyError, proxy_is_stale, run_proxy
from editz.raster import RasterError
from editz.runtime import RuntimeUnavailable, build_build_cmd, build_builder_start_cmd, build_cleanup_cmds, build_run_cmd, parse_mount
from editz.status import stage
from editz.stitch import ColorParams, StitchError, StitchJob, parse_jobs, run_stitch_jobs
from editz.telemetry import TelemetryError, run_telemetry
from editz.textpreview import TextError, TextSpec, text_preview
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


def _analyser(cfg: Config):
    """beats_for bound to [music] beat_backend, for the music library functions that take an analyser."""
    return functools.partial(beats_for, backend=cfg.music.beat_backend)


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
    vendor: Annotated[
        Path | None,
        typer.Option(
            "--vendor",
            help="Directory with the Insta360 SDK files (mediasdk.deb, metadatasdk/, mediasdk-dev/include/). "
            "Default: [paths] vendor_dir, else container/vendor in a checkout.",
        ),
    ] = None,
    fx: Annotated[
        bool, typer.Option("--fx", help="Build the Tier 2 sandbox image (editz-fx, native arch) instead of the SDK image.")
    ] = False,
) -> None:
    """Build the amd64 SDK image from container/Containerfile (or, with --fx, the native editz-fx sandbox image)."""
    cfg, _ = _load_config()
    if fx:
        _build_fx_image(cfg)
    checkout_dir = config_mod.REPO_ROOT / "container"
    vendor = vendor or cfg.paths.vendor_dir
    if vendor is not None:
        vendor = vendor.expanduser().resolve()
    with ExitStack() as stack:
        if (checkout_dir / "Containerfile").exists() and (vendor is None or vendor == (checkout_dir / "vendor").resolve()):
            container_dir = checkout_dir
        else:
            bundled = bundled_container_dir()
            source = checkout_dir if (checkout_dir / "Containerfile").exists() else bundled
            if not (source / "Containerfile").exists():
                typer.echo(f"Containerfile not found in {checkout_dir} or the installed package", err=True)
                raise typer.Exit(1)
            vendor = vendor or Path("container/vendor").resolve()
            missing = [p for p in VENDOR_REQUIRED if not (vendor / p).exists()]
            if missing:
                typer.echo(
                    f"SDK vendor directory is incomplete: {vendor} lacks {', '.join(missing)}.\n"
                    "Extract the Insta360 SDK with scripts/vendor-sdks.sh (a source checkout), then pass the result "
                    "with `editz build-image --vendor <dir>` or set [paths] vendor_dir in config.toml.",
                    err=True,
                )
                raise typer.Exit(1)
            container_dir = stack.enter_context(_staged_context(source, vendor))
        _build_image(cfg, container_dir, keep_builder)


def _build_fx_image(cfg: Config) -> None:
    """editz-fx from container/fx (a checkout) or the packaged copy. The shared builder and other images are left
    alone: the image is small, and other builds may be using the builder."""
    from editz.tier2.sandbox import (FxProfile, build_fx_build_cmd, fx_context_dir, fx_runtime, image_digest,
                                     tier2_status)
    context = fx_context_dir()
    if context is None:
        raise _fail("container/fx/Containerfile not found in the checkout or the installed package")
    try:
        cli = fx_runtime(cfg.fx)
    except RuntimeUnavailable as e:
        raise _fail(e.message) from e
    if cli == "container":
        profile = FxProfile.from_config(cfg.fx)
        start = ["container", "builder", "start", "--cpus", str(max(profile.cpus, 2)), "--memory", "4g"]
        typer.echo(" ".join(start))
        if run_passthrough(start) != 0:
            typer.echo("note: the builder is already running (or could not start); continuing", err=True)
    cmd = build_fx_build_cmd(cli, cfg.fx.image, context)
    typer.echo(" ".join(cmd))
    code = run_passthrough(cmd)
    if code != 0:
        raise _fail("the editz-fx build failed", code)
    digest = image_digest(cli, cfg.fx.image)
    typer.echo(f"built {cfg.fx.image} ({digest or 'digest unknown'})")
    status = tier2_status(cfg.fx, refresh=True, require_enabled=False)
    typer.echo(f"sandbox selftest: {'passed' if status.available else status.reason}")
    raise typer.Exit(0 if status.available else 1)


def _staged_context(source: Path, vendor: Path):
    """A temporary build context: the packaged container files plus the user's vendor dir (hardlinked when possible)."""
    @contextmanager
    def ctx() -> Iterator[Path]:
        with tempfile.TemporaryDirectory(prefix="editz-build-") as tmp:
            dest = Path(tmp) / "container"
            shutil.copytree(source, dest, ignore=shutil.ignore_patterns("vendor", "out"))
            def link_or_copy(src, dst):
                try:
                    os.link(src, dst)
                except OSError:
                    shutil.copy2(src, dst)
            shutil.copytree(vendor, dest / "vendor", copy_function=link_or_copy, symlinks=True)
            yield dest
    return ctx()


def _build_image(cfg: Config, container_dir: Path, keep_builder: bool) -> None:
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
    """Check the runtime, Rosetta, SDK image, ffmpeg, software GL, beat analysis, the vision extra and the Tier 2
    sandbox (editz-fx image digest and selftest)."""
    cfg, path = _load_config()
    typer.echo(f"config: {path}" if path else "config: defaults (no config.toml found)")
    checks = (run_checks(cfg.sdk) + analysis_checks(models_root(cfg) / cfg.track.model, run=default_runner)
              + text_checks(cfg) + fx_checks(cfg.fx))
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
            result, probed = run_probe(project, cfg.sdk, force=force, overrides={k: v.layout for k, v in cfg.sources.items()})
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
        typer.echo(f"{mark} {p.id}: {p.kind} {p.size_label()} {p.fps:g} fps {p.duration_ms / 1000:g} s "
                   f"({p.frame_count} frames{'' if p.layout == 'raw' else ', layout ' + p.layout})")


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

    progress = _progress("stitch")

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
        if r.get("stitcher") == "ffmpeg-v360":
            warn += "  (pre-stitched by camera/app: ffmpeg v360, no FlowState)"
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
    last: dict[str, int] = {}
    tty = sys.stderr.isatty()

    def show(item: str, pct: int) -> None:
        if not tty:  # a log, not a terminal: one line per 10 %
            if pct < 100 and pct // 10 <= last.get(item, -1):
                return
            last[item] = pct // 10
            typer.echo(f"{label} {item}: {pct:3d}%", err=True)
            return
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
def heading(project_name: ProjectArg, force: ForceOpt = False) -> None:
    """Measure where the bike points in each pre-stitched source, every half second -> heading/<id>/heading.json."""
    from editz.heading import measure

    _, project = _project(project_name)
    try:
        for source in project.manifest.sources:
            h = measure(project, source.id, force)
            if h is None:
                typer.echo(f"{source.id}: not measured (only pre-stitched video sources have a stitched space to "
                           "sample)")
                continue
            conf = sorted(h.confidence)[len(h.confidence) // 2]
            typer.echo(f"{source.id}: {'ok' if h.ok else 'unreliable'} ({h.method}, median match {conf:.2f}); "
                       f"forward at start {h.forward[0]:.0f}, {len(h.times)} samples")
            for note in h.notes:
                typer.echo(f"  ! {source.id}: {note}", err=True)
    except (ProjectError, FFmpegError, OSError) as e:
        raise _fail(str(e)) from e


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
        catalog, report = scan(music, _analyser(cfg))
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
                                       max_bytes=cfg.music.max_download_mb * 1024 * 1024, analyse=_analyser(cfg))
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
                          platforms=split(platforms), analyse=_analyser(cfg))
    except (BeatsError, MusicError) as e:
        raise _fail(str(e)) from e
    typer.echo(f"+ {_track_line(track)}")


@app.command()
def beats(track: Annotated[str, typer.Argument(help="Catalogue id, path under music/, or any audio file.")]) -> None:
    """Print a track's beat grid, downbeats, phrases, drops and energy curve as JSON (cached; agent tool)."""
    cfg, _ = _load_config()
    music = music_root(cfg)
    try:
        info = beats_for(resolve_track(music, track), cache_dir(music), backend=cfg.music.beat_backend)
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


# ---- Looks and the LUT library (Plan 2c) -------------------------------------------------------------------

def _read_model(path: Path, model, what: str, overrides: dict | None = None):
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as e:
        raise _fail(f"cannot read {what} {path}: {e}") from e
    if isinstance(data, dict) and overrides:
        data = {**data, **{k: v for k, v in overrides.items() if v is not None}}
    try:
        return model.model_validate(data)
    except ValidationError as e:
        err = e.errors()[0]
        raise _fail(f"invalid {what} {path}: {'.'.join(str(x) for x in err['loc'])}: {err['msg']}") from e


def _has_name(path: Path) -> bool:
    try:
        return isinstance(data := json.loads(path.read_text()), dict) and "name" in data
    except (OSError, ValueError):
        return True  # let _read_model report the problem


@contextmanager
def _applied_look(
    cfg: Config, name: str | None, look_file: Path | None, seed: int | None
) -> Iterator[AppliedLook | None]:
    """A library look by name, or an unsaved look file baked to a temporary .cube (deleted afterwards)."""
    if name and look_file:
        raise _fail("give --look or --look-file, not both")
    if name:
        try:
            entry = load_entry(luts_root(cfg), name)
            cube = cube_path(luts_root(cfg), name)
        except LibraryError as e:
            raise _fail(str(e)) from e
        yield AppliedLook(name, cube, entry.look.finish, look_seed(name) if seed is None else seed)
        return
    if look_file:
        look = _read_model(look_file, Look, "look file", None if _has_name(look_file) else {"name": "preview"})
        with tempfile.TemporaryDirectory(prefix="editz-look-") as tmp:
            cube = Path(tmp) / "look.cube"
            try:
                cube.write_text(cube_text(bake_table(colour_filter(look.colour)), look.name))
            except RasterError as e:
                raise _fail(str(e)) from e
            yield AppliedLook(look.name, cube, look.finish, look_seed(look.name) if seed is None else seed)
        return
    yield None


@app.command("bake-lut")
def bake_lut(
    look_file: Annotated[Path, typer.Argument(help="Look JSON (colour, finish, tags...).")],
    name: Annotated[str | None, typer.Option("--name", help="Library name (slug); overrides the file's name.")] = None,
    tag: Annotated[list[str] | None, typer.Option("--tag", help="Tag (repeatable); replaces the file's tags.")] = None,
    project_name: Annotated[str | None, typer.Option("--project", help="Source project (recorded).")] = None,
    reel: Annotated[int | None, typer.Option("--reel", help="Source reel, recorded in the entry.")] = None,
    replace: Annotated[bool, typer.Option("--replace", help="Overwrite an existing look of the same name.")] = False,
    no_dedupe: Annotated[bool, typer.Option("--no-dedupe", help="Save even if a near-identical look exists.")] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Print the result as JSON.")] = False,
) -> None:
    """Bake a look's colour params to a 33^3 .cube and save it to the LUT library (luts/)."""
    cfg, _ = _load_config()
    overrides: dict = {"name": name, "tags": tag or None}
    if project_name or reel is not None:
        overrides["source"] = {"project": project_name, "reel": reel}
    look = _read_model(look_file, Look, "look file", overrides)
    root = luts_root(cfg)
    try:
        result = bake_look(root, look, cfg.looks.dedupe_threshold, dedupe=not no_dedupe, replace=replace)
    except (LibraryError, RasterError) as e:
        raise _fail(str(e)) from e
    entry = result.entry
    cube, _, thumb = entry_paths(root, entry.look.name)
    if not result.reused:
        try:
            thumbnail(AppliedLook(entry.look.name, cube, entry.look.finish, look_seed(entry.look.name)), thumb,
                      cfg.looks.reference_still)
        except RasterError as e:  # a missing thumbnail must not fail a good bake
            typer.echo(f"  ! thumbnail failed: {e}", err=True)
    if as_json:
        typer.echo(json.dumps({"name": entry.look.name, "reused": result.reused, "distance": result.distance,
                               "cube": str(cube), "thumbnail": str(thumb) if thumb.exists() else None}))
    elif result.reused:
        typer.echo(f"reused {entry.look.name} (near-duplicate of {look.name}, "
                   f"distance {result.distance:.2f}): {cube}")
    else:
        typer.echo(f"baked {entry.look.name}: {cube}")


looks_app = typer.Typer(invoke_without_command=True, no_args_is_help=False, add_completion=False)
app.add_typer(looks_app, name="looks", help="List the LUT library; `looks thumb <name>` renders a thumbnail.")


@looks_app.callback()
def looks_list(
    ctx: typer.Context,
    as_json: Annotated[bool, typer.Option("--json", help="Print the library as JSON.")] = False,
) -> None:
    """List the LUT library: name, tags, created, thumbnail."""
    if ctx.invoked_subcommand is not None:
        return
    cfg, _ = _load_config()
    root = luts_root(cfg)
    listing = list_entries(root)
    rows = []
    for e in listing.entries:
        _, _, thumb = entry_paths(root, e.look.name)
        rows.append({"name": e.look.name, "tags": e.look.tags,
                     "created_at": e.look.created_at.isoformat() if e.look.created_at else None,
                     "thumbnail": str(thumb) if thumb.exists() else None,
                     "grain": e.look.finish.grain, "vignette": e.look.finish.vignette})
    if as_json:
        typer.echo(json.dumps({"library": str(root), "looks": rows, "broken": listing.broken}))
    else:
        if not rows:
            typer.echo(f"no looks in {root}")
        for r in rows:
            created = (r["created_at"] or "-")[:10]
            typer.echo(f"{r['name']:<24} {created}  [{', '.join(r['tags'])}]  {r['thumbnail'] or '(no thumbnail)'}")
    for b in listing.broken:
        typer.echo(f"  ! {b}", err=True)


@looks_app.command("thumb")
def looks_thumb(
    name: Annotated[str, typer.Argument(help="Library look name.")],
    reference: Annotated[Path | None, typer.Option("--reference", help="Still to render on.")] = None,
) -> None:
    """(Re)render a look's thumbnail on a reference still -> luts/<name>.thumb.png."""
    cfg, _ = _load_config()
    root = luts_root(cfg)
    with _applied_look(cfg, name, None, None) as look:
        _, _, thumb = entry_paths(root, name)
        try:
            thumbnail(look, thumb, reference or cfg.looks.reference_still)
        except RasterError as e:
            raise _fail(str(e)) from e
    typer.echo(str(thumb))


def _parse_view(text: str | None) -> tuple[float, float, float] | None:
    if text is None:
        return None
    try:
        yaw, pitch, fov = (float(v) for v in text.split(","))
    except ValueError as e:
        raise typer.BadParameter("--view is yaw,pitch,fov in degrees, e.g. 30,-10,90") from e
    if not 10 <= fov <= 170:
        raise typer.BadParameter("--view fov must be within 10..170 degrees")
    return yaw, pitch, fov


def _parse_size(text: str | None) -> tuple[int, int] | None:
    if text is None:
        return None
    m = re.fullmatch(r"(\d+)x(\d+)", text)
    if not m or not (16 <= int(m[1]) <= 8192 and 16 <= int(m[2]) <= 8192):
        raise typer.BadParameter("--size looks like 1080x1920")
    return int(m[1]), int(m[2])


LookOpt = Annotated[str | None, typer.Option("--look", help="Library look name.")]
LookFileOpt = Annotated[Path | None, typer.Option("--look-file", help="Unsaved look JSON (baked on the fly).")]
SeedOpt = Annotated[int | None, typer.Option("--seed", help="Grain seed (default: derived from the look name).")]


@app.command("grade-preview")
def grade_preview_cmd(
    image: Annotated[Path | None, typer.Argument(help="Any still (or video: first frame).")] = None,
    out: Annotated[Path, typer.Option("--out", help="PNG to write.")] = Path("grade-preview.png"),
    project_name: Annotated[str | None, typer.Option("--project", help="Project for --stitched.")] = None,
    stitched: Annotated[str | None, typer.Option("--stitched", help="stitched/<key> entry to use.")] = None,
    frame: Annotated[int | None, typer.Option("--frame", help="Source frame index in that entry.")] = None,
    at: Annotated[float | None, typer.Option("--at", help="Seconds into an imported clip / video.")] = None,
    base: Annotated[Path | None, typer.Option("--base", help="MediaSDK ColorParams JSON (approximated).")] = None,
    look: LookOpt = None,
    look_file: LookFileOpt = None,
    view: Annotated[str | None, typer.Option("--view", help="yaw,pitch,fov flat view of an equirect still.")] = None,
    size: Annotated[str | None, typer.Option("--size", help="Output WxH (default: the still's size; 1080x1920 "
                                                            "with --view).")] = None,
    seed: SeedOpt = None,
) -> None:
    """Render a still with base colour (approximated) and/or a look -> PNG; prints a JSON report (agent tool)."""
    cfg, _ = _load_config()
    seek = at
    if stitched:
        if image is not None or not project_name:
            raise _fail("--stitched needs --project and no IMAGE argument")
        _, project = _project(project_name)
        try:
            image, seek = stitched_still(project, stitched, frame, at)
        except (GradeError, ProjectError) as e:
            raise _fail(str(e)) from e
    elif image is None:
        raise _fail("give an IMAGE or --project P --stitched KEY")
    base_params = _read_model(base, ColorParams, "base colour file") if base else None
    with _applied_look(cfg, look, look_file, seed) as applied:
        try:
            report = grade_preview(image, out, base=base_params, look=applied, view=_parse_view(view),
                                   size=_parse_size(size), seek=seek)
        except RasterError as e:
            raise _fail(str(e)) from e
    typer.echo(json.dumps(report))


@app.command("grade")
def grade_cmd(
    src: Annotated[Path, typer.Argument(help="Video, image, or folder of frames (e.g. stitched/<key>).")],
    out: Annotated[Path, typer.Option("--out", help=".mp4/.mov (or an image for an image input).")],
    look: LookOpt = None,
    look_file: LookFileOpt = None,
    seed: SeedOpt = None,
    fps: Annotated[float, typer.Option("--fps", help="Frame rate for a folder of frames.")] = 30.0,
) -> None:
    """Apply a look (LUT + grain + vignette) to a video, image or frame sequence."""
    cfg, _ = _load_config()
    if not look and not look_file:
        raise _fail("give --look NAME or --look-file FILE")
    with _applied_look(cfg, look, look_file, seed) as applied:
        try:
            report = grade(src, out, applied, fps=fps)
        except (GradeError, RasterError) as e:
            raise _fail(str(e)) from e
    typer.echo(json.dumps(report))


# ---- Fonts and text previews (Plan 2c) ---------------------------------------------------------------------

fonts_app = typer.Typer(no_args_is_help=True, add_completion=False)
app.add_typer(fonts_app, name="fonts", help="The font library: sync the curated OFL set, add your own, list.")


def _split_csv(values: list[str] | None) -> list[str]:
    return [v.strip() for item in values or [] for v in item.split(",") if v.strip()]


@fonts_app.command("sync")
def fonts_sync(force: Annotated[bool, typer.Option("--force", help="Re-download even if installed.")] = False) -> None:
    """Download the curated Google Fonts set (pinned commit, sha256-checked) into fonts/."""
    cfg, _ = _load_config()
    root = fonts_root(cfg)
    try:
        report = sync_fonts(root, force=force)
    except FontError as e:
        raise _fail(str(e)) from e
    for fid in report.installed:
        typer.echo(f"  + {fid}")
    typer.echo(f"{root}: {len(report.installed)} installed, {len(report.unchanged)} already up to date "
               f"(google/fonts @ {GOOGLE_FONTS_COMMIT[:12]})")


@fonts_app.command("add")
def fonts_add(
    file: Annotated[Path, typer.Argument(help="A .ttf or .otf file.")],
    tags: Annotated[list[str] | None, typer.Option("--tags", help="Moods, comma-separated: bold, energetic, "
                                                   "elegant, calm, playful, adventurous, minimal.")] = None,
    role: Annotated[list[str] | None, typer.Option("--role", help="display and/or body (repeatable).")] = None,
    family: Annotated[str | None, typer.Option("--family", help="Family name (default: from the font).")] = None,
) -> None:
    """Add your own font to fonts/fonts.json (licence recorded as user-supplied)."""
    cfg, _ = _load_config()
    try:
        fam = add_font(fonts_root(cfg), file, _split_csv(tags), _split_csv(role), family)
    except FontError as e:
        raise _fail(str(e)) from e
    typer.echo(f"added {fam.family} ({fam.id}): {len(fam.files)} file(s), tags [{', '.join(fam.tags)}], "
               f"roles [{', '.join(fam.roles)}]")


@fonts_app.command("list")
def fonts_list(as_json: Annotated[bool, typer.Option("--json", help="Print the catalog as JSON.")] = False) -> None:
    """List the font catalog."""
    cfg, _ = _load_config()
    try:
        catalog = load_font_catalog(fonts_root(cfg))
    except FontError as e:
        raise _fail(str(e)) from e
    if as_json:
        typer.echo(json.dumps(catalog.model_dump(mode="json")))
        return
    if not catalog.families:
        typer.echo("no fonts yet: run `editz fonts sync`")
    for fam in catalog.families:
        weights = ",".join(str(f.weight) for f in fam.files)
        typer.echo(f"{fam.family:<20} {'/'.join(fam.roles):<13} [{', '.join(fam.tags)}]  {weights}  {fam.license}")


def _parse_position(text: str) -> str | tuple[float, float]:
    if text in ("top", "middle", "bottom"):
        return text
    try:
        x, y = (float(v) for v in text.split(","))
    except ValueError as e:
        raise typer.BadParameter(f"position is top, middle, bottom or x,y fractions (got {text!r})") from e
    if not (0 <= x <= 1 and 0 <= y <= 1):
        raise typer.BadParameter("x,y positions are fractions of the frame (0..1)")
    return x, y


@app.command("text-preview")
def text_preview_cmd(
    still: Annotated[Path, typer.Argument(help="Still image (any size: it is scaled to cover --size).")],
    font: Annotated[str, typer.Option("--font", help='"<display>[,<body>]" font families.')],
    out: Annotated[Path, typer.Option("--out", help="PNG to write.")] = Path("text-preview.png"),
    hook: Annotated[str | None, typer.Option("--hook", help="Hook text (display font).")] = None,
    caption: Annotated[str | None, typer.Option("--caption", help="Caption text (body font).")] = None,
    cta: Annotated[str | None, typer.Option("--cta", help="Call-to-action text (display font).")] = None,
    style: Annotated[Literal["auto", "outline", "shadow", "box"],
                     typer.Option("--style", help="auto adds a box only when contrast is too low.")] = "auto",
    hook_size: Annotated[int | None, typer.Option("--hook-size", help="px (min 72 at 1080 short side).")] = None,
    caption_size: Annotated[int | None, typer.Option("--caption-size", help="px (min 48 at 1080 short side).")] = None,
    hook_position: Annotated[str, typer.Option("--hook-position", help="top|middle|bottom|x,y")] = "middle",
    caption_position: Annotated[str, typer.Option("--caption-position", help="top|middle|bottom|x,y")] = "bottom",
    cta_position: Annotated[str, typer.Option("--cta-position", help="top|middle|bottom|x,y")] = "0.5,0.65",
    align: Annotated[Literal["left", "center", "right"], typer.Option("--align")] = "center",
    uppercase_hook: Annotated[bool, typer.Option("--uppercase-hook", help="Upper-case the hook.")] = False,
    platforms: Annotated[str | None, typer.Option("--platforms", help="Comma list (default: all).")] = None,
    platform: Annotated[str | None, typer.Option("--platform", help="Use only this platform's zone.")] = None,
    show_safe_zone: Annotated[bool, typer.Option("--show-safe-zone", help="Tint the unsafe margins.")] = False,
    aspect: Annotated[str | None, typer.Option("--aspect", help="Output format, e.g. 16:9 (default: [output] "
                                                                "default_aspect): its size and safe zones.")] = None,
    size: Annotated[str | None, typer.Option("--size", help="Frame WxH (default: the format's size).")] = None,
    ass_out: Annotated[Path | None, typer.Option("--ass-out", help="Also save the .ass file here.")] = None,
    no_render: Annotated[bool, typer.Option("--no-render", help="Layout + contrast + .ass only (no libass).")] = False,
) -> None:
    """Render hook/caption/CTA text on a still with a font pair (ASS via libass, as compose does); JSON report."""
    cfg, _ = _load_config()
    try:
        fmt = check_aspect(aspect) if aspect else cfg.output.default_aspect
    except AspectError as e:
        raise typer.BadParameter(str(e)) from e
    try:
        names = select_outputs(cfg, [fmt], platforms, platform)[fmt]
        zone = safe_zone_for(cfg, names, fmt)
        catalog = load_font_catalog(fonts_root(cfg))
        display_name, _, body_name = font.partition(",")
        display = find_family(catalog, display_name)
        body = find_family(catalog, body_name) if body_name.strip() else display
    except (PlatformError, FontError) as e:
        raise _fail(str(e)) from e
    specs = []
    if hook:
        specs.append(TextSpec("hook", hook.upper() if uppercase_hook else hook, display, hook_size,
                              _parse_position(hook_position), align, style))
    if caption:
        specs.append(TextSpec("caption", caption, body, caption_size, _parse_position(caption_position), align,
                              style))
    if cta:
        specs.append(TextSpec("cta", cta, display, None, _parse_position(cta_position), align, style))
    try:
        report = text_preview(still, out, specs, cfg, fonts_root(cfg), zone, names,
                              size=_parse_size(size) or cfg.output.size(fmt), show_safe_zone=show_safe_zone,
                              ass_out=ass_out, render=not no_render, aspect=fmt)
    except (TextError, FontError, RasterError) as e:
        raise _fail(str(e)) from e
    typer.echo(json.dumps(report))


from editz import cli_reel  # noqa: E402,F401  (registers schema, reframe, compose, export)

from editz import cli_agents  # noqa: E402,F401  (registers run and agents)

from editz import cli_graphics  # noqa: E402,F401  (registers graphics)
from editz import cli_library  # noqa: E402,F401  (registers generative assets)


def main() -> None:
    """Console-script entry point: turns a missing container runtime into one clean line instead of a traceback."""
    try:
        app()
    except RuntimeUnavailable as e:
        typer.echo(f"editz: {e.message}", err=True)
        raise SystemExit(1) from None
