"""The in-process tools agents may call. Each wraps an editz function; none runs a shell or takes a path.

Arguments name things by id (a still label, a clip id, a catalog track id, a library look name) and are
validated by a strict model first. Every file a tool writes goes to ToolContext.out_dir (inside the project's
runs/<ts>/ folder) under a name editz picks. Tools that return images draw on the call's image budget.
"""
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from editz.agents.runner import ImageBlock, ImageBudget, ToolResult, ToolSpec, errors_of, scrub, tool_schema
from editz.agents.stills import StitchedClip, stitched_view
from editz.aspects import DEFAULT_ASPECT, Aspect, fit_long
from editz.beats import BeatsError, beats_for
from editz.camera import lens
from editz.config import Config, fonts_root, luts_root, music_root
from editz.edit import ClipId, LookName
from editz.fonts import FontError, find_family
from editz.fonts import load_catalog as load_font_catalog
from editz.grade import AppliedLook, GradeError, grade_preview
from editz.library import LibraryError, cube_path, load_entry
from editz.looks import Look, colour_filter, look_seed
from editz.lut import bake_table, cube_text
from editz.music import MusicError, cache_dir
from editz.platforms import PlatformError, safe_zone_for
from editz.project import Project, ProjectError
from editz.raster import RasterError
from editz.stitch import ColorParams
from editz.textpreview import TextError, TextSpec, text_preview
from editz.track import TrackFile

STRICT = ConfigDict(extra="forbid", strict=True)
Id = Annotated[str, Field(min_length=1, max_length=200)]
TOOL_ERRORS = (BeatsError, MusicError, FontError, GradeError, LibraryError, PlatformError, ProjectError,
               RasterError, TextError, OSError, KeyError, ValueError)


@dataclass
class ToolContext:
    project: Project
    cfg: Config
    out_dir: Path
    budget: ImageBudget
    platforms: list[str] = field(default_factory=list)  # the platforms of `aspect`
    aspect: str = DEFAULT_ASPECT  # the reel's own output format (Plan 5)
    _n: int = 0

    def roots(self) -> dict[str, str]:
        """Folders whose absolute paths must not reach an agent, and the short names they get instead."""
        return {str(self.project.root): "<project>", str(music_root(self.cfg)): "<music>",
                str(fonts_root(self.cfg)): "<fonts>", str(luts_root(self.cfg)): "<luts>"}

    def out(self, stem: str, ext: str = ".png") -> Path:
        self._n += 1
        self.out_dir.mkdir(parents=True, exist_ok=True)
        return self.out_dir / f"{self._n:03d}-{stem}{ext}"


def _tool(name: str, description: str, args: type[BaseModel], fn: Callable[[BaseModel], ToolResult],
          ctx: ToolContext | None = None) -> ToolSpec:
    def handler(raw: dict) -> ToolResult:
        try:
            parsed = args.model_validate_json(json.dumps(raw))
        except ValidationError as e:
            return ToolResult("invalid arguments:\n- " + "\n- ".join(errors_of(e)), is_error=True)
        try:
            return fn(parsed)
        except TOOL_ERRORS as e:
            return ToolResult(f"{name} failed: {scrub(str(e), ctx.roots() if ctx else None)}", is_error=True)

    return ToolSpec(name, description, tool_schema(args), handler)


def _image(ctx: ToolContext, path: Path, label: str, note: dict | None = None) -> ToolResult:
    return ToolResult(json.dumps(note or {}), [ImageBlock(path, label)])


def _no_budget() -> ToolResult:
    return ToolResult("the image budget of this call is used up; decide with what you have", is_error=True)


def _lookup(table: dict, key: str, what: str):
    if key not in table:
        raise KeyError(f"unknown {what} {scrub(repr(key[:80]))} ({len(table)} known; use one given in your task)")
    return table[key]


# ---- music ------------------------------------------------------------------------------------------------


