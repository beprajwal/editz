import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

import editz

ROOT = Path(__file__).resolve().parent.parent

REQUIRED = [
    "editz/_assets/container/Containerfile",
    "editz/_assets/container/entrypoint.sh",
    "editz/_assets/container/.dockerignore",
    "editz/_assets/container/shims/Makefile",
    "editz/_assets/container/shims/ins_probe.cc",
    "editz/_assets/container/shims/ins_stitch_frames.cc",
    "editz/_assets/container/shims/ins_telemetry.cc",
    "editz/_assets/container/shims/mediasdk_names.h",
    "editz/_assets/container/shims/shim_common.h",
    "editz/_assets/config.toml",
    "editz/agents/prompts/_common.md",
    "editz/agents/prompts/director.md",
    "editz/agents/prompts/scout.md",
]


def test_wheel_and_sdist_contain_runtime_assets(tmp_path: Path):
    if not (ROOT / "pyproject.toml").is_file():
        pytest.skip("not a source checkout")
    uv = subprocess.run(["uv", "--version"], capture_output=True)
    if uv.returncode != 0:
        pytest.skip("uv not available")
    out = tmp_path / "dist"
    subprocess.run(["uv", "build", "--out-dir", str(out), str(ROOT)], check=True, capture_output=True)
    wheel = next(out.glob("editz-*.whl"))
    sdist = next(out.glob("editz-*.tar.gz"))
    assert f"editz-{editz.__version__}-" in wheel.name
    names = set(zipfile.ZipFile(wheel).namelist())
    missing = [r for r in REQUIRED if r not in names]
    assert not missing, missing
    assert not any("vendor" in n for n in names)
    import tarfile

    snames = tarfile.open(sdist).getnames()
    assert not any("/vendor/" in n for n in snames)
    assert any(n.endswith("container/Containerfile") for n in snames)
