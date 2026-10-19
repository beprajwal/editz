"""No test may depend on this machine: no developer home or scratch paths baked into tests/ (they pass locally and
fail in CI). Pieces are joined below so this file doesn't match itself."""
import re
from pathlib import Path

BAD = [re.compile("/Users/" + r"(?!me/)\w"), re.compile("/private/" + "tmp"), re.compile("/tmp/" + "editz"),
       re.compile("editz-codex-" + "review"), re.compile("editz-wt-" + r"\d")]


def test_tests_hold_no_machine_local_paths():
    found = []
    for path in sorted(Path(__file__).parent.rglob("*.py")):
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            code = line.split(" # ")[0]  # a path in a trailing comment is only prose
            if any(b.search(code) for b in BAD):
                found.append(f"{path.name}:{n}: {line.strip()[:90]}")
    assert not found, "\n".join(found)
