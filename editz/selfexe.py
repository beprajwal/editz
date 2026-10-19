"""How editz starts itself (e.g. `editz mcp-serve` for an agent CLI to launch), from source and as the standalone
binary alike. One helper, so nothing assumes `python -m <module>` works (it doesn't in a Nuitka binary, where
sys.executable is the editz binary itself)."""
import os
import shutil
import sys

# Nuitka sets __compiled__ in every compiled module; other freezers set sys.frozen.
FROZEN = "__compiled__" in globals() or bool(getattr(sys, "frozen", False))


def editz_argv() -> list[str]:
    """The command that runs this editz: frozen -> the binary (argv[0], resolved through PATH when bare);
    from source or a venv -> this interpreter with `-m editz` (editz/__main__.py)."""
    if FROZEN:
        exe = sys.argv[0] if os.sep in sys.argv[0] else (shutil.which(sys.argv[0]) or sys.argv[0])
        return [os.path.realpath(exe)]
    return [sys.executable, "-m", "editz"]
