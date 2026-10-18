import os
import tomllib
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, StringConstraints, model_validator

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


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sdk: SdkConfig = SdkConfig()
    paths: PathsConfig = PathsConfig()
    proxy: ProxyConfig = ProxyConfig()
    candidates: CandidatesConfig = CandidatesConfig()
    music: MusicConfig = MusicConfig()
    track: TrackConfig = TrackConfig()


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
