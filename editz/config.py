import os
import tomllib
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, StringConstraints, field_validator, model_validator

from editz.aspects import (DEFAULT_ASPECT, DEFAULT_SIZES, Aspect, Size, check_aspect, check_size_matches,
                           derived_size)


def _find_root() -> Path:
    """The git checkout (or sdist tree) this file lives in; for an installed wheel, the directory it was started from."""
    here = Path(__file__).resolve().parent.parent
    if (here / "pyproject.toml").is_file() and (here / "container" / "Containerfile").is_file():
        return here
    return Path.cwd()


REPO_ROOT = _find_root()


class SdkConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    runtime: Literal["auto", "container", "docker", "podman"] = "auto"
    image: str = "editz-sdk:3.1.5"
    cpus: PositiveInt = 8
    memory: Annotated[str, StringConstraints(pattern=r"^\d+[kmgKMG]$")] = "16g"
    gl: Literal["xvfb", "egl"] = "xvfb"
    rosetta: bool = False


class PathsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Defaults: <repo root>/projects, /music, /models; relative paths are relative to the repo root.
    projects_dir: Path | None = None
    music_dir: Path | None = None
    models_dir: Path | None = None
    luts_dir: Path | None = None  # default: <repo root>/luts
    fonts_dir: Path | None = None  # default: <repo root>/fonts
    graphics_dir: Path | None = None  # your own graphic templates (<name>.svg + <name>.json); default: <repo root>/graphics
    library_dir: Path | None = None  # default: ${XDG_DATA_HOME:-~/.local/share}/editz/library
    vendor_dir: Path | None = None  # SDK files for `build-image`: mediasdk.deb, metadatasdk/, mediasdk-dev/include/


class ProxyConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    width: int = Field(1920, ge=64, multiple_of=2)  # proxy is width x width/2 equirect
    no_lrv: Literal["insv", "sdk"] = "insv"  # without an LRV: ffmpeg on the .insv's lens streams, or SDK TEMPLATE
    hwaccel: Literal["auto", "none"] = "auto"  # ffmpeg decode acceleration (VideoToolbox on the Mac)
    # The four settings below apply to the ffmpeg proxies (LRV or .insv) only.
    layout: Literal["auto", "dfisheye", "dfisheye_tb", "two_streams", "equirect"] = "auto"
    fisheye_fov: float = Field(193.0, gt=90, le=360)  # per-lens FOV for v360 ih_fov/iv_fov (assumed, not calibrated)
    yaw: float = Field(0.0, ge=-180, le=180)  # yaw offset so ffmpeg and SDK proxies face the same way
    v360_extra: str = ""  # extra v360 options for odd layouts, e.g. "in_trans=1:ih_flip=1"
    sdk_fps: float = Field(10.0, gt=0)  # SDK proxies: frames/s kept (the SDK still decodes every frame)
    crf: int = Field(23, ge=0, le=51)
    preset: str = "veryfast"


class Weights(BaseModel):
    model_config = ConfigDict(extra="forbid")

    gyro: float = Field(ge=0)
    speed: float = Field(ge=0)
    scene: float = Field(ge=0)
    look: float = Field(ge=0)


class CandidatesConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    travel: Weights = Weights(gyro=0.15, speed=0.15, scene=0.30, look=0.40)
    action: Weights = Weights(gyro=0.35, speed=0.25, scene=0.20, look=0.20)
    content_type: Literal["auto", "travel", "action"] = "auto"
    action_speed_mps: float = Field(3.0, gt=0)  # median GPS speed at or above this -> action
    action_gyro_var: float = Field(0.5, gt=0)  # variance of |gyro| (rad/s)^2 at or above this -> action
    # sustained motion: even the calmest tenth of the seconds turns at least this fast (rad/s, per-second RMS) ->
    # action. A vehicle mount never stops vibrating (the owner's motorbike rides: 0.26 / 0.30, gyro variance only
    # 0.08 / 0.20, #46); a handheld or tripod shot has still seconds.
    action_gyro_sustained: float = Field(0.2, gt=0)
    top_n: int = Field(40, ge=1)
    min_len_s: float = Field(2.0, gt=0)
    max_len_s: float = Field(8.0, gt=0)
    smooth_s: int = Field(3, ge=1)
    window_frac: float = Field(0.7, gt=0, lt=1)
    analysis_fps: float = Field(5.0, gt=0)
    scene_full: float = Field(25.0, gt=0)  # scdet score (0-100) that counts as a full-strength scene change
    speed_full_mps: float = Field(20.0, gt=0)
    gyro_floor: float = Field(1.0, gt=0)  # rad/s; gyro is scaled by max(p95 over the project, this)
    golden_sun_min: float = -4.0
    golden_sun_max: float = 6.0
    golden_warmth: float = 0.03
    keyframe_fov: float = Field(100.0, gt=0, lt=180)
    keyframe_width: int = Field(640, ge=16)
    keyframe_height: int = Field(360, ge=16)

    @model_validator(mode="after")
    def _check(self) -> "CandidatesConfig":
        if self.max_len_s < self.min_len_s:
            raise ValueError("max_len_s must be >= min_len_s")
        return self


class MusicConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    jamendo_client_id: str = ""  # free at https://devportal.jamendo.com
    fetch_max_pages: int = Field(5, ge=1, le=50)  # Jamendo result pages `music fetch` may request
    max_download_mb: int = Field(50, ge=1)  # per-track download cap
    beat_backend: Literal["auto", "editz", "librosa"] = "auto"  # auto = editz (numpy); librosa needs `--extra librosa`


class TrackConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str = "yolo26n.pt"  # file name under [paths] models_dir; downloaded by ultralytics on first use
    fps: float = Field(5.0, gt=0)
    conf: float = Field(0.35, gt=0, lt=1)
    view_fov: float = Field(100.0, gt=90, lt=180)  # 4 square views at yaw 0/90/180/-90 cover the horizon
    view_size: int = Field(640, ge=64)
    classes: list[str] = [
        "person", "bicycle", "car", "motorcycle", "bus", "truck", "boat", "bird", "dog", "horse",
        "skis", "snowboard", "sports ball", "kite", "skateboard", "surfboard",
    ]


class LooksConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Two baked LUTs closer than this (mean absolute difference over the 33^3 table, in 0-255 units) are the
    # same look: bake-lut reuses the existing entry. Measured: contrast +0.01 -> 0.25, saturation +0.05 -> 1.34.
    dedupe_threshold: float = Field(1.0, ge=0.0, le=10.0)
    reference_still: Path | None = None  # thumbnail background; default: a synthetic reference card


class TextConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # An ffmpeg built with libass (the `ass` filter). Default: Homebrew's keg-only ffmpeg-full if installed,
    # else `ffmpeg` on PATH. Homebrew's plain `ffmpeg` formula has no libass.
    ffmpeg: Path | None = None
    min_contrast: float = Field(4.5, ge=1.0, le=21.0)  # WCAG-style ratio below which text gets a box


Fraction = Annotated[float, Field(ge=0.0, le=0.45)]


class SafeZone(BaseModel):
    """Margins (fractions of the frame) covered by a platform's UI. Text stays inside the rest."""

    model_config = ConfigDict(extra="forbid")

    top: Fraction
    bottom: Fraction
    left: Fraction
    right: Fraction


