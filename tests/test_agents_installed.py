"""editz installed elsewhere than a checkout: a relocated package (as a wheel installs it) and a standalone-style
`editz` executable. Ported from the independent review (P4-I1, I2, I3) plus the frozen-entrypoint acceptance:
role definitions come from package resources, exports go to the workspace (merged, never into the package), and
the MCP server starts through `<editz> mcp-serve` (the --selftest contract)."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from editz.agents.defs import AGENTS

SOURCE = Path(__file__).resolve().parent.parent / "editz"


@pytest.fixture
def installed(tmp_path):
    site = tmp_path / "venv" / "lib" / "site-packages"
    site.mkdir(parents=True)
    shutil.copytree(SOURCE, site / "editz", ignore=shutil.ignore_patterns("__pycache__"))
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    return site, workspace


def query(installed, code, env=None):
    site, workspace = installed
    p = subprocess.run([sys.executable, "-c", code], cwd=workspace, capture_output=True, text=True, timeout=60,
                       env={**os.environ, "PYTHONPATH": str(site), "PYTHONDONTWRITEBYTECODE": "1", **(env or {})})
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout)


def test_installed_codex_launcher_points_to_existing_role_files(installed, tmp_path):
    out = query(installed, '''import json
from pathlib import Path
from editz.cli_agents import codex_session_argv
args = codex_session_argv("codex")
paths = [json.loads(a.split("=", 1)[1]) for a in args if ".config_file=" in a]
print(json.dumps({"paths": paths, "missing": [p for p in paths if not Path(p).is_file()]}))
''', {"XDG_CACHE_HOME": str(tmp_path / "cache")})
    assert len(out["paths"]) == len(AGENTS) and not out["missing"]
    assert all(Path(p).is_relative_to(tmp_path / "cache") for p in out["paths"])


def test_export_defs_targets_the_workspace_not_the_package(installed):
    out = query(installed, '''import json
from pathlib import Path
from typer.testing import CliRunner
from editz.cli import app
r = CliRunner().invoke(app, ["agents", "export-defs"])
assert r.exit_code == 0, r.output
print(json.dumps([str(p.resolve()) for p in Path.cwd().glob(".codex/agents/*")]))
''')
    _, workspace = installed
    assert len(out) == len(AGENTS) and all(Path(p).is_relative_to(workspace.resolve()) for p in out)


def test_explicit_installed_mcp_export_is_not_overwritten(installed):
    out = query(installed, '''import json, sys
from pathlib import Path
from typer.testing import CliRunner
from editz.cli import app
r = CliRunner().invoke(app, ["agents", "export-defs", "--mcp-json", ".mcp.json"])
assert r.exit_code == 0, r.output
print(json.dumps({"actual": json.loads(Path(".mcp.json").read_text())["mcpServers"]["editz_scout"],
                  "python": sys.executable}))
''')
    assert out["actual"]["command"] == out["python"]
    assert out["actual"]["args"] == ["-m", "editz", "mcp-serve", "--interactive", "--agent", "scout"]


def test_export_defs_preserves_unrelated_workspace_mcp_servers(installed):
    out = query(installed, '''import json
from pathlib import Path
from typer.testing import CliRunner
from editz.cli import app
Path(".mcp.json").write_text(json.dumps({"mcpServers": {"unrelated": {"command": "existing-server"}}, "x": 1}))
r = CliRunner().invoke(app, ["agents", "export-defs"])
assert r.exit_code == 0, r.output
print(json.dumps(json.loads(Path(".mcp.json").read_text())))
''')
    assert out["mcpServers"]["unrelated"] == {"command": "existing-server"} and out["x"] == 1
    assert list(out["mcpServers"])[0] == "unrelated" and "editz_qa" in out["mcpServers"]


def test_the_installed_package_passes_the_mcp_selftest(installed):
    out = query(installed, '''import json, subprocess, sys
p = subprocess.run([sys.executable, "-m", "editz", "mcp-serve", "--selftest"], capture_output=True, text=True,
                   timeout=60)
print(p.stdout.strip().splitlines()[-1])
''')
    assert out["ok"] and set(out["agents"]) == set(AGENTS)


def test_a_standalone_editz_executable_starts_its_own_mcp_server(tmp_path, monkeypatch):
    """What the Nuitka binary does: sys.argv[0] is the `editz` executable and `-m` is unavailable, so the server
    must be started as `<that executable> mcp-serve ...` (here a stand-in script with the same CLI)."""
    from editz import selfexe
    from editz.agents import external
    from editz.agents.mcpserve import selftest

    exe = tmp_path / "bin" / "editz"
    exe.parent.mkdir()
    exe.write_text(f"#!{sys.executable}\nimport sys\nsys.path.insert(0, {str(SOURCE.parent)!r})\n"
                   "from editz.cli import app\napp(prog_name='editz')\n")
    exe.chmod(0o755)
    monkeypatch.setattr(selfexe, "FROZEN", True)
    monkeypatch.setattr(sys, "argv", [str(exe), "agents", "check"])
    assert external.server_command(tmp_path)[0] == str(exe.resolve())
    result = selftest()
    assert result["ok"], result
