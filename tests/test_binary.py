"""Smoke tests for the standalone binary: EDITZ_BIN=<editz-bin or its dist dir> pytest -m binary.

Every command runs from a temp directory (never the checkout) with a temp config, so repo files cannot mask an
asset the binary failed to bundle. Fixtures are built in-process; only the commands under test run in the binary."""
import json
import os
import subprocess
from pathlib import Path

import pytest
from media import click_track, equirect_clip, install_proxy, needs_ffmpeg, new_project, write_telemetry

import editz
from editz.candidates import load_candidates
from editz.config import Config

pytestmark = pytest.mark.binary

_BIN = os.environ.get("EDITZ_BIN", "")


def _exe() -> Path | None:
    if not _BIN:
        return None
    p = Path(_BIN)
    return p / "editz-bin" if p.is_dir() else p


if _exe() is None or not _exe().is_file():
    pytest.skip("set EDITZ_BIN to the built editz-bin (or its dist dir)", allow_module_level=True)

SUNSET_KTM_MS = 1_791_805_500_000
WARM = {"name": "warm-film", "tags": ["warm"], "colour": {"eq": {"contrast": 1.1, "saturation": 1.15}},
        "finish": {"grain": 8, "vignette": 0.4}}


@pytest.fixture
def cli(tmp_path: Path):
    work = tmp_path / "run"
    work.mkdir()
    cfg = work / "config.toml"
    cfg.write_text(f'[paths]\nprojects_dir = "{tmp_path / "projects"}"\nluts_dir = "{work / "luts"}"\n'
                   f'music_dir = "{work / "music"}"\nmodels_dir = "{work / "models"}"\nfonts_dir = "{work / "fonts"}"\n')
    env = {**os.environ, "EDITZ_CONFIG": str(cfg), "NO_COLOR": "1", "COLUMNS": "200"}

    def run(*args: str, ok: bool = True, cwd: Path = work) -> subprocess.CompletedProcess:
        r = subprocess.run([str(_exe()), *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=600)
        assert "Traceback" not in r.stdout + r.stderr, r.stdout + r.stderr
        if ok:
            assert r.returncode == 0, (args, r.stdout, r.stderr)
        return r

    run.work = work  # type: ignore[attr-defined]
    return run


def test_version_matches_the_package(cli):
    assert cli("--version").stdout.strip() == editz.__version__


def test_help_lists_commands(cli):
    out = cli("--help").stdout
    assert "candidates" in out and "doctor" in out


def test_doctor_does_not_crash(cli):
    r = cli("doctor", ok=False)
    assert r.returncode in (0, 1) and "config:" in r.stdout


def test_schema_plan(cli):
    assert "ClipPlan" in cli("schema", "plan").stdout


def test_packaged_assets_are_bundled(cli):
    # the agent prompts are read through importlib.resources; `agents check` loads them all
    r = cli("agents", "check", ok=False)
    assert "Traceback" not in r.stdout + r.stderr


@needs_ffmpeg
def test_beats_librosa_in_the_binary_match_the_python_install(cli, tmp_path: Path):
    """librosa/numba inside the binary must give the same grid as the normal Python install."""
    import sys

    track = click_track(tmp_path / "click.wav", bpm=120.0, seconds=16.0, drop_at=8.0)
    data = json.loads(cli("beats", str(track)).stdout)
    assert abs(data["bpm"] - 120.0) <= 0.5 and len(data["beats"]) > 25
    ref_dir = tmp_path / "ref"
    ref_dir.mkdir()
    ref = subprocess.run([sys.executable, "-m", "editz", "beats", str(track)], cwd=ref_dir, capture_output=True, text=True,
                         env={**os.environ, "EDITZ_CONFIG": ""}, check=True)
    expected = json.loads(ref.stdout)
    for key in ("bpm", "beats", "downbeats", "drops"):
        if key in expected:
            assert data[key] == pytest.approx(expected[key], abs=0.02), key


@needs_ffmpeg
def test_bake_lut(cli, tmp_path: Path):
    look = tmp_path / "look.json"
    look.write_text(json.dumps(WARM))
    out = json.loads(cli("bake-lut", str(look), "--json").stdout)
    assert Path(out["cube"]).is_file()


@needs_ffmpeg
def test_candidates_with_telemetry_parquet(cli, tmp_path: Path):
    project = new_project(tmp_path, "VID_20261012_101500_00_007.insv")
    sid = project.manifest.sources[0].id
    install_proxy(project, sid, equirect_clip(tmp_path / "eq.mp4"))
    write_telemetry(project, sid, gps_epoch_ms=SUNSET_KTM_MS)  # pyarrow/parquet round-trip inside the binary
    cli("candidates", "trip")
    result = load_candidates(project)
    assert result.sources[0].content_type == "action" and result.candidates
    assert result.candidates[0].out_s >= 9.5
    assert Config()  # config model still importable alongside


def test_mcp_selftest_when_available(cli):
    if "mcp-serve" not in cli("--help").stdout:
        pytest.skip("editz mcp-serve not in this build yet (Plan 4)")
    cli("mcp-serve", "--selftest")
