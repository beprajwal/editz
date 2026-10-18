import os
import tomllib
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, StringConstraints, field_validator, model_validator

REPO_ROOT = Path(__file__).resolve().parent.parent


class SdkConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    runtime: Literal["container", "docker"] = "container"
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
    model_config = ConfigDict(extra="forbid")

    safe_zone: SafeZone


# Defaults for 1080x1920 organic posts (no platform publishes these; see the plan's sources). The intersection
# is top 14%, bottom 22%, left 6%, right 15%, as in the spec.
DEFAULT_PLATFORMS: dict[str, dict] = {
    "reels": {"safe_zone": {"top": 0.12, "bottom": 0.20, "left": 0.05, "right": 0.12}},
    "shorts": {"safe_zone": {"top": 0.12, "bottom": 0.20, "left": 0.05, "right": 0.15}},
    "tiktok": {"safe_zone": {"top": 0.14, "bottom": 0.22, "left": 0.06, "right": 0.15}},
}
PlatformName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,31}$")]


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sdk: SdkConfig = SdkConfig()
    paths: PathsConfig = PathsConfig()
    proxy: ProxyConfig = ProxyConfig()
    candidates: CandidatesConfig = CandidatesConfig()
    music: MusicConfig = MusicConfig()
    track: TrackConfig = TrackConfig()
    looks: LooksConfig = LooksConfig()
    text: TextConfig = TextConfig()
    platforms: dict[PlatformName, PlatformConfig] = Field(default_factory=dict, validate_default=True)

    @field_validator("platforms", mode="before")
    @classmethod
    def _merge_platform_defaults(cls, value):
        """[platforms.reels.safe_zone] top = 0.1 changes only that key; other platforms keep their defaults."""
        if not isinstance(value, dict):
            return value
        merged = {name: {"safe_zone": dict(p["safe_zone"])} for name, p in DEFAULT_PLATFORMS.items()}
        for name, p in value.items():
            if isinstance(p, PlatformConfig):
                p = p.model_dump()
            if not isinstance(p, dict):
                merged[name] = p
                continue
            base = merged.get(name, {})
            zone = {**base.get("safe_zone", {}), **(p.get("safe_zone") or {})}
            merged[name] = {**base, **p, "safe_zone": zone}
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