class PlatformConfig(BaseModel):
    """One target platform: the formats it takes, its UI safe zone per format (Plan 2c, Plan 5) and its export
    preset (Plan 2d). The file's size is its format's [output.sizes] entry."""

    model_config = ConfigDict(extra="forbid")

    aspects: Annotated[list[Aspect], Field(min_length=1, max_length=8)] | Literal["any"] = [DEFAULT_ASPECT]
    safe_zone: SafeZone  # at aspects[0], the platform's native format ("any": at every format)
    safe_zones: dict[Aspect, SafeZone] = {}  # at the platform's other formats (aspects[1:])
    max_duration_s: float = Field(180.0, gt=0, le=3600)  # longest upload the platform takes in this preset
    fps: Annotated[int, Field(ge=1, le=120)] | Literal["source"] = "source"  # "source": keep the footage frame rate
    video_kbps: int = Field(12000, ge=500, le=100000)  # x264 target bitrate; maxrate 1.5x, VBV buffer 2x
    level: Literal["4.0", "4.1", "4.2"] = "4.1"  # H.264 High profile at this level
    gop_s: float = Field(0.5, gt=0, le=10)  # closed GOP of half a second (YouTube's upload recommendation)
    audio_kbps: int = Field(192, ge=64, le=512)  # AAC-LC, 48 kHz stereo
    loudness_lufs: float = Field(-14.0, ge=-30, le=-5)
    true_peak_db: float = Field(-1.0, ge=-9, le=0)
    filename: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")] | None = None  # default: the name

    @model_validator(mode="after")
    def _zones(self) -> "PlatformConfig":
        if self.aspects == "any":
            if self.safe_zones:
                raise ValueError('aspects = "any" uses safe_zone for every format; drop safe_zones')
            return self
        if len(set(self.aspects)) != len(self.aspects):
            raise ValueError("aspects must not repeat")
        missing = [a for a in self.aspects[1:] if a not in self.safe_zones]
        extra = [a for a in self.safe_zones if a not in self.aspects[1:]]
        if missing or extra:
            others = ", ".join(self.aspects[1:]) or "none"
            raise ValueError(f"safe_zones must have exactly the formats after the first ({others}); "
                             f"missing: {missing or 'none'}; not in aspects: {extra or 'none'}")
        return self

    def supports(self, aspect: str) -> bool:
        return self.aspects == "any" or aspect in self.aspects

    def native(self, aspect: str) -> bool:
        """The platform's own format: its files keep the plain name (reels.mp4); others get a suffix."""
        return self.aspects != "any" and aspect == self.aspects[0]

    def zone(self, aspect: str) -> SafeZone:
        if not self.supports(aspect):
            raise ValueError(f"this platform takes {', '.join(self.aspects)}, not {aspect}")
        if self.aspects == "any" or aspect == self.aspects[0]:
            return self.safe_zone
        return self.safe_zones[aspect]


# Export presets (Plan 2d) keep the spec's defaults (source fps, H.264 High, 12 Mbps, AAC 48 kHz, +faststart,
# -14 LUFS). Duration caps: Reels 3 min (Instagram, Jan 2025), Shorts 3 min (YouTube, Oct 2024), TikTok 10 min
# (Feb 2022). Shorts audio is 384 kbps, YouTube's upload recommendation; the others publish none.
# Plan 5 adds three platform-neutral presets (checked 2026-10-19):
# - youtube (16:9): YouTube's recommended upload settings (support.google.com/youtube/answer/1722171: H.264 High,
#   closed GOP of half the frame rate, 2 B-frames, 1080p SDR 8 Mbps at 24-30 fps / 12 Mbps at 48-60, AAC-LC
#   384 kbps stereo 48 kHz, moov first); 15 min, the default limit for unverified accounts (answer/71673).
# - feed (4:5, 1:1): feed posts (Instagram, Facebook, LinkedIn, X); 1080x1350 / 1080x1080. 140 s, X's limit for
#   accounts without Premium (third-party guides; help.x.com refused automated reads), the shortest of these.
# - master (any format): a generic upload master; 60 min.
# Safe zones outside 9:16 are ESTIMATES, built from SMPTE ST 2046-1's safe title area (90% of width and height,
# i.e. 5% margins): youtube adds 7% at the bottom for the player's progress bar and controls; feed 4:5 adds 3%
# left and right for the profile grid's 3:4 crop (Instagram, Jan 2025); 1:1 and master use the 5% margins.
DEFAULT_PLATFORMS: dict[str, dict] = {
    "reels": {"safe_zone": {"top": 0.12, "bottom": 0.20, "left": 0.05, "right": 0.12}, "max_duration_s": 180.0},
    "shorts": {"safe_zone": {"top": 0.12, "bottom": 0.20, "left": 0.05, "right": 0.15}, "max_duration_s": 180.0,
               "audio_kbps": 384},
    "tiktok": {"safe_zone": {"top": 0.14, "bottom": 0.22, "left": 0.06, "right": 0.15}, "max_duration_s": 600.0},
    "youtube": {"aspects": ["16:9"], "safe_zone": {"top": 0.05, "bottom": 0.12, "left": 0.05, "right": 0.05},
                "max_duration_s": 900.0, "audio_kbps": 384},
    "feed": {"aspects": ["4:5", "1:1"], "safe_zone": {"top": 0.05, "bottom": 0.05, "left": 0.08, "right": 0.08},
             "safe_zones": {"1:1": {"top": 0.05, "bottom": 0.05, "left": 0.05, "right": 0.05}},
             "max_duration_s": 140.0},
    "master": {"aspects": "any", "safe_zone": {"top": 0.05, "bottom": 0.05, "left": 0.05, "right": 0.05},
               "max_duration_s": 3600.0},
}
PlatformName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,31}$")]
Blend = Literal["none", "blend", "mci"]


