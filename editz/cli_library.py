"""Verified local generative asset library commands."""
from datetime import date
import difflib
import json
from pathlib import Path
import shutil
import tempfile
from typing import Annotated
import webbrowser

import typer

from editz.assetlib.review_page import summary, used_by, write_review
from editz.assetlib.store import Library
from editz.cli import _fail, _load_config, _project, app
from editz.config import graphics_root, library_root, luts_root, projects_root
from editz.project import ProjectError, load_project

library_app = typer.Typer(no_args_is_help=True, add_completion=False)
app.add_typer(library_app, name="library", help="Reusable assets: inspect, preview and review.")
ProjectOpt = Annotated[str | None, typer.Option("--project", help="Use this project's library overlay.")]
JsonOpt = Annotated[bool, typer.Option("--json", help="Machine-readable output.")]
NoteOpt = Annotated[str, typer.Option("--note", help="Reason recorded in the review audit.")]


def _library(project=None):
    cfg, _ = _load_config()
    try:
        overlay = load_project(projects_root(cfg), project).root / "library" if project else None
    except ProjectError as exc:
        raise ValueError(str(exc)) from exc
    library = Library(library_root(cfg), overlay=overlay, max_bytes=cfg.library.max_bytes)
    if cfg.fx.enabled:  # Tier 2 assets are offered (and previewable) only with a working sandbox
        from editz.tier2 import sandbox
        library.tier2_available = sandbox.tier2_status(cfg.fx).available
    return cfg, library


def _roots(cfg):
    root = projects_root(cfg)
    if not root.exists():
        return []
    return sorted(p for p in root.iterdir() if p.is_dir() and not p.is_symlink())


def _echo(data):
    typer.echo(json.dumps(data, indent=2, ensure_ascii=False, default=str))


@library_app.command("list")
def list_assets(kind: Annotated[str | None, typer.Option("--kind")] = None,
                status: Annotated[str | None, typer.Option("--status")] = None,
                tag: Annotated[list[str] | None, typer.Option("--tag")] = None,
                mood: Annotated[list[str] | None, typer.Option("--mood")] = None,
                since: Annotated[str | None, typer.Option("--since", help="Created on or after ISO date.")] = None,
                project: ProjectOpt = None, as_json: JsonOpt = False):
    try:
        _, lib = _library(project)
        after = date.fromisoformat(since) if since else None
        assets = [a for a in lib.list(kind=kind, status=status)
                  if set(tag or []) <= set(a.manifest.tags) and set(mood or []) <= set(a.manifest.moods)
                  and (after is None or a.manifest.created.date() >= after)]
        if as_json:
            _echo([summary(a) for a in assets])
        else:
            for a in assets:
                typer.echo(f"{a.ref}  [{a.manifest.kind} · {a.status}]  {a.manifest.title}")
            if not assets:
                typer.echo("No matching assets.")
    except (ValueError, OSError) as exc:
        raise _fail(str(exc)) from exc


@library_app.command("show")
def show(ref: str, project: ProjectOpt = None, as_json: JsonOpt = False):
    try:
        cfg, lib = _library(project)
        asset = lib.inspect(ref)
        _echo({**summary(asset, used_by(_roots(cfg))), "manifest": asset.manifest.model_dump(mode="json"),
               "validation": asset.validation})
    except (ValueError, OSError) as exc:
        raise _fail(str(exc)) from exc


def _review(ref, action, project, note="", all_versions=False):
    try:
        _, lib = _library(project)
        asset = lib.review(ref, action, note=note, all_versions=all_versions)
        typer.echo(f"{asset.ref}: {asset.status}")
    except (ValueError, OSError) as exc:
        raise _fail(str(exc)) from exc


@library_app.command("fav")
def fav(ref: str, project: ProjectOpt = None, note: NoteOpt = ""):
    _review(ref, "fav", project, note)


@library_app.command("keep")
def keep(ref: str, project: ProjectOpt = None, note: NoteOpt = ""):
    _review(ref, "keep", project, note)


