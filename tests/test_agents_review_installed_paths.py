"""Relocate the prototype package as a wheel install would; no Codex launch or writes to installed packages."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from editz.agents.binding import AGENTS

SOURCE = Path(__file__).resolve().parents[1] / "editz"

@pytest.fixture
def installed(tmp_path):
    site = tmp_path / 'venv' / 'lib' / 'python3.12' / 'site-packages'
    site.mkdir(parents=True)
    shutil.copytree(SOURCE, site / 'editz', ignore=shutil.ignore_patterns('__pycache__'))
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    return site, workspace


def query(installed, code):
    site, workspace = installed
    p = subprocess.run([sys.executable, '-c', code], cwd=workspace, capture_output=True, text=True,
                       env={**os.environ, 'PYTHONPATH':str(site), 'PYTHONDONTWRITEBYTECODE':'1', 'XDG_CACHE_HOME':str(workspace / '.cache')}, timeout=15)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout)


def test_installed_codex_launcher_points_to_available_role_files(installed):
    out = query(installed, '''import json,tomllib
from pathlib import Path
from editz.cli_agents import codex_session_argv
args=codex_session_argv("codex")
paths=[args[i+1].split("=",1)[1] for i,v in enumerate(args) if v=="-c" and ".config_file=" in args[i+1]]
print(json.dumps([json.loads(p) for p in paths if not Path(json.loads(p)).is_file()]))
''')
    assert not out, f'installed launcher references missing agent roles: {out}'


def test_export_defs_targets_workspace_not_package_directory(installed):
    out = query(installed, '''import json
from pathlib import Path
from typer.testing import CliRunner
from editz.cli import app
r=CliRunner().invoke(app,["agents","export-defs"])
assert r.exit_code == 0, r.output
print(json.dumps([str(p.resolve()) for p in Path.cwd().glob(".codex/agents/*")]))
''')
    _, workspace = installed
    assert len(out) == len(AGENTS) and all(Path(p).is_relative_to(workspace) for p in out), f'export-defs writes into installation instead of current workspace: {out}'


def test_explicit_installed_mcp_export_is_not_overwritten(installed):
    out = query(installed, '''import json,sys
from pathlib import Path
from typer.testing import CliRunner
from editz.cli import app
r=CliRunner().invoke(app,["agents","export-defs","--mcp-json",".mcp.json"])
assert r.exit_code == 0, r.output
servers=json.loads(Path(".mcp.json").read_text())["mcpServers"]
print(json.dumps({"actual":servers["editz_scout"],"python":sys.executable}))
''')
    assert out['actual']['command'] == out['python'], f'--mcp-json promised this install, then export overwrote it: {out}'


def test_export_defs_preserves_unrelated_workspace_mcp_servers(installed):
    out = query(installed, '''import json
from pathlib import Path
from typer.testing import CliRunner
from editz.cli import app
Path(".mcp.json").write_text(json.dumps({"mcpServers":{"unrelated":{"command":"existing-server"}}}))
r=CliRunner().invoke(app,["agents","export-defs"])
assert r.exit_code == 0, r.output
print(json.dumps(json.loads(Path(".mcp.json").read_text())))
''')
    assert 'unrelated' in out['mcpServers'], f'export-defs erased preexisting MCP server config: {out}'
