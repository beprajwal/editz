import os
import tomllib
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, PositiveInt, StringConstraints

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

    projects_dir: Path | None = None  # default: <repo root>/projects; relative paths are relative to the repo root


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sdk: SdkConfig = SdkConfig()
    paths: PathsConfig = PathsConfig()


def projects_root(cfg: Config) -> Path:
    """Where `editz new` creates projects. Read REPO_ROOT at call time so tests can patch it."""
    p = cfg.paths.projects_dir
    if p is None:
        return REPO_ROOT / "projects"
    p = p.expanduser()
    return p if p.is_absolute() else REPO_ROOT / p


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
