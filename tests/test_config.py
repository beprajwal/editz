from pathlib import Path

import pytest
from pydantic import ValidationError

from editz.config import Config, load_config


def test_defaults_when_file_missing(tmp_path: Path):
    cfg = load_config(tmp_path / "nope.toml")
    assert cfg == Config()
    assert cfg.sdk.runtime == "container"
    assert cfg.sdk.image == "editz-sdk:3.1.5"
    assert cfg.sdk.cpus == 8
    assert cfg.sdk.memory == "16g"
    assert cfg.sdk.gl == "xvfb"


def test_file_overrides_defaults(tmp_path: Path):
    p = tmp_path / "config.toml"
    p.write_text('[sdk]\nruntime = "docker"\ncpus = 4\ngl = "egl"\n')
    cfg = load_config(p)
    assert cfg.sdk.runtime == "docker"
    assert cfg.sdk.cpus == 4
    assert cfg.sdk.gl == "egl"
    assert cfg.sdk.memory == "16g"  # untouched default


def test_invalid_runtime_rejected(tmp_path: Path):
    p = tmp_path / "config.toml"
    p.write_text('[sdk]\nruntime = "podman"\n')
    with pytest.raises(ValidationError):
        load_config(p)
