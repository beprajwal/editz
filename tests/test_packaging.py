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
    "editz/_assets/container/fx/Containerfile",
    "editz/_assets/container/fx/fxhost.py",
    "editz/_assets/container/fx/requirements.txt",
    "editz/_assets/config.toml",
    # the agents' prompts, and the interactive-session files export-defs writes into a workspace
    *[f"editz/agents/prompts/{n}.md" for n in ("_common", "scout", "director", "crafter", "colorist_base",
                                              "colorist_look", "cameraman", "qa", "asset_review")],
    "editz/agents/session/SKILL.md",
    "editz/agents/session/AGENTS.md",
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


def test_an_installed_wheel_serves_mcp_and_exports_the_session_files(tmp_path: Path):
    """The wheel, unpacked away from the checkout (deps come from this environment): `editz mcp-serve --selftest`
    works through selfexe.editz_argv(), and `export-defs --check` accepts what `export-defs` wrote into a
    workspace: specialist subagents and roles, .mcp.json, the /editz-reel skill and AGENTS.md."""
    import json
    import os

    if not (ROOT / "pyproject.toml").is_file() or subprocess.run(["uv", "--version"], capture_output=True).returncode:
        pytest.skip("needs a source checkout and uv")
    dist, target, work = tmp_path / "dist", tmp_path / "site", tmp_path / "workspace"
    work.mkdir()
    subprocess.run(["uv", "build", "--wheel", "--out-dir", str(dist), str(ROOT)], check=True, capture_output=True)
    wheel = next(dist.glob("editz-*.whl"))
    with zipfile.ZipFile(wheel) as z:
        z.extractall(target)
    here = [p for p in sys.path if p.endswith("site-packages")]  # typer, pydantic, ... (not editz: the target wins)
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(target), *here]), "PYTHONDONTWRITEBYTECODE": "1"}

    def run(*args):
        return subprocess.run([sys.executable, "-m", "editz", *args], cwd=work, env=env, capture_output=True,
                              text=True, timeout=240)

    where = subprocess.run([sys.executable, "-c", "import editz, json; print(editz.__file__)"], cwd=work, env=env,
                           capture_output=True, text=True).stdout.strip()
    assert Path(where).is_relative_to(target), where  # really the wheel's copy
    r = run("mcp-serve", "--selftest")
    assert r.returncode == 0 and json.loads(r.stdout.strip().splitlines()[-1])["ok"] is True, r.stdout + r.stderr
    (work / "AGENTS.md").write_text("# Mine\n\nKeep my rules.\n")
    assert run("agents", "export-defs").returncode == 0
    assert run("agents", "export-defs", "--check").returncode == 0
    for rel in (".mcp.json", ".claude/skills/editz-reel/SKILL.md", ".claude/agents/editz-qa.md",
                ".codex/agents/editz-scout.toml"):
        assert (work / rel).is_file(), rel
    agents_md = (work / "AGENTS.md").read_text()
    assert "Keep my rules." in agents_md and "editz agents in a Codex session" in agents_md
    assert run("agents", "export-defs").returncode == 0 and (work / "AGENTS.md").read_text() == agents_md  # idempotent
