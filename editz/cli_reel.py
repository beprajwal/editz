"""CLI for the edit (Plan 2d): `editz schema`, `editz reframe`, `editz compose`, `editz export`.

Registered on editz.cli's app (cli.py imports this module at its end), so the edit commands live apart from the
analysis ones. Each stage records status/<reel>/<stage>.status.json (Plan 2a) and prints one line per output.
Plan 5: each stage works on every output format of the plan (its `aspect` and `formats`), or on the ones
`--aspects 9:16,16:9` (or `--aspect 16:9`) names; lines are prefixed with the format when there are several.
"""
import json
from pathlib import Path
from typing import Annotated

import typer

from editz.aspects import AspectError, parse_aspects
from editz.cli import ForceOpt, ProjectArg, _fail, _project, app
from editz.compose import ComposeError, run_compose_all
from editz.edit import SCHEMAS, EditError, Point, schema
from editz.export import ExportError, run_export
from editz.project import ProjectError
from editz.reel import ReelError
from editz.reframe import ReframeError, run_reframe_all
from editz.status import stage

ReelOpt = Annotated[int, typer.Option("--reel", min=1, help="Reel number (reels/<n>/).")]
AspectsOpt = Annotated[str | None, typer.Option("--aspects", help="Comma list of output formats, e.g. 9:16,16:9 "
                                                "(default: every format of the plan).")]
AspectOpt = Annotated[str | None, typer.Option("--aspect", help="Just this output format, e.g. 16:9.")]
ERRORS = (ReelError, ReframeError, ComposeError, ExportError, EditError, ProjectError)


def parse_formats(aspects: str | None, aspect: str | None) -> list[str] | None:
    """--aspects a,b | --aspect a -> the formats to work on (None: every format of the plan)."""
    if aspects and aspect:
        raise typer.BadParameter("give --aspects or --aspect, not both")
    try:
        return parse_aspects(aspects or aspect) if (aspects or aspect) else None
    except AspectError as e:
        raise typer.BadParameter(str(e)) from e


def _tag(aspect: str, many: bool) -> str:
    return f"[{aspect}] " if many else ""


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
def reframe(project_name: ProjectArg, reel: ReelOpt = 1, aspects: AspectsOpt = None, aspect: AspectOpt = None,
            force: ForceOpt = False) -> None:
    """Stitched frames -> clips steered by camera.json, per output format -> reels/<n>/reframe[-<format>]/."""
    formats = parse_formats(aspects, aspect)
    cfg, project = _project(project_name)
    try:
        with stage(project.root, "reframe", reel=reel) as run:
            done = run_reframe_all(project, reel, cfg, formats, force=force)
            if all(c.reused for clips in done.values() for c in clips):
                run.skip("every clip is up to date")
    except ERRORS as e:
        raise _fail(str(e)) from e
    many = len(done) > 1
    for fmt, clips in done.items():
        for c in clips:
            how = "reused" if c.reused else (f"{c.commands} camera command(s)" if c.commands else "fixed view")
            typer.echo(f"{_tag(fmt, many)}{c.id}: {c.frames} frames @ {c.fps:g} fps ({how}) -> {c.file}")
        capped = sum(c.capped for c in clips)
        if capped:
            typer.echo(f"  ! {fmt}: the horizontal field of view hit the 120-degree cap in {capped} frame(s); "
                       "those frames show less height than the plan's own format", err=True)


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
    aspects: AspectsOpt = None,
    aspect: AspectOpt = None,
    force: ForceOpt = False,
) -> None:
    """Reframed clips + speed ramps + look + text + music -> reels/<n>/compose[-<format>]/.../draft.mp4."""
    mode = parse_captions(captions)
    formats = parse_formats(aspects, aspect)
    cfg, project = _project(project_name)
    try:
        with stage(project.root, "compose", reel=reel) as run:
            reports = run_compose_all(project, reel, cfg, formats, mode=mode, replace_text=replace_text,
                                      no_text=no_text, allow_off_beat=allow_off_beat, force=force)
            if all(r.get("cached") for r in reports.values()):
                run.skip("every draft is up to date")
    except ERRORS as e:
        raise _fail(str(e)) from e
    for fmt, report in reports.items():
        _compose_lines(report, cfg, _tag(fmt, len(reports) > 1))


def _compose_lines(report: dict, cfg, tag: str) -> None:
    beats = report["beats"]
    off = [c for c in beats["cuts"] if c["off_frames"] is None
           or abs(c["off_frames"]) > cfg.compose.beat_tolerance_frames]
    typer.echo(f"{tag}{len(report['clips'])} clip(s), {report['frames']} frames, {report['duration_s']:g} s @ "
               f"{report['fps']} fps; {len(beats['cuts'])} cut(s) " + ("on the beat" if not off else
               f"with {len(off)} off the beat") + f"; music {report['music']['draft_lufs']:g} LUFS")
    for c in report["captions"]:
        typer.echo(f"  {c['role']}: {c['text']!r} {c['mode']} at {c['x']:.2f},{c['y']:.2f} ({c['style']}"
                   f"{', reused' if c['reused'] else ''}{'' if c['inside_safe_zone'] else ', OUTSIDE the safe zone'})")
    for name, fits in report["fits"].items():
        if not fits:
            typer.echo(f"  ! longer than {name}'s cap", err=True)
    for lost in report.get("framing", []):
        typer.echo(f"  ! {report['aspect']}: clip {lost['clip']}: subject #{lost['track']} ({lost['label']}) is "
                   f"out of frame in {lost['frames']} of {lost['shown']} frames (give camera.json overrides)",
                   err=True)
    typer.echo(f"{tag}{'draft up to date' if report.get('cached') else 'draft'}: {report['draft']}")


@app.command()
def export(
    project_name: ProjectArg,
    reel: ReelOpt = 1,
    platforms: Annotated[str | None, typer.Option("--platforms", help="Comma list (default: the plan's, else "
                                                  "each format's own: reels,shorts,tiktok for 9:16, youtube for "
                                                  "16:9, feed for 4:5 and 1:1, master for the rest).")] = None,
    platform: Annotated[str | None, typer.Option("--platform", help="Just this platform.")] = None,
    aspects: AspectsOpt = None,
    aspect: AspectOpt = None,
    force: ForceOpt = False,
) -> None:
    """The drafts -> reels/<n>/final/.../<platform>[-<format>].mp4 + _silent twins + audio_cue.txt."""
    formats = parse_formats(aspects, aspect)
    cfg, project = _project(project_name)
    try:
        with stage(project.root, "export", reel=reel) as run:
            result = run_export(project, reel, cfg, platforms=platforms, platform=platform, force=force,
                                aspects=formats)
            if result.get("cached"):
                run.skip("exports are up to date")
    except ERRORS as e:
        raise _fail(str(e)) from e
    folder = Path(result["dir"])
    for name, entry in result["platforms"].items():
        lufs = entry["checks"]["file"]["loudness"]["got"]
        typer.echo(f"{name}: {folder / entry['file']} ({lufs:g} LUFS) + {entry['silent']}")
    typer.echo(f"audio cue: {folder / result['audio_cue']}")