@library_app.command("reject")
def reject(ref: str, project: ProjectOpt = None, note: NoteOpt = "",
           all_versions: Annotated[bool, typer.Option("--all-versions")] = False):
    _review(ref, "reject", project, note, all_versions)


@library_app.command("rm")
def remove(ref: str, project: ProjectOpt = None, note: NoteOpt = ""):
    _review(ref, "rm", project, note)


@library_app.command("restore")
def restore(ref: str, project: ProjectOpt = None, note: NoteOpt = ""):
    _review(ref, "restore", project, note)


@library_app.command("diff")
def diff(left: str, right: str, project: ProjectOpt = None):
    try:
        _, lib = _library(project)
        a, b = lib.inspect(left), lib.inspect(right)
        def lines(asset):
            return json.dumps({"manifest": asset.manifest.model_dump(mode="json"),
                               "payload": {name: data.decode("utf-8", errors="replace")
                                           for name, data in asset.payload().items()}},
                              sort_keys=True, indent=2).splitlines(keepends=True)
        typer.echo("".join(difflib.unified_diff(lines(a), lines(b), fromfile=a.ref, tofile=b.ref)))
    except (ValueError, OSError) as exc:
        raise _fail(str(exc)) from exc


@library_app.command("review")
def review(project: ProjectOpt = None, open_page: Annotated[bool, typer.Option("--open")] = False):
    try:
        cfg, lib = _library(project)
        page = write_review(lib, _roots(cfg), project=project)
        if open_page:
            webbrowser.open(page.as_uri())
        typer.echo(str(page))
    except (ValueError, OSError) as exc:
        raise _fail(str(exc)) from exc


def _params(items):
    out = {}
    for item in items or []:
        name, sep, value = item.partition("=")
        if not sep or not name:
            raise ValueError("--params requires name=value")
        if name in out:
            raise ValueError(f"duplicate parameter {name}")
        try:
            out[name] = json.loads(value)
        except json.JSONDecodeError:
            out[name] = value
    return out


@library_app.command("preview")
def preview(ref: str, project: ProjectOpt = None,
            params: Annotated[list[str] | None, typer.Option("--params", "--param")] = None,
            on: Annotated[list[Path] | None, typer.Option("--on", help="Source clip; twice for transitions.")] = None,
            bpm: Annotated[float, typer.Option("--bpm", min=20, max=300, help="Tempo for beat-length sounds.")] = 120.0,
            out: Annotated[Path | None, typer.Option("-o", "--out")] = None):
    """Render an asset on the reference media: .mp4 or .png (contact sheet); a sound: .wav or .png (waveform)."""
    from editz.assetlib.builtins import get_or_seed
    from editz.fx.render import preview_asset
    try:
        cfg, lib = _library(project)
        asset = get_or_seed(lib, ref)
        if on and len(on) > 2:
            raise ValueError("--on accepts one clip, or two for a transition")
        sound = asset.manifest.kind == "sound"
        with tempfile.TemporaryDirectory(prefix="editz-asset-preview-") as temp:
            if sound:
                from editz.fx.sound import preview_sound
                if on:
                    raise ValueError("a sound has no --on clip")
                result = preview_sound(asset.manifest, asset.payload(), Path(temp), params=_params(params), bpm=bpm)
                target = out or Path.cwd() / f"{asset.manifest.name}-preview.wav"
                if target.suffix.lower() not in (".wav", ".png"):
                    raise ValueError("a sound preview is .wav or .png")
                source = result.waveform if target.suffix.lower() == ".png" else result.wav
            else:
                args = {"config": cfg, "params": _params(params)}
                if on:
                    args["on"] = on[0] if len(on) == 1 else tuple(on)
                result = preview_asset(asset.manifest, asset.payload(), Path(temp), **args)
                target = out or Path.cwd() / f"{asset.manifest.name}-preview.mp4"
                if target.suffix.lower() not in (".mp4", ".png"):
                    raise ValueError("preview output must be .mp4 or .png")
                source = result.sheet if target.suffix.lower() == ".png" else result.video
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        typer.echo(str(target))
        if sound:
            typer.echo(json.dumps(result.stats))
    except (ValueError, OSError, RuntimeError) as exc:
        raise _fail(str(exc)) from exc


