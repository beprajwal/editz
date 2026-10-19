"""GitHub Actions is manual-only while local CI is the source of truth (scripts/ci-local.sh)."""
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

WORKFLOWS = sorted((Path(__file__).resolve().parent.parent / ".github" / "workflows").glob("*.yml"))
FORBIDDEN = {"push", "pull_request", "pull_request_target", "schedule", "release", "create"}


def _triggers(path: Path) -> set[str]:
    doc = yaml.safe_load(path.read_text())
    on = doc.get("on", doc.get(True))  # YAML 1.1 reads a bare `on:` key as the boolean True
    return set(on) if isinstance(on, dict) else {on} if isinstance(on, str) else set(on)


def test_there_are_workflows():
    assert {w.name for w in WORKFLOWS} >= {"ci.yml", "binary.yml", "release.yml"}


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_no_automatic_triggers(path: Path):
    triggers = _triggers(path)
    assert not triggers & FORBIDDEN, f"{path.name} would run automatically: {triggers & FORBIDDEN}"
    assert "workflow_dispatch" in triggers or triggers == {"workflow_call"}


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_runners_are_pinned(path: Path):
    assert "ubuntu-latest" not in path.read_text(), "pin ubuntu-24.04 (latest migrates to a newer release)"


def test_release_passes_one_ref_to_every_job():
    release = yaml.safe_load((WORKFLOWS[0].parent / "release.yml").read_text())
    assert release["jobs"]["binaries"]["with"]["ref"] == "${{ inputs.tag }}"
    checkout = next(step for step in release["jobs"]["release"]["steps"] if str(step.get("uses", "")).startswith("actions/checkout"))
    assert checkout["with"]["ref"] == "${{ inputs.tag }}"
    binary = yaml.safe_load((WORKFLOWS[0].parent / "binary.yml").read_text())
    checkout = next(step for step in binary["jobs"]["build"]["steps"] if str(step.get("uses", "")).startswith("actions/checkout"))
    assert checkout["with"]["ref"] == "${{ inputs.ref }}"