class OutputConfig(BaseModel):
    """Output formats (Plan 5): the default for new plans, and each format's frame size."""

    model_config = ConfigDict(extra="forbid")

    default_aspect: Aspect = DEFAULT_ASPECT  # what `editz run` plans for without --aspects (a plan file says its own)
    short_side: int = Field(1080, ge=64, le=4096, multiple_of=2)  # formats without a sizes entry: this short side
    sizes: dict[Aspect, Size] = Field(default_factory=dict, validate_default=True)  # "16:9" = "1920x1080"

    @field_validator("sizes", mode="before")
    @classmethod
    def _merge_sizes(cls, value):
        """[output.sizes] "16:9" = "1280x720" changes that format only; the others keep their defaults."""
        if not isinstance(value, dict):
            return value
        given: dict = {}
        for key, size in value.items():
            name = check_aspect(key)
            if name in given:
                raise ValueError(f"[output.sizes] gives {name} twice ({key!r} is {name})")
            given[name] = size
        return {**DEFAULT_SIZES, **given}

    @model_validator(mode="after")
    def _sizes_match(self) -> "OutputConfig":
        for aspect, size in self.sizes.items():
            check_size_matches(aspect, size)
        return self

    def size(self, aspect: str) -> tuple[int, int]:
        return self.sizes.get(aspect) or derived_size(aspect, self.short_side)


class ReframeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    interp: Literal["line", "cubic", "lanczos"] = "cubic"  # v360 interpolation
    angle_step: float = Field(0.05, ge=0.01, le=1.0)  # degrees: camera poses snap to this, so tiny drifts send no
    # v360 command (each costs a remap rebuild)
    crf: int = Field(12, ge=0, le=51)  # an intermediate: compose re-encodes it
    preset: str = "fast"


class CameraConfig(BaseModel):
    """The Cameraman's rider rule (issue #65, editz.heading)."""
    model_config = ConfigDict(extra="forbid")

    # avoid: keep the camera's own rider out of frame (a tank/handlebar mount, centimetres from the rider);
    # allow: the rider may be the subject (a selfie stick); auto: avoid when the bike's forward could be measured
    rider: Literal["auto", "avoid", "allow"] = "auto"
    rider_mean: float = Field(0.06, ge=0, le=1)  # share of a clip's frames, averaged over the clip, at most
    rider_peak: float = Field(0.4, ge=0, le=1)  # share of any one sampled frame at most


class ComposeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    crf: int = Field(14, ge=0, le=51)  # the textless graded video that placement samples
    draft_crf: int = Field(16, ge=0, le=51)
    preset: str = "medium"
    base_blend: Blend = "none"  # frame-rate change at 1x or faster (e.g. 25 -> 30 fps): repeat/drop frames
    slow_blend: Blend = "blend"  # segments slower than 1x: blend neighbouring frames (ffmpeg `framerate`)
    loudness_lufs: float = Field(-14.0, ge=-30, le=-5)
    true_peak_db: float = Field(-1.0, ge=-9, le=0)
    audio_kbps: int = Field(256, ge=64, le=512)
    beat_tolerance_frames: float = Field(1.0, ge=0, le=10)  # cuts must sit this close to a beat


class SfxConfig(BaseModel):
    """[sfx]: the sound-effects bus (v0.9). `auto` adds whooshes on non-cut transitions, risers into speed-ramp
    ends and impacts on flashes and drops (editz.sfxcue.auto_cues); authored `plan.sfx` cues replace them."""

    model_config = ConfigDict(extra="forbid")

    auto: Literal["off", "subtle", "bold"] = "subtle"
    level_db: float = Field(0.0, ge=-24, le=12)  # the whole bus, before its limiter
    bus_limit_db: float = Field(-6.0, ge=-20, le=-1)  # the bus's own peak limiter (dBFS)
    bed_lufs: float = Field(-20.0, ge=-30, le=-10)  # the music's level in the mix, before the master
    duck_threshold_db: float = Field(-32.0, ge=-60, le=0)  # sidechain: the bus level where the music starts to duck
    duck_ratio: float = Field(3.0, ge=1, le=20)
    duck_attack_ms: float = Field(5.0, ge=0.1, le=500)
    duck_release_ms: float = Field(220.0, ge=10, le=3000)


class PlacementConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["auto", "top", "middle", "bottom"] = "auto"  # project default (per reel: --captions)
    align: Literal["left", "center", "right"] = "center"
    max_width: float = Field(1.0, ge=0.3, le=1.0)  # share of the safe area's width a line may use
    rows: int = Field(9, ge=2, le=40)  # candidate rows inside the safe area
    samples_per_s: float = Field(2.0, gt=0, le=30)
    min_samples: int = Field(3, ge=1, le=100)
    max_samples: int = Field(12, ge=1, le=100)
    analysis_width: int = Field(270, ge=16, multiple_of=2)  # frames are scored at 270x480 for 1080x1920
    w_subject: float = Field(4.0, ge=0)
    w_edges: float = Field(1.0, ge=0)
    w_contrast: float = Field(0.6, ge=0)
    w_centre: float = Field(0.1, ge=0)
    hysteresis: float = Field(0.15, ge=0)  # a caption only moves when the new spot is this much better


Effort = Literal["low", "medium", "high", "xhigh", "max"]
RunnerName = Literal["auto", "claude-code", "codex", "sdk", "interactive"]
ModelId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9.-]{0,63}$")]


class AgentConfig(BaseModel):
    """One subagent: its model and the hard limits of one call."""

    model_config = ConfigDict(extra="forbid")

    model: ModelId  # the Claude model (sdk and claude-code runners)
    effort: Effort = "medium"
    max_turns: int = Field(8, ge=1, le=50)  # agent-loop turns per call (each tool round trip is one)
    max_images: int = Field(40, ge=0, le=100)  # images per call: prompt images + images returned by tools
    max_usd: float = Field(1.0, gt=0, le=50)  # per-call cap, passed to the SDK as max_budget_usd
    max_tokens: int = Field(1_000_000, ge=1_000, le=50_000_000)  # per call, input + output + cache writes
    runner: RunnerName | None = None  # this agent only; default: [agents] runner
    codex_model: ModelId | None = None  # the model under the codex runner; default: Codex's own default
    timeout_s: int | None = Field(None, ge=30, le=7200)  # wall clock per call; default: [agents] timeout_s


class ModelPrice(BaseModel):
    """USD per million tokens (list prices); used only to estimate a call whose cost the SDK didn't report."""

    model_config = ConfigDict(extra="forbid")

    input: float = Field(ge=0)
    output: float = Field(ge=0)
    cache_read: float = Field(ge=0)
    cache_write: float = Field(ge=0)


class AgentsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # List prices, USD per MTok (5-minute cache writes). Sonnet 5.5: input 2, output 10, cache write 2.50 (1 h: 4),
    # cache read 0.10: https://platform.claude.com/docs/en/models/sonnet-5-5/overview
    # Opus 5.5 from the claude-api reference (checked 2026-10-06). Override in config.toml [agents.prices.<model>].
    prices: dict[str, ModelPrice] = {
        "claude-opus-5-5": ModelPrice(input=4.0, output=20.0, cache_read=0.2, cache_write=5.0),
        "claude-sonnet-5-5": ModelPrice(input=2.0, output=10.0, cache_read=0.1, cache_write=2.5),
        # Conservative >100K tier; review calls are capped at 8K tokens.
        # https://platform.claude.com/docs/en/models/haiku-5-5/overview (2026-10-20)
        "claude-haiku-5-5": ModelPrice(input=0.5, output=2.5, cache_read=0.05, cache_write=0.625),
    }
    max_usd_per_run: float = Field(5.0, gt=0, le=500)  # hard stop for one `editz run` (all calls together)
    max_tokens_per_run: int = Field(5_000_000, ge=10_000, le=100_000_000)  # also a hard stop (input + output)
    runner: RunnerName = "auto"  # who runs the agents: see editz/agents/select.py (`editz run --runner`)
    timeout_s: int = Field(900, ge=30, le=7200)  # wall clock per call
    redo_limit: int = Field(2, ge=0, le=5)  # QA send-backs per stage per run (spec: at most 2)
    scout_keyframes: int = Field(4, ge=1, le=6)  # keyframes per candidate shown to Scout
    director_candidates: int = Field(40, ge=1, le=100)  # Scout-ranked candidates the Director sees
    director_images: int = Field(12, ge=0, le=40)  # of those, how many get one keyframe image
    stills_per_clip: int = Field(3, ge=1, le=6)  # Colorist pass 1: proxy stills per clip
    look_stills: int = Field(3, ge=1, le=6)  # Colorist pass 2: reframed stills per reel
    qa_fps: float = Field(2.0, gt=0, le=10)  # draft sampling for QA (lowered to fit qa.max_images)
    qa_width: int = Field(360, ge=90, le=1080, multiple_of=2)
    qa_min_frames_per_format: int = Field(3, ge=1, le=20)  # QA fails before the call if qa.max_images can't cover it
    max_overlap: float = Field(0.25, ge=0, le=1)  # share of a reel's source time another reel may reuse
    max_snap_s: float = Field(0.35, ge=0, le=2)  # how far snapping may move a cut to land on a beat
    hook_max_s: float = Field(2.5, gt=0, le=10)  # the hook must be over by then (spec eval)
    length_tolerance_s: float = Field(5.0, ge=0, le=60)  # 30 s target -> 25-35 s (spec eval)
    scout: AgentConfig = AgentConfig(model="claude-sonnet-5-5", effort="low", max_turns=3, max_images=48,
                                     max_usd=0.5)
    director: AgentConfig = AgentConfig(model="claude-opus-5-5", effort="high", max_turns=16, max_images=16,
                                        max_usd=2.0)
    colorist: AgentConfig = AgentConfig(model="claude-sonnet-5-5", max_turns=10, max_images=40, max_usd=0.75)
    cameraman: AgentConfig = AgentConfig(model="claude-sonnet-5-5", max_turns=12, max_images=40, max_usd=0.75)
    qa: AgentConfig = AgentConfig(model="claude-sonnet-5-5", max_turns=3, max_images=72, max_usd=0.5)
    crafter: AgentConfig = AgentConfig(model="claude-sonnet-5-5", max_turns=16, max_images=16, max_usd=1.0)
    asset_qa: AgentConfig = AgentConfig(model="claude-haiku-5-5", effort="low", max_turns=2, max_images=4,
                                       max_usd=.05, max_tokens=8000)


class RunConfig(BaseModel):
    """Defaults for `editz run` (each has a flag)."""

    model_config = ConfigDict(extra="forbid")

    length_s: float = Field(30.0, ge=5, le=600)
    reels: int = Field(1, ge=1, le=20)


InventionLevel = Literal["off", "low", "normal", "bold"]


class AuthoringConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    max_drafts_per_asset: int = Field(6, ge=1, le=30)
    max_previews_per_call: int = Field(12, ge=1, le=50)
    max_preview_seconds: float = Field(4.0, gt=0, le=10)
    preview_size: Annotated[str, StringConstraints(pattern=r"^[1-9]\d{1,3}x[1-9]\d{1,3}$")] = "540x960"
    max_render_s_per_preview: float = Field(20.0, gt=0, le=120)


