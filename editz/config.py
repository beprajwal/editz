import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel


class SdkConfig(BaseModel):
    runtime: Literal["container", "docker"] = "container"
    image: str = "editz-sdk:3.1.5"
    cpus: int = 8
    memory: str = "16g"
    gl: Literal["xvfb", "egl"] = "xvfb"


class Config(BaseModel):
    sdk: SdkConfig = SdkConfig()


def load_config(path: Path | None = None) -> Config:
    path = path or Path("config.toml")
    if not path.exists():
        return Config()
    with path.open("rb") as f:
        return Config.model_validate(tomllib.load(f))