@library_app.command("reindex")
def reindex(project: ProjectOpt = None):
    try:
        _, lib = _library(project)
        typer.echo(f"Indexed {lib.reindex()} assets.")
    except (ValueError, OSError) as exc:
        raise _fail(str(exc)) from exc


@library_app.command("gc")
def gc(project: ProjectOpt = None, apply: Annotated[bool, typer.Option("--apply", help="Remove eligible tombstones.")] = False,
       dry_run: Annotated[bool, typer.Option("--dry-run", help="List eligible objects without deleting them.")] = False):
    try:
        if apply and dry_run:
            raise ValueError("choose --apply or --dry-run")
        cfg, lib = _library(project)
        rows = lib.gc(_roots(cfg), dry_run=not apply)
        typer.echo("Garbage collection" if apply else "Garbage collection dry run")
        _echo(rows)
    except (ValueError, OSError) as exc:
        raise _fail(str(exc)) from exc


@library_app.command("calibrate")
def calibrate(project: ProjectOpt = None):
    from editz.fx.cost import calibrate as measure
    try:
        cfg, lib = _library(project)
        width, height = map(int, cfg.library.authoring.preview_size.split("x"))
        result = measure((lib.overlay or lib.root) / "calibration.json", width=width, height=height)
        _echo(result.model_dump(mode="json"))
    except (ValueError, OSError, RuntimeError) as exc:
        raise _fail(str(exc)) from exc


@library_app.command("migrate")
def migrate(project: ProjectOpt = None,
            runner: Annotated[str | None, typer.Option("--runner", help="Runner for visual asset review.")] = None):
    from editz.assetlib.migrate import migrate as import_legacy
    from editz.assetlib.builtins import NATIVE_NAMES, seed_macros
    from editz.agents.asset_review import review_asset
    from editz.agents.context import RunContext, RunOptions
    from editz.agents.interactive import AwaitingAgent, InteractiveRunner
    from editz.agents.select import RoutedRunner, make_runner, resolve
    from editz.agents.runner import AgentFailed
    from editz.fx.validation import validate_asset
    try:
        cfg, lib = _library(project)
        seeded = [lib.seed_builtin(name).ref for name in sorted(NATIVE_NAMES)] + seed_macros(lib)
        ctx = None

        def qa(manifest, preview, report):
            nonlocal ctx
            if ctx is None:
                from datetime import UTC, datetime
                from editz.project import Manifest, Project
                target = load_project(projects_root(cfg), project) if project else Project(
                    lib.root / ".migration", Manifest(name="library-migration", created_at=datetime.now(UTC)))
                names = resolve(cfg, runner)
                if names["qa"] == "interactive" and project is None:
                    raise ValueError("interactive migration requires --project so its review task can be resumed")
                resume = ["editz", "library", "migrate", *(["--project", project] if project else []),
                          *(["--runner", runner] if runner else [])]
                routed = RoutedRunner(names, lambda name: InteractiveRunner(target.root, resume)
                                      if name == "interactive" else make_runner(name, cfg, target.root))
                ctx = RunContext.create(target, cfg, RunOptions(auto=True, invent="off"), routed)
            return review_asset(ctx, manifest, preview, report, library=lib,
                                cache_dir=lib.root / ".migration" / "qa")

        result = import_legacy(lib, luts_dir=luts_root(cfg), graphics_dir=graphics_root(cfg), qa=qa,
                               workdir=lib.root / ".migration" / "validation",
                               validator=lambda m, p, w, **kw: validate_asset(m, p, w, config=cfg, **kw))
        _echo({"builtins": seeded, "aliases": result.aliases, "reused": result.reused, "broken": result.broken})
        if result.broken:
            raise typer.Exit(1)
    except AwaitingAgent as exc:
        typer.echo(f"Waiting for asset QA: {exc.pending['dir']}. Resume the same library migrate command.")
        raise typer.Exit(10) from exc
    except (ValueError, OSError, AgentFailed) as exc:
        raise _fail(str(exc)) from exc