class LibraryBudget(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    max_new_assets: int = Field(3, ge=0, le=24)
    max_new_per_kind: int = Field(2, ge=0, le=8)
    max_new_roles: int = Field(0, ge=0, le=3)
    max_usd_share: float = Field(0.35, gt=0, le=1)


class LibraryCost(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    transition_ms: float = Field(120.0, gt=0, le=1000)
    effect_ms: float = Field(40.0, gt=0, le=1000)
    filter_ms: float = Field(40.0, gt=0, le=1000)
    reel_filter_ms: float = Field(25.0, gt=0, le=1000)
    reel_duration_multiplier: float = Field(2.0, gt=0, le=10)


class LibraryConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    invent: InventionLevel = "low"
    invent_max: InventionLevel = "bold"
    max_bytes: int = Field(5 * 1024**3, ge=1, le=1024**4)
    digest_limit: int = Field(8, ge=1, le=30)
    authoring: AuthoringConfig = AuthoringConfig()
    budget: LibraryBudget = LibraryBudget()
    cost: LibraryCost = LibraryCost()

    @model_validator(mode="after")
    def _levels(self) -> "LibraryConfig":
        levels = ("off", "low", "normal", "bold")
        if levels.index(self.invent) > levels.index(self.invent_max):
            raise ValueError("library.invent must not exceed library.invent_max")
        return self


class FxConfig(BaseModel):
    """[fx]: the Tier 2 sandbox (spec §11). Agent-written Python runs only in the editz-fx image, never on the host."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    enabled: bool = False  # opt in: Tier 2 authoring and Tier 2 assets (`editz run --tier2` turns it on for a run)
    runtime: Literal["auto", "container", "docker", "podman"] = "auto"  # separate from [sdk] runtime
    image: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9._/-]{0,127}:[A-Za-z0-9._-]{1,64}$")] = "editz-fx:1"
    cpus: int = Field(2, ge=1, le=64)
    memory: Annotated[str, StringConstraints(pattern=r"^\d+[mgMG]$")] = "2g"
    pids: int = Field(128, ge=16, le=4096)  # processes/threads inside the sandbox (docker/podman --pids-limit, apple nproc)
    tmpfs_mb: int = Field(256, ge=16, le=4096)  # the only writable path besides /out
    timeout_s: int = Field(120, ge=5, le=3600)  # wall clock per sandbox run for previews and validation
    reel_timeout_s: int = Field(900, ge=5, le=7200)  # wall clock per sandbox run for a reel render
    chunk_frames: int = Field(48, ge=1, le=48)  # frames per .npy chunk
    cache_mb: int = Field(4096, ge=0, le=1024 * 1024)  # per project's cache/tier2 renders; least recently used go first


class RoleModels(BaseModel):
    """The model id a role's `model` alias maps to (sdk and claude-code runners)."""

    model_config = ConfigDict(extra="forbid")

    haiku: ModelId = "claude-haiku-5-5"
    sonnet: ModelId = "claude-sonnet-5-5"
    opus: ModelId = "claude-opus-5-5"


class RolesConfig(BaseModel):
    """[roles]: dynamic roles (spec §9). The Director may select up to `max_per_run` library roles per run, and
    draft new ones when [library.budget] max_new_roles allows (0 under invent=normal, 1 under bold)."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    enabled: bool = True
    max_per_run: int = Field(3, ge=0, le=3)
    max_usd_share: float = Field(0.25, gt=0, le=1)  # of [agents] max_usd_per_run, all role calls together
    allow_tier2: bool = False
    runner: RunnerName | None = None  # who runs role calls; default: the Director's runner
    interactive: Literal["auto", "session", "headless"] = "auto"  # see editz/agents/interactive.py
    digest_limit: int = Field(20, ge=0, le=20)  # roles offered to the Director
    effort: Effort = "medium"
    codex_model: ModelId | None = None
    models: RoleModels = RoleModels()


class SourceOverride(BaseModel):
    """[sources.<id>]: per-source overrides of what `editz probe` detects."""

    model_config = ConfigDict(extra="forbid")

    layout: Literal["raw", "eac", "equirect"] | None = None


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sources: dict[str, SourceOverride] = Field(default_factory=dict)
    sdk: SdkConfig = SdkConfig()
    paths: PathsConfig = PathsConfig()
    proxy: ProxyConfig = ProxyConfig()
    candidates: CandidatesConfig = CandidatesConfig()
    music: MusicConfig = MusicConfig()
    track: TrackConfig = TrackConfig()
    looks: LooksConfig = LooksConfig()
    text: TextConfig = TextConfig()
    output: OutputConfig = OutputConfig()
    reframe: ReframeConfig = ReframeConfig()
    camera: CameraConfig = CameraConfig()
    compose: ComposeConfig = ComposeConfig()
    placement: PlacementConfig = PlacementConfig()
    sfx: SfxConfig = SfxConfig()
    agents: AgentsConfig = AgentsConfig()
    run: RunConfig = RunConfig()
    library: LibraryConfig = LibraryConfig()
    fx: FxConfig = FxConfig()
    roles: RolesConfig = RolesConfig()
    platforms: dict[PlatformName, PlatformConfig] = Field(default_factory=dict, validate_default=True)

    @model_validator(mode="before")
    @classmethod
    def _moved_sizes(cls, data):
        """Frame sizes moved to [output.sizes] in Plan 5: say so instead of 'extra inputs are not permitted'."""
        if not isinstance(data, dict):
            return data
        tables = [("[reframe]", data.get("reframe"))] + [(f"[platforms.{n}]", p) for n, p in
                                                          (data.get("platforms") or {}).items()]
        for where, table in tables:
            if isinstance(table, dict) and ({"width", "height"} & set(table)):
                raise ValueError(f"{where} width/height moved to [output.sizes] (one size per format, e.g. "
                                 '"9:16" = "1080x1920"); an export\'s size is its format\'s size')
        return data

    @field_validator("platforms", mode="before")
    @classmethod
    def _merge_platform_defaults(cls, value):
        """[platforms.reels.safe_zone] top = 0.1 changes only that key; other platforms keep their defaults."""
        if not isinstance(value, dict):
            return value
        merged = {name: {**p, "safe_zone": dict(p["safe_zone"]),
                         "safe_zones": {a: dict(z) for a, z in p.get("safe_zones", {}).items()}}
                  for name, p in DEFAULT_PLATFORMS.items()}
        for name, p in value.items():
            if isinstance(p, PlatformConfig):
                p = p.model_dump()
            if not isinstance(p, dict):
                merged[name] = p
                continue
            base = merged.get(name, {})
            zone = {**base.get("safe_zone", {}), **(p.get("safe_zone") or {})}
            zones = {a: dict(z) for a, z in base.get("safe_zones", {}).items()}
            for a, z in (p.get("safe_zones") or {}).items():
                zones[a] = {**zones.get(a, {}), **(z.model_dump() if isinstance(z, SafeZone) else z)}
            if "aspects" in p:  # a platform's own format list drops the default zones of formats it no longer has
                keep = p["aspects"][1:] if isinstance(p["aspects"], list) else []
                zones = {a: z for a, z in zones.items() if a in keep}
            merged[name] = {**base, **p, "safe_zone": zone, "safe_zones": zones}
        return merged


def _repo_path(p: Path | None, default: str) -> Path:
    """Read REPO_ROOT at call time so tests can patch it."""
    if p is None:
        return REPO_ROOT / default
    p = p.expanduser()
    return p if p.is_absolute() else REPO_ROOT / p


def projects_root(cfg: Config) -> Path:
    """Where `editz new` creates projects."""
    return _repo_path(cfg.paths.projects_dir, "projects")


def music_root(cfg: Config) -> Path:
    """The music library (music.json + tracks)."""
    return _repo_path(cfg.paths.music_dir, "music")


def models_root(cfg: Config) -> Path:
    """Downloaded model weights (YOLO)."""
    return _repo_path(cfg.paths.models_dir, "models")


def luts_root(cfg: Config) -> Path:
    """The look library: <name>.cube + <name>.json pairs."""
    return _repo_path(cfg.paths.luts_dir, "luts")


def fonts_root(cfg: Config) -> Path:
    """The font library: synced and user fonts plus fonts.json."""
    return _repo_path(cfg.paths.fonts_dir, "fonts")


def graphics_root(cfg: Config) -> Path:
    """Your own graphic templates (editz.graphics); the built-in ones ship with editz."""
    return _repo_path(cfg.paths.graphics_dir, "graphics")


def library_root(cfg: Config) -> Path:
    """The same XDG library on macOS/Linux, with explicit environment/config overrides."""
    env = os.environ.get("EDITZ_LIBRARY")
    if env:
        return Path(env).expanduser().resolve()
    if cfg.paths.library_dir is not None:
        return _repo_path(cfg.paths.library_dir, "library")
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg and Path(xdg).is_absolute() else Path.home() / ".local/share"
    return base / "editz/library"


def find_config_path() -> Path | None:
    """EDITZ_CONFIG (must exist), then ./config.toml, then <repo root>/config.toml."""
    env = os.environ.get("EDITZ_CONFIG")
    if env:
        p = Path(env).expanduser()
        if not p.is_file():
            raise FileNotFoundError(f"EDITZ_CONFIG points at a missing file: {p}")
        return p
    for candidate in (Path("config.toml"), REPO_ROOT / "config.toml"):
        if candidate.is_file():
            return candidate
    return None


def load_config(path: Path | None = None) -> Config:
    if path is None:
        path = find_config_path()
        if path is None:
            return Config()
    elif not path.exists():
        return Config()
    with path.open("rb") as f:
        return Config.model_validate(tomllib.load(f))


def configured_prices(cfg: Config) -> dict[str, ModelPrice]:
    """The prices the user wrote in config.toml ([agents.prices]); empty when the table is the built-in default.
    Subscription runners (claude-code, codex) bill nothing per call, so only a price the user chose makes editz
    estimate dollars for them."""
    return cfg.agents.prices if "prices" in cfg.agents.model_fields_set else {}
