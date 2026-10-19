"""text-preview: hook / caption / CTA text on a still, rendered through ASS + libass exactly as compose will.

For each text item: wrap and place it inside the selected platforms' safe area (ass.layout), sample the
still behind its box, pick light or dark text and the style (contrast.pick; `auto` adds a box only when the
contrast ratio is below [text] min_contrast), then write one .ass and render it with an ffmpeg that has libass.
`render=False` skips the libass step (layout, contrast and the .ass file only).
"""
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from editz import ass
from editz.aspects import DEFAULT_ASPECT, ratio
from editz.config import Config, SafeZone
from editz.contrast import pick
from editz.fonts import FontFamily, font_path, pick_file
from editz.grade import cover_filter
from editz.platforms import SafeRect, safe_rect
from editz.raster import BytesRunner, chain, ffmpeg_argv, filter_path, read_rgb, render_to, run_bytes

FFMPEG_FULL = Path("/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg")  # Homebrew's keg-only build with libass
RENDER_AT = 1.0  # seconds into the events: after every entry animation has finished
def _libass_hint() -> str:
    base = "text rendering needs an ffmpeg built with libass (the `ass` filter)"
    if sys.platform == "darwin":
        return (f"{base}; Homebrew's `ffmpeg` has none. Install the keg-only `brew install ffmpeg-full` "
                f"(editz looks for {FFMPEG_FULL}) or set [text] ffmpeg in config.toml")
    return (f"{base}; most distro ffmpeg packages include it (`sudo apt-get install ffmpeg`), "
            "otherwise install a build with --enable-libass or set [text] ffmpeg in config.toml")


MAX_SIZE_FRACTION = 0.25  # largest allowed font size as a fraction of the frame height
WEIGHTS = {"hook": 700, "caption": 600, "cta": 700}


class TextError(Exception):
    pass


def has_ass_filter(binary: str, run: BytesRunner = run_bytes) -> bool:
    code, out, _ = run([binary, "-hide_banner", "-filters"], 30, None)
    return code == 0 and re.search(rb"^\s*\S+\s+ass\s", out, re.M) is not None


def libass_ffmpeg(configured: Path | None, run: BytesRunner = run_bytes,
                  is_file: Callable[[Path], bool] = Path.is_file) -> str:
    """The ffmpeg to render text with: [text] ffmpeg, else ffmpeg-full if installed, else ffmpeg on PATH."""
    if configured is not None:
        candidates = [str(configured.expanduser())]
    else:
        candidates = ([str(FFMPEG_FULL)] if is_file(FFMPEG_FULL) else []) + ["ffmpeg"]
    for c in candidates:
        if has_ass_filter(c, run):
            return c
    raise TextError(f"{_libass_hint()} (tried: {', '.join(candidates)})")


@dataclass(frozen=True)
class TextSpec:
    role: ass.Role
    text: str
    family: FontFamily
    size: int | None = None
    position: ass.Position = "middle"
    align: ass.Align = "center"
    preset: ass.Preset | Literal["auto"] = "auto"
    animation: ass.Animation = "none"
    weight: int | None = None


def safe_zone_filter(rect: SafeRect, width: int, height: int) -> str:
    """Tint everything outside the safe rect and outline the rect (drawbox works in any ffmpeg build)."""
    bands = [(0, 0, width, rect.y0), (0, rect.y1, width, height - rect.y1),
             (0, rect.y0, rect.x0, rect.height), (rect.x1, rect.y0, width - rect.x1, rect.height)]
    parts = [f"drawbox=x={x}:y={y}:w={w}:h={h}:color=red@0.35:t=fill" for x, y, w, h in bands if w > 0 and h > 0]
    parts.append(f"drawbox=x={rect.x0}:y={rect.y0}:w={rect.width}:h={rect.height}:color=yellow@0.9:t=3")
    return ",".join(parts)