@library_app.command("export")
def export_pack_cmd(out: Annotated[str, typer.Option("-o", "--out", help="The .editzpack file to write.")],
                    kind: Annotated[list[str] | None, typer.Option("--kind", help="Only this kind (repeatable).")] = None,
                    status: Annotated[str, typer.Option("--status", help="Comma list of statuses to export.")] =
                    "favourite,kept",
                    with_reviews: Annotated[bool, typer.Option("--with-reviews", help="Ship the review states.")] = False,
                    project: ProjectOpt = None, as_json: JsonOpt = False):
    """Write library assets into a .editzpack (no previews or validation: the importer re-renders)."""
    from editz.assetlib.packs import export_pack
    try:
        _, lib = _library(project)
        statuses = tuple(s.strip().replace("new", "unreviewed") for s in status.split(",") if s.strip())
        result = export_pack(lib, Path(out), kinds=kind, statuses=statuses, with_reviews=with_reviews)
        _echo(result) if as_json else typer.echo(f"wrote {result['path']}: {result['objects']} asset(s), "
                                                 f"sha256 {result['sha256']}")
    except (ValueError, OSError) as exc:
        raise _fail(str(exc)) from exc


@library_app.command("import")
def import_pack_cmd(pack: str,
                    dry_run: Annotated[bool, typer.Option("--dry-run", help="Check and validate; publish nothing.")] = False,
                    allow_tier2: Annotated[bool, typer.Option("--allow-tier2", help="Also import Tier 2 assets.")] = False,
                    allow_roles: Annotated[bool, typer.Option("--allow-roles", help="Also import dynamic roles.")] = False,
                    with_reviews: Annotated[bool, typer.Option("--with-reviews", help="Apply the pack's review states "
                                                               "(never favourite/kept to Tier 2 or roles).")] = False,
                    project: ProjectOpt = None, as_json: JsonOpt = False):
    """Import a .editzpack: guarded unzip, re-hash, re-validate and re-render locally; everything is new."""
    from editz.assetlib.packs import default_validator, import_pack
    try:
        cfg, lib = _library(project)
        result = import_pack(lib, Path(pack), validator=default_validator(cfg), allow_tier2=allow_tier2,
                             allow_roles=allow_roles, with_reviews=with_reviews, dry_run=dry_run)
    except (ValueError, OSError) as exc:
        raise _fail(str(exc)) from exc
    if as_json:
        _echo(result)
    else:
        for row in result["imported"]:
            typer.echo(f"{'would import' if dry_run else 'imported'} {row['kind']} {row['ref'] or row['name']}")
        for line in result["skipped"]:
            typer.echo(f"skipped {line}")
        for line in result["failed"]:
            typer.echo(f"failed {line}")
        for line in result.get("reviews", []):
            typer.echo(f"review {line}")
    if result["failed"]:
        raise typer.Exit(1)


@app.command("expand")
def expand(project_name: str, reel: Annotated[int, typer.Option("--reel", min=1)] = 1):
    """Resolve the authored plan and save immutable asset pins and provenance."""
    from editz.assetlib.expand import expand_project
    from editz.edit import EditError
    from editz.reel import reel_dir
    try:
        cfg, project = _project(project_name)
        expanded = expand_project(project, reel, cfg)
        # Legacy plans need no library lookup but still have a useful explicit expansion.
        from editz.fsutil import write_json
        write_json(reel_dir(project, reel) / "plan.expanded.json", expanded.plan.model_dump(mode="json"))
        write_json(reel_dir(project, reel) / "assets.lock.json", expanded.lock.model_dump(mode="json"))
        typer.echo(str(reel_dir(project, reel) / "plan.expanded.json"))
    except (ValueError, OSError, EditError) as exc:
        raise _fail(str(exc)) from exc