class BeatsArgs(BaseModel):
    model_config = STRICT

    track: Id
    from_s: Annotated[float, Field(ge=0)] = 0.0
    to_s: Annotated[float, Field(gt=0, le=3600)] = 60.0

    @model_validator(mode="after")
    def _window(self) -> "BeatsArgs":
        if not 0 < self.to_s - self.from_s <= 90:
            raise ValueError("the window must be 0-90 s long (from_s < to_s)")
        return self


def beats_tool(ctx: ToolContext, tracks: dict[str, Path]) -> ToolSpec:
    def run(a: BeatsArgs) -> ToolResult:
        info = beats_for(_lookup(tracks, a.track, "track id"), cache_dir(music_root(ctx.cfg)),
                         backend=ctx.cfg.music.beat_backend)
        pick = lambda xs: [round(x, 3) for x in xs if a.from_s <= x <= a.to_s]  # noqa: E731
        lo, hi = int(a.from_s * info.energy_hz), int(a.to_s * info.energy_hz) + 1
        step = max(1, info.energy_hz // 2)
        energy = [round(e, 2) for e in info.energy[lo:hi:step]]
        return ToolResult(json.dumps({"track": a.track, "bpm": info.bpm, "duration_s": info.duration_s,
                                      "window": [a.from_s, a.to_s], "beats": pick(info.beats),
                                      "downbeats": pick(info.downbeats), "phrases": pick(info.phrases),
                                      "drops": pick(info.drops), "energy_2hz": energy}))

    return _tool("beats", DOCS["beats"], BeatsArgs, run, ctx)


# ---- text -------------------------------------------------------------------------------------------------


class TextArgs(BaseModel):
    model_config = STRICT

    still: Id
    hook: Annotated[str, Field(min_length=1, max_length=120)]
    caption: Annotated[str, Field(min_length=1, max_length=120)] | None = None
    display: Annotated[str, Field(min_length=1, max_length=100)]
    body: Annotated[str, Field(min_length=1, max_length=100)]


def text_preview_tool(ctx: ToolContext, stills: dict[str, Path]) -> ToolSpec:
    def run(a: TextArgs) -> ToolResult:
        still = _lookup(stills, a.still, "still")
        catalog = load_font_catalog(fonts_root(ctx.cfg))
        display, body = find_family(catalog, a.display), find_family(catalog, a.body)
        specs = [TextSpec("hook", a.hook, display, position="middle")]
        if a.caption:
            specs.append(TextSpec("caption", a.caption, body, position="bottom"))
        zone = safe_zone_for(ctx.cfg, ctx.platforms, ctx.aspect)
        size = fit_long(ctx.cfg.output.size(ctx.aspect), 960)  # 540x960 for 9:16
        out = ctx.out("text")
        taken = False
        try:
            if not ctx.budget.take():
                report = text_preview(still, out, specs, ctx.cfg, fonts_root(ctx.cfg), zone, ctx.platforms,
                                      size=size, render=False, aspect=ctx.aspect)
                return ToolResult(json.dumps({"note": "image budget used up: layout only", "items": report["items"]}))
            taken = True
            report = text_preview(still, out, specs, ctx.cfg, fonts_root(ctx.cfg), zone, ctx.platforms,
                                  size=size, aspect=ctx.aspect)
        except TextError as e:  # no libass: layout and contrast only
            if taken:  # refund only an image that was actually taken
                ctx.budget.left += 1
            report = text_preview(still, out, specs, ctx.cfg, fonts_root(ctx.cfg), zone, ctx.platforms,
                                  size=size, render=False, aspect=ctx.aspect)
            return ToolResult(json.dumps({"note": f"not rendered ({e})", "items": report["items"]}))
        return _image(ctx, out, f"text preview on {a.still}", {"items": report["items"]})

    return _tool("text_preview", DOCS["text_preview"], TextArgs, run, ctx)


# ---- colour -----------------------------------------------------------------------------------------------


class GradeArgs(BaseModel):
    model_config = STRICT

    still: Id
    color: ColorParams


def grade_preview_tool(ctx: ToolContext, stills: dict[str, Path]) -> ToolSpec:
    def run(a: GradeArgs) -> ToolResult:
        src = _lookup(stills, a.still, "still")
        if not ctx.budget.take():
            return _no_budget()
        out = ctx.out("grade")
        grade_preview(src, out, base=a.color)
        return _image(ctx, out, f"{a.still} with base {a.color.model_dump()}")

    return _tool("grade_preview", DOCS["grade_preview"], GradeArgs, run, ctx)


class LookArgs(BaseModel):
    model_config = STRICT

    still: Id
    library: LookName | None = None
    look: Look | None = None

    @model_validator(mode="after")
    def _one(self) -> "LookArgs":
        if (self.library is None) == (self.look is None):
            raise ValueError("give library (a library look's name) or look (a new look), not both")
        return self


def applied_look(ctx: ToolContext, library: str | None, look: Look | None) -> AppliedLook:
    if library is not None:
        entry = load_entry(luts_root(ctx.cfg), library)
        return AppliedLook(library, cube_path(luts_root(ctx.cfg), library), entry.look.finish, look_seed(library))
    cube = ctx.out("look", ".cube")
    cube.write_text(cube_text(bake_table(colour_filter(look.colour)), look.name))
    return AppliedLook(look.name, cube, look.finish, look_seed(look.name))


def look_preview_tool(ctx: ToolContext, stills: dict[str, Path]) -> ToolSpec:
    def run(a: LookArgs) -> ToolResult:
        src = _lookup(stills, a.still, "still")
        if not ctx.budget.take():
            return _no_budget()
        out = ctx.out("look")
        grade_preview(src, out, look=applied_look(ctx, a.library, a.look))
        return _image(ctx, out, f"{a.still} in look {a.library or a.look.name}")

    return _tool("look_preview", DOCS["look_preview"], LookArgs, run, ctx)


# ---- camera -----------------------------------------------------------------------------------------------


class ViewArgs(BaseModel):
    model_config = STRICT

    clip: ClipId
    t: Annotated[float, Field(ge=0)]
    yaw: Annotated[float, Field(ge=-180, le=180)]
    pitch: Annotated[float, Field(ge=-90, le=90)]
    fov: Annotated[float, Field(ge=20, le=120)] = 62.0  # 9:16 default: narrow enough not to look fisheye (#54)
    aspect: Aspect | None = None  # an output format of the reel (default: its own)


def stitched_view_tool(ctx: ToolContext, clips: dict[str, StitchedClip], formats: list[str] | None = None) -> ToolSpec:
    formats = formats or [ctx.aspect]

    def run(a: ViewArgs) -> ToolResult:
        clip = _lookup(clips, a.clip, "clip")
        fmt = a.aspect or ctx.aspect
        if fmt not in formats:
            raise ValueError(f"aspect {fmt} is not a format of this reel ({', '.join(formats)})")
        if not ctx.budget.take():
            return _no_budget()
        size = fit_long(ctx.cfg.output.size(fmt), 480)  # 270x480 for 9:16
        out = ctx.out(f"view-{a.clip}")
        stitched_view(ctx.project, clip, a.t, a.yaw, a.pitch, lens(a.fov, *size).h_fov, out, size=size)
        t = clip.frame_at(a.t) / clip.fps
        return _image(ctx, out, f"clip {a.clip} at {t:.2f}s yaw {a.yaw:g} pitch {a.pitch:g} fov {a.fov:g} in {fmt}",
                      {"t_used": round(t, 3)})

    return _tool("stitched_view", DOCS["stitched_view"], ViewArgs, run, ctx)


class TrackArgs(BaseModel):
    model_config = STRICT

    clip: ClipId
    from_s: Annotated[float, Field(ge=0)] | None = None
    to_s: Annotated[float, Field(ge=0)] | None = None
    track_id: int | None = None


def summarise_track(tf: TrackFile, from_s: float | None = None, to_s: float | None = None,
                    track_id: int | None = None, per_track: int = 40) -> dict:
    a = tf.from_s if from_s is None else from_s
    b = tf.to_s if to_s is None else to_s
    out = []
    for t in tf.tracks:
        if track_id is not None and t.id != track_id:
            continue
        rows = [s for s in t.samples if a <= s.t <= b]
        step = max(1, -(-len(rows) // per_track))
        out.append({"id": t.id, "label": t.label, "score": round(t.score, 3),
                    "samples_t_yaw_pitch_w_h": [[round(s.t, 2), round(s.yaw, 1), round(s.pitch, 1),
                                                 round(s.w_deg, 1), round(s.h_deg, 1)] for s in rows[::step]]})
    return {"space": tf.space, "primary": tf.primary, "from_s": a, "to_s": b, "tracks": out}


def track_query_tool(ctx: ToolContext, tracks: dict[str, TrackFile]) -> ToolSpec:
    def run(a: TrackArgs) -> ToolResult:
        tf = _lookup(tracks, a.clip, "clip with a stitched track")
        return ToolResult(json.dumps(summarise_track(tf, a.from_s, a.to_s, a.track_id)))

    return _tool("track_query", DOCS["track_query"], TrackArgs, run, ctx)


# ---- checking ---------------------------------------------------------------------------------------------


def check_tool(name: str, description: str, model: type[BaseModel], check: Callable[[BaseModel], dict],
               ctx: ToolContext | None = None) -> ToolSpec:
    """A dry run of a stage's checks: validates like submit_result but only reports."""
    def run(value: BaseModel) -> ToolResult:
        return ToolResult(json.dumps(check(value)))

    return _tool(name, description, model, run, ctx)


# ---- what the tools are, without a call (the interactive MCP server lists them before any task exists) --------

DOCS = {
    "beats": "Beat grid of a catalog track in a window of track seconds: beats, downbeats (bar starts), phrase "
              "boundaries, drops and a 2 Hz energy curve (0..1).",
    "text_preview": "Render a hook (display font) and optional caption (body font) on a still, as the final "
                     "video will draw them; fonts by family name from the catalog.",
    "grade_preview": "Show a still with MediaSDK base colour params applied (an ffmpeg approximation of the "
                      "stitch-time result).",
    "look_preview": "Show a still in a library look (by name) or in a new look (LUT colour part + grain + "
                     "vignette), as compose will render it.",
    "stitched_view": "Render the view a keyframe would show: clip id, source time t, yaw, pitch and fov (the "
                      "horizontal fov of a 9:16 frame, stitched space), in one of the reel's output formats (aspect, "
                      "default: the reel's own).",
    "track_query": "Tracked subjects of a clip in stitched space: per track id, samples of [t, yaw, pitch, "
                    "width_deg, height_deg] (source seconds, degrees).",
    "check_plan": "Dry-run one ReelPlan: snaps its cuts to the beat grid and lists every problem submit_result "
                  "would reject.",
    "check_camera": "Dry-run the whole camera result (same arguments as submit_result): lists every problem "
                    "submit_result would reject (keyframes, formats, the rider rule, shot variety), without using "
                    "up an attempt.",
    "role_draft": "Draft a new dynamic role (a RoleSpec and its Markdown prompt): checked (tools, prompt size and "
                  "characters, output contract dry run) and saved as a new library role; returns its ref.",
}


def tool_args() -> dict[str, type[BaseModel]]:
    """Each tool's argument model, by name."""
    from editz.edit import ReelPlan
    from editz.agents.library_tools import ASSET_ARGS
    from editz.agents.schemas import CameramanOutput
    from editz.agents.roles import RoleDraftArgs

    return {"beats": BeatsArgs, "text_preview": TextArgs, "grade_preview": GradeArgs, "look_preview": LookArgs,
            "stitched_view": ViewArgs, "track_query": TrackArgs, "check_plan": ReelPlan,
            "check_camera": CameramanOutput, **ASSET_ARGS, "role_draft": RoleDraftArgs}


def static_spec(name: str) -> ToolSpec:
    """The tool's name, description and input schema, with a handler that refuses (no call is bound)."""
    from editz.agents.library_tools import ASSET_DOCS
    return ToolSpec(name, (DOCS | ASSET_DOCS)[name], tool_schema(tool_args()[name]),
                    lambda _args: ToolResult("no task is bound to this tool", is_error=True))