def build(specs: list[TextSpec], frame_rgb, rect: SafeRect, frame: tuple[int, int], fonts_root: Path,
          min_contrast: float, duration: float = 10.0) -> tuple[str, list[dict], list[Path]]:
    """(ass document, per-item report, font files used) for the specs on this frame."""
    height = frame[1]
    text_height = ass.reference_height(frame)  # role sizes scale with the short side (Plan 5)
    styles: dict[str, tuple[str, float, bool, ass.TextStyle]] = {}
    events: list[ass.Event] = []
    report: list[dict] = []
    fonts: list[Path] = []
    for i, spec in enumerate(specs):
        size = spec.size or ass.default_size(spec.role, text_height)
        floor = ass.min_size(spec.role, text_height)
        if size < floor:
            raise TextError(f"{spec.role} text must be at least {floor} px at this frame height (got {size})")
        cap = round(MAX_SIZE_FRACTION * height)
        if size > cap:
            raise TextError(f"{spec.role} size {size} px is more than {MAX_SIZE_FRACTION:.0%} of the frame height "
                            f"({cap} px)")
        file = pick_file(spec.family, spec.weight or WEIGHTS[spec.role])
        path = font_path(fonts_root, file.path)
        if not path.is_file():
            raise TextError(f"font file missing: {path} (run `editz fonts sync`)")
        metrics = ass.load_metrics(path)
        # place with the thicker of the two styles first, so the sampled region covers what will be drawn;
        # shrink-to-fit (down to the role minimum) happens here
        probe_preset = "box" if spec.preset == "auto" else spec.preset
        requested = size
        size, _, laid = ass.fit(metrics, spec.text, size, floor,
                                lambda sz: ass.style_for(probe_preset, sz, "#FFFFFF", "#000000"), rect, frame,
                                spec.position, spec.align)
        x0, y0, x1, y1 = (max(0, int(v)) for v in laid.box)
        region = frame_rgb[y0:max(y0 + 1, y1), x0:max(x0 + 1, x1)]
        forced = None if spec.preset == "auto" else spec.preset == "box"
        choice = pick(region, min_contrast, box=forced)
        preset = spec.preset if spec.preset != "auto" else ("box" if choice.box else "outline")
        style = ass.style_for(preset, size, choice.text, choice.outline, spec.role == "hook" and spec.preset == "auto")
        laid = ass.layout(metrics, spec.text, size, style, rect, frame, spec.position, spec.align)
        missing = metrics.missing(spec.text)
        inside = laid.inside
        if missing:  # a fallback font will draw these: widths are estimates, so demand a 5% margin
            tight = SafeRect(round(rect.x0 + 0.05 * rect.width), round(rect.y0 + 0.05 * rect.height),
                             round(rect.x1 - 0.05 * rect.width), round(rect.y1 - 0.05 * rect.height))
            inside = tight.contains(*laid.box)
        fits = inside and not laid.overflow
        name = f"{spec.role}{i}"
        styles[name] = (file.ass_name, size, file.ass_bold, style)
        events.append(ass.Event(name, laid, 0.0, duration, spec.animation))
        fonts.append(path)
        report.append({
            "role": spec.role, "text": spec.text, "lines": laid.lines, "family": spec.family.family,
            "font_file": file.path, "ass_fontname": file.ass_name, "bold": file.ass_bold, "weight": file.weight,
            "size": size, "requested_size": requested, "shrunk": size != requested, "min_size": floor, "style": preset, "box": list(laid.box), "inside_safe_zone": inside,
            "overflow": not fits,
            **({} if fits else {"fit_note": "does not fit the safe zone even at the role's minimum size; "
                                            "shorten the text"}),
            **({"substitutions": subs} if (subs := ass.substitutions(spec.text)) else {}),
            "contrast": choice.as_dict(),
            "contrast_ok": choice.contrast_ratio >= min_contrast,
            **({"missing_glyphs": missing,
                "fallback_font_note": "the font lacks these characters: libass will use a fallback font, so the "
                                      "measured size is an estimate (checked with a 5% safe-zone margin)"}
               if missing else {}),
        })
    return ass.document(frame, styles, events), report, fonts


def render_cmd(binary: str, still: Path, out: Path, ass_file: Path, fonts_dir: Path, pre: str) -> list[str]:
    vf = chain(pre, f"setpts=PTS+{RENDER_AT}/TB",
               f"ass=filename={filter_path(ass_file)}:fontsdir={filter_path(fonts_dir)}", "format=rgb24")
    return ffmpeg_argv("-i", str(still), "-frames:v", "1", "-vf", vf, "-update", "1", str(out), binary=binary)


def text_preview(
    still: Path,
    out: Path,
    specs: list[TextSpec],
    cfg: Config,
    fonts_root: Path,
    zone: SafeZone,
    platforms: list[str],
    size: tuple[int, int] = (1080, 1920),
    show_safe_zone: bool = False,
    ass_out: Path | None = None,
    render: bool = True,
    run: BytesRunner = run_bytes,
    aspect: str = DEFAULT_ASPECT,
) -> dict:
    if not specs:
        raise TextError("nothing to render: give --hook, --caption and/or --cta")
    w, h = size
    rect = safe_rect(zone, w, h)
    frame_rgb = read_rgb(still, w, h, run=run, pre=cover_filter(w, h))
    doc, items, fonts = build(specs, frame_rgb, rect, size, fonts_root, cfg.text.min_contrast)
    if ass_out is not None:
        ass_out.parent.mkdir(parents=True, exist_ok=True)
        ass_out.write_text(doc)
    warnings = [] if abs((w / h) / ratio(aspect) - 1) < 0.01 else [
        f"frame {w}x{h} is not {aspect}; safe-zone margins are applied as fractions of each dimension"]
    report = {"warnings": warnings, "out": str(out) if render else None, "ass": str(ass_out) if ass_out else None,
              "aspect": aspect, "size": [w, h],
              "platforms": platforms, "safe_zone": zone.model_dump(),
              "safe_rect": [rect.x0, rect.y0, rect.x1, rect.y1], "items": items}
    if not render:
        return report
    binary = libass_ffmpeg(cfg.text.ffmpeg, run)
    pre = chain(cover_filter(w, h), safe_zone_filter(rect, w, h) if show_safe_zone else "")
    with tempfile.TemporaryDirectory(prefix="editz-text-") as tmp:
        ass_file = Path(tmp) / "text.ass"
        ass_file.write_text(doc)
        fonts_dir = Path(tmp) / "fonts"
        fonts_dir.mkdir()
        for i, f in enumerate(dict.fromkeys(fonts)):  # only the fonts this preview uses
            os.symlink(f, fonts_dir / f"f{i}{f.suffix.lower()}")
        render_to(out, lambda t: render_cmd(binary, still, t, ass_file, fonts_dir, pre), run)
    report["renderer"] = binary if os.path.isabs(binary) else (shutil.which(binary) or binary)
    return report
