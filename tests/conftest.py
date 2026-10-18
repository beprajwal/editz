import pytest

import editz.config as config_mod


@pytest.fixture(autouse=True)
def _isolate_config(monkeypatch, tmp_path):
    """No test may pick up the developer's EDITZ_CONFIG or the repo's config.toml."""
    monkeypatch.delenv("EDITZ_CONFIG", raising=False)
    monkeypatch.setattr(config_mod, "REPO_ROOT", tmp_path / "no-repo")
