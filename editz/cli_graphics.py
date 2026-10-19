"""CLI for graphics (#36): `editz graphics list` and `editz graphics preview <template>`. Registered on editz.cli's app."""
import json
import tempfile
from pathlib import Path
from typing import Annotated

import typer

from editz.aspects import DEFAULT_ASPECT, AspectError, check_aspect
from editz.cli import _fail, _load_config, app
from editz.config import fonts_root, graphics_root
from editz.edit import Graphic
from editz.graphics import GraphicsError, Telemetry, load_library, reel_fonts, render_graphic
from editz.grade import cover_filter
from editz.platforms import PlatformError, safe_rect, safe_zone_for, select_outputs
from editz.raster import RasterError, ffmpeg_argv, render_to, run_bytes

graphics_app = typer.Typer(no_args_is_help=True, add_completion=False)
app.add_typer(graphics_app, name="graphics", help="Graphic templates (SVG): list them, preview one on a frame.")
BACKDROP = "gradients=s={w}x{h}:c0=0x1e293b:c1=0x475569:x0=0:y0=0:x1={w}:y1={h}:speed=0.00001"


@graphics_app.command("list")
def graphics_list(as_json: Annotated[bool, typer.Option("--json", help="Machine-readable output.")] = False) -> None:
    """The built-in templates and yours ([paths] graphics_dir), with their params."""
    cfg, _ = _load_config()
    lib = load_library(graphics_root(cfg))
    if as_json:
        typer.echo(json.dumps({"templates": [t.summary() for t in lib.templates.values()], "broken": lib.broken},
                              indent=2))
        return
    for t in lib.templates.values():
        params = ", ".join(f"{k}={p.default if p.default not in (None, '') else '<' + p.type + '>'}"
                           for k, p in t.spec.params.items())
        typer.echo(f"{t.name:<14} [{t.origin}] {t.spec.description}\n{'':<15}params: {params}")
    for b in lib.broken:
        typer.echo(f"skipped: {b}", err=True)


def _params(values: list[str] | None) -> dict:
    out = {}
    for item in values or []:
        key, sep, value = item.partition("=")
        if not sep or not key:
            raise typer.BadParameter(f"--param takes key=value, got {item!r}")
        out[key.strip()] = value
    return out


@graphics_app.command("preview")
def graphics_preview(
    template: Annotated[str, typer.Argument(help="Template name (see `editz graphics list`).")],
    out: Annotated[Path, typer.Option("-o", "--out", help="Output PNG (the whole frame).")],
    param: Annotated[list[str] | None, typer.Option("--param", help="key=value; repeat for several.")] = None,
    aspect: Annotated[str, typer.Option("--aspect", help="Output format, e.g. 9:16 or 16:9.")] = DEFAULT_ASPECT,
    placement: Annotated[str | None, typer.Option("--placement", help="An anchor (top-left ... bottom-right).")] = None,
    font: Annotated[str | None, typer.Option("--font", help="display,body families (default: the catalog's).")] = None,
    background: Annotated[Path | None, typer.Option("--background", help="A still to draw on (default: slate).")] = None,
    scale: Annotated[float, typer.Option("--scale", min=0.25, max=2.0)] = 1.0,
) -> None:
    """Render one graphic on a frame of the format, placed in its platforms' safe zone. Telemetry bindings
    (@speed, @altitude, @route) use sample values."""
    cfg, _ = _load_config()
    try:
        aspect = check_aspect(aspect)
        size = cfg.output.size(aspect)
        names = select_outputs(cfg, [aspect])[aspect]
        rect = safe_rect(safe_zone_for(cfg, names, aspect), *size)
        lib = load_library(graphics_root(cfg))
        disp, body = (font.split(",", 1) + [None])[:2] if font else (None, None)
        fonts = reel_fonts(fonts_root(cfg), disp, body)
        g = Graphic.model_validate({"template": template, "params": _params(param), "start_s": 0.0, "end_s": 1.0,
                                    "placement": placement, "animation": "none", "scale": scale})
        with tempfile.TemporaryDirectory(prefix="editz-gfx-") as tmp:
            ov = render_graphic(0, g, lib, fonts, size, rect, 30.0, Path(tmp), Telemetry.sample())
            w, h = size
            if background is None:
                src = ["-f", "lavfi", "-i", BACKDROP.format(w=w, h=h)]
                base = "[0:v]format=rgb24"
            else:
                src = ["-i", str(background)]
                base = f"[0:v]{cover_filter(w, h)},format=rgb24"
            graph = f"{base}[b];[b][1:v]overlay=x={ov.x}:y={ov.y}:format=auto,format=rgb24[o]"
            render_to(out, lambda t: ffmpeg_argv(*src, "-i", str(ov.files[0]), "-filter_complex", graph, "-map", "[o]",
                                                 "-frames:v", "1", "-update", "1", "-f", "image2", str(t)), run_bytes)
    except (AspectError, PlatformError, GraphicsError, RasterError, ValueError) as e:
        raise _fail(str(e).splitlines()[0] if not isinstance(e, GraphicsError) else str(e)) from e
    typer.echo(f"wrote {out} ({aspect} {size[0]}x{size[1]}; {template} {ov.w}x{ov.h} at {ov.x},{ov.y}, "
               f"{ov.placement}; safe zone of {', '.join(names)})")
