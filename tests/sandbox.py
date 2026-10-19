"""Shared bits for tests that run the shell scripts under an isolated PATH."""
import sys


def python_env() -> dict[str, str]:
    """The scripts find their interpreter through EDITZ_PYTHON, because an isolated PATH hides a managed Python
    (uv's) on minimal hosts that have no system python3."""
    return {"EDITZ_PYTHON": sys.executable}
