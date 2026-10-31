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
import editz.beats as beats_mod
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
    cfg.write_text(f'[music]\nbeat_backend = "editz"\n[paths]\nprojects_dir = "{tmp_path / "projects"}"\nluts_dir = "{work / "luts"}"\n'
                   f'music_dir = "{work / "music"}"\nmodels_dir = "{work / "models"}"\nfonts_dir = "{work / "fonts"}"\n'
                   f'library_dir = "{work / "library"}"\n')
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


def test_graphics_renderer_is_bundled(cli):
    # resvg-py is a native extension: the binary must import it and render with it (doctor renders a probe SVG)
    out = cli("doctor", ok=False).stdout
    assert "[ok  ] SVG renderer (resvg)" in out, out
    assert "[ok  ] graphic templates" in out, out
    listing = cli("graphics", "list").stdout
    assert "lower-third" in listing and "[built-in]" in listing, listing


def test_schema_plan(cli):
    assert "ClipPlan" in cli("schema", "plan").stdout


def test_synth_sound_renders_in_the_binary(cli, tmp_path: Path):
    # the sound patches are package data and the synth is NumPy only: same samples as the Python install
    out = tmp_path / "whoosh.wav"
    stats = json.loads(cli("library", "preview", "whoosh-air@1", "-o", str(out)).stdout.splitlines()[-1])
    assert stats["samples"] == 28800 and stats["true_peak_db"] <= -1.0 and out.read_bytes()[:4] == b"RIFF"
    assert "whoosh-air@1" in cli("library", "list", "--kind", "sound").stdout


def test_packaged_assets_are_bundled(cli):
    # the agent prompts are read through importlib.resources; `agents check` loads them all
    r = cli("agents", "check", ok=False)
    assert "Traceback" not in r.stdout + r.stderr


@needs_ffmpeg
def test_beats_in_the_binary_match_the_python_install(cli, tmp_path: Path):
    """The binary and the Python install run the same numpy backend: same backend, analysis version and grid."""
    import sys

    track = click_track(tmp_path / "click.wav", bpm=120.0, seconds=16.0, drop_at=8.0)
    data = json.loads(cli("beats", str(track)).stdout)
    assert abs(data["bpm"] - 120.0) <= 0.5 and len(data["beats"]) > 25

    ref = tmp_path / "ref"  # a separate, explicit config and fresh dirs: nothing shared with the checkout or the binary
    ref.mkdir()
    cfg = ref / "config.toml"
    cfg.write_text(f'[music]\nbeat_backend = "editz"\n[paths]\nmusic_dir = "{ref / "music"}"\n'
                   f'projects_dir = "{ref / "projects"}"\nluts_dir = "{ref / "luts"}"\nmodels_dir = "{ref / "models"}"\n'
                   f'fonts_dir = "{ref / "fonts"}"\n')
    r = subprocess.run([sys.executable, "-m", "editz", "beats", str(track)], cwd=ref,
                       env={**os.environ, "EDITZ_CONFIG": str(cfg)}, capture_output=True, text=True, check=True)
    expected = json.loads(r.stdout)
    assert (data["backend"], data["version"]) == (expected["backend"], expected["version"]) == ("editz", beats_mod.ANALYSIS_VERSION)
    for key in ("bpm", "beats", "downbeats", "drops"):
        assert data[key] == pytest.approx(expected[key], abs=0.005), key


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


def test_mcp_serve_selftest_is_mandatory(cli):
    """Plan 4: `editz-bin mcp-serve --selftest` must exist and pass (it starts the binary again as an MCP server for
    all five agents, over stdio, from a temp dir outside the checkout). A missing command is a failure, not a skip:
    this is part of the release validation, so a binary that can't serve MCP is never published."""
    assert "mcp-serve" in cli("--help").stdout, "this binary has no `mcp-serve` command"
    r = cli("mcp-serve", "--selftest")
    data = json.loads(r.stdout.strip().splitlines()[-1])
    assert data["ok"] is True and sorted(data["agents"]) == ["cameraman", "colorist", "director", "qa", "scout"]


def test_export_defs_from_the_binary_writes_the_session_files(cli, tmp_path: Path):
    """The prompts and the /editz-reel skill + AGENTS.md block are package data: the binary must carry them."""
    work = tmp_path / "workspace"
    work.mkdir()
    cli("agents", "export-defs", "--root", str(work))
    cli("agents", "export-defs", "--root", str(work), "--check")
    for rel in (".mcp.json", "AGENTS.md", ".claude/skills/editz-reel/SKILL.md", ".claude/agents/editz-director.md",
                ".codex/agents/editz-qa.toml"):
        assert (work / rel).is_file(), rel
    server = json.loads((work / ".mcp.json").read_text())["mcpServers"]["editz_scout"]
    assert Path(server["command"]).name == "editz-bin" and server["args"][:1] == ["mcp-serve"]


def test_tier2_is_reported_without_failing(cli):
    """The binary never runs agent code: it reports Tier 2 (unavailable without a working editz-fx sandbox) and the
    report itself never fails."""
    out = cli("doctor", ok=False).stdout
    tier2 = [line for line in out.splitlines() if "Tier 2" in line]
    assert tier2 and tier2[0].startswith("[ok  ]"), out
