import pytest

import editz.config as config_mod
from agentfix import _agent_numeric_validation  # scoped, automatically restored legacy integration seam


@pytest.fixture(autouse=True)
def _isolate_config(monkeypatch, tmp_path):
    """No test may pick up the developer's EDITZ_CONFIG or the repo's config.toml."""
    monkeypatch.delenv("EDITZ_CONFIG", raising=False)
    monkeypatch.setattr(config_mod, "REPO_ROOT", tmp_path / "no-repo")
    # ... nor the developer's asset library (its roles would change the exported agent definitions)
    monkeypatch.delenv("EDITZ_LIBRARY", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))
    # Stable CLI output: no ANSI styling and no Rich line wrapping, whatever the CI/terminal environment.
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("TERM", "dumb")
    monkeypatch.setenv("COLUMNS", "200")
    for var in ("FORCE_COLOR", "CLICOLOR_FORCE", "GITHUB_ACTIONS"):
        monkeypatch.delenv(var, raising=False)
    # runtime = "auto" must not probe the host's container CLIs from unit tests; argv expectations assume apple/container.
    import editz.runtime as runtime_mod

    monkeypatch.setattr(runtime_mod, "_auto_selection", lambda: runtime_mod.Selection("container"))


@pytest.fixture(autouse=True)
def _no_real_sandbox(request, monkeypatch):
    """Unit tests never probe the host's container runtimes for Tier 2: availability is "unavailable" unless a
    test injects its own runner or is a real sandbox test (-m sandbox, EDITZ_SANDBOX_TESTS=1)."""
    if request.node.get_closest_marker("sandbox"):
        return
    import editz.tier2.sandbox as sandbox_mod

    monkeypatch.setattr(sandbox_mod, "tier2_status",
                        lambda fx, **kw: sandbox_mod.Tier2Status(False, "no sandbox in unit tests"))


@pytest.fixture(autouse=True)
def _no_agent_clis(monkeypatch):
    """No test may find the developer's own `claude` or `codex` login (runner auto-selection would use it)."""
    import os

    import editz.agents.select as select

    monkeypatch.setattr(select, "SYSTEM_PROBE", lambda: select.Probe(which=lambda name: None,
                                                                     environ=dict(os.environ)))



@pytest.fixture(autouse=True)
def _restore_binders():
    """A test may register a binding kind (editz/agents/binding.py); the registry is restored afterwards."""
    from editz.agents import binding

    binding.kinds()  # the stage modules' own kinds are registered first
    saved = dict(binding._KINDS)
    yield
    binding._KINDS.clear()
    binding._KINDS.update(saved)
