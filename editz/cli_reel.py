"""CLI for the edit (Plan 2d): `editz schema`, `editz reframe`, `editz compose`, `editz export`.

Registered on editz.cli's app (cli.py imports this module at its end), so the edit commands live apart from the
analysis ones. Each stage records status/<reel>/<stage>.status.json (Plan 2a) and prints one line per output.
"""
import json
from pathlib import Path
from typing import Annotated

import typer

from editz.cli import ForceOpt, ProjectArg, _fail, _project, app
from editz.compose import ComposeError, run_compose
from editz.edit import SCHEMAS, EditError, Point, schema
from editz.export import ExportError, run_export
from editz.project import ProjectError
from editz.reel import ReelError
from editz.reframe import ReframeError, run_reframe
from editz.status import stage

ReelOpt = Annotated[int, typer.Option("--reel", min=1, help="Reel number (reels/<n>/).")]
ERRORS = (ReelError, ReframeError, ComposeError, ExportError, EditError, ProjectError)


@app.command("schema")
def schema_cmd(
    name: Annotated[str, typer.Argument(help=f"One of: {', '.join(sorted(SCHEMAS))}.")],
    out: Annotated[Path | None, typer.Option("--out", help="Write to a file instead of stdout.")] = None,
) -> None:
    """Print the JSON Schema of plan.json or camera.json (what the agents must emit)."""
    try:
        text = json.dumps(schema(name), indent=2) + "\n"
    except EditError as e:
        raise _fail(str(e)) from e
    if out is None:
        typer.echo(text, nl=False)
    else:
        out.write_text(text)
        typer.echo(f"wrote {out}")


@app.command()
def reframe(project_name: ProjectArg, reel: ReelOpt = 1, force: ForceOpt = False) -> None:
    """Stitched frames -> 9:16 clips steered by camera.json -> reels/<n>/reframe/."""
    cfg, project = _project(project_name)
    try:
        with stage(project.root, "reframe", reel=reel) as run:
            clips = run_reframe(project, reel, cfg, force=force)
            if all(c.reused for c in clips):
                run.skip("every clip is up to date")
    except ERRORS as e:
        raise _fail(str(e)) from e
    for c in clips:
        how = "reused" if c.reused else (f"{c.commands} camera command(s)" if c.commands else "fixed view")
        typer.echo(f"{c.id}: {c.frames} frames @ {c.fps:g} fps ({how}) -> {c.file}")


def parse_captions(text: str | None) -> str | Point | None:
    """--captions auto|top|middle|bottom|<x>,<y>"""
    if text is None:
        return None
    if text in ("auto", "top", "middle", "bottom"):
        return text
    try:
        x, y = (float(v) for v in text.split(","))
        return Point.model_validate_json(json.dumps({"x": x, "y": y}))
    except ValueError as e:
        raise typer.BadParameter("use auto, top, middle, bottom or x,y fractions (e.g. 0.5,0.3)") from e


@app.command()
def compose(
    project_name: ProjectArg,
    reel: ReelOpt = 1,
    captions: Annotated[str | None, typer.Option("--captions", help="auto|top|middle|bottom|x,y for cues "
                                                 "without a position.")] = None,
    replace_text: Annotated[bool, typer.Option("--replace-text", help="Place auto cues again.")] = False,
    no_text: Annotated[bool, typer.Option("--no-text", help="A draft without text (no libass needed).")] = False,
    allow_off_beat: Annotated[bool, typer.Option("--allow-off-beat", help="Report off-beat cuts, don't fail.")] = False,
    force: ForceOpt = False,
) -> None:
    """Reframed clips + speed ramps + look + text + music -> reels/<n>/compose/.../draft.mp4."""
    mode = parse_captions(captions)
    cfg, project = _project(project_name)
    try:
        with stage(project.root, "compose", reel=reel) as run:
            report = run_compose(project, reel, cfg, mode=mode, replace_text=replace_text, no_text=no_text,
                                 allow_off_beat=allow_off_beat, force=force)
            if report.get("cached"):
                run.skip("draft is up to date")
    except ERRORS as e:
        raise _fail(str(e)) from e
    beats = report["beats"]
    off = [c for c in beats["cuts"] if c["off_frames"] is None
           or abs(c["off_frames"]) > cfg.compose.beat_tolerance_frames]
    typer.echo(f"{len(report['clips'])} clip(s), {report['frames']} frames, {report['duration_s']:g} s @ "
               f"{report['fps']} fps; {len(beats['cuts'])} cut(s) " + ("on the beat" if not off else
               f"with {len(off)} off the beat") + f"; music {report['music']['draft_lufs']:g} LUFS")
    for c in report["captions"]:
        typer.echo(f"  {c['role']}: {c['text']!r} {c['mode']} at {c['x']:.2f},{c['y']:.2f} ({c['style']}"
                   f"{', reused' if c['reused'] else ''}{'' if c['inside_safe_zone'] else ', OUTSIDE the safe zone'})")
    for name, fits in report["fits"].items():
        if not fits:
            typer.echo(f"  ! longer than {name}'s cap", err=True)
    typer.echo(f"{'draft up to date' if report.get('cached') else 'draft'}: {report['draft']}")


@app.command()
def export(
    project_name: ProjectArg,
    reel: ReelOpt = 1,
    platforms: Annotated[str | None, typer.Option("--platforms", help="Comma list (default: the plan's, else "
                                                  "reels,shorts,tiktok).")] = None,
    platform: Annotated[str | None, typer.Option("--platform", help="Just this platform.")] = None,
    force: ForceOpt = False,
) -> None:
    """The draft -> reels/<n>/final/.../<platform>.mp4 + <platform>_silent.mp4 + audio_cue.txt."""
    cfg, project = _project(project_name)
    try:
        with stage(project.root, "export", reel=reel) as run:
            result = run_export(project, reel, cfg, platforms=platforms, platform=platform, force=force)
            if result.get("cached"):
                run.skip("exports are up to date")
    except ERRORS as e:
        raise _fail(str(e)) from e
    folder = Path(result["dir"])
    for name, entry in result["platforms"].items():
        lufs = entry["checks"]["file"]["loudness"]["got"]
        typer.echo(f"{name}: {folder / entry['file']} ({lufs:g} LUFS) + {entry['silent']}")
    typer.echo(f"audio cue: {folder / result['audio_cue']}")
