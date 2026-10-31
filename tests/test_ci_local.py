"""ci-local.sh, offline (no real suites or containers): source identity, platform labels, runner exit status.

Ported from the independent review's fixtures. One adaptation: the fake uv edits the LIVE checkout (named by $LIVE)
while it runs, because the suites themselves run in a frozen copy and so cannot see (or be changed by) such edits.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest
from sandbox import python_env


SOURCE = Path(__file__).resolve().parent.parent / "scripts" / "ci-local.sh"
GIT = shutil.which("git")


def call(*args, cwd, env=None):
    return subprocess.run(args, cwd=cwd, env=env, text=True, capture_output=True, check=True)


def write_exe(path, text):
    path.write_text("#!/usr/bin/env bash\nset -eu\n" + text)
    path.chmod(0o755)


@pytest.fixture
def ci(tmp_path):
    repo = tmp_path / "repo"
    scripts = repo / "scripts"
    scripts.mkdir(parents=True)
    shutil.copyfile(SOURCE, scripts / "ci-local.sh")
    (repo / ".gitignore").write_text("build/\n")
    (repo / "install.sh").write_text("#!/usr/bin/env bash\n")
    (repo / "source-identity").write_text("commit A\n")
    call(GIT, "init", "-q", cwd=repo)
    call(GIT, "config", "user.email", "fixture@example.invalid", cwd=repo)
    call(GIT, "config", "user.name", "Offline CI fixture", cwd=repo)
    call(GIT, "add", ".", cwd=repo)
    call(GIT, "commit", "-qm", "fixture A", cwd=repo)
    sha_a = call(GIT, "rev-parse", "HEAD", cwd=repo).stdout.strip()
    (repo / "source-identity").write_text("commit B\n")
    call(GIT, "commit", "-qam", "fixture B", cwd=repo)
    sha_b = call(GIT, "rev-parse", "HEAD", cwd=repo).stdout.strip()
    call(GIT, "checkout", "-q", "--detach", sha_a, cwd=repo)

    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    write_exe(fakebin / "uname", 'case "$1" in -s) echo "$FAKE_OS" ;; -m) echo "$FAKE_ARCH" ;; *) exit 99 ;; esac\n')
    write_exe(fakebin / "shellcheck", '''
if [ -n "${SWITCH_TO:-}" ]; then "$REAL_GIT" checkout -q --detach "$SWITCH_TO"; fi
exit 0
''')
    write_exe(fakebin / "uv", '''
if [ "$1" = sync ]; then exit 0; fi
if [ "$1" != run ] || [ "$2" != pytest ]; then exit 99; fi
if [ "${EDIT_DURING_TEST:-0}" = 1 ]; then
  if [ ! -e "$LIVE/build/ci-local/first-test" ]; then
    touch "$LIVE/build/ci-local/first-test"
    printf 'uncommitted test source\\n' > "$LIVE/source-identity"
  else
    "$REAL_GIT" -C "$LIVE" checkout -- source-identity
  fi
fi
cat source-identity >> "$LIVE/build/ci-local/actual-tested-source"
if [ "${EDITZ_SANDBOX_TESTS:-}" = 1 ]; then echo "$EDITZ_CONTAINER $*" >> "$LIVE/build/ci-local/sandbox-runs"; fi
printf '3 passed in 0.01s\\n'
''')
    write_exe(fakebin / "container", '''
if [ "$1" = build ]; then echo "$*" >> "$LIVE/build/ci-local/sandbox-builds"; exit "${BUILD_EXIT:-0}"; fi
out=""; src=""; label=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    -e) shift; label="${1#LABEL=}" ;;
    -v) shift; case "$1" in *:/src:ro) src="${1%:/src:ro}" ;; *:/out) out="${1%:/out}" ;; esac ;;
  esac
  shift
done
[ -n "$out" ] && [ -n "$src" ] && [ -n "$label" ]
cp "$src/source-identity" "$out/actual-container-source"
printf 'suite\\t%s-core\\tok\\t3 passed, 0 failed, 0 skipped\\t\\nsuite\\t%s-agents\\tok\\t3 passed, 0 failed, 0 skipped\\t\\n' "$label" "$label" > "$out/tests-$label.tsv"
exit "${CONTAINER_EXIT:-0}"
''')
    env = dict(os.environ, PATH=f"{fakebin}:{os.environ['PATH']}", REAL_GIT=GIT, **python_env(),
               FAKE_OS="Linux", FAKE_ARCH="arm64", LIVE=str(repo), EDITZ_UV=str(fakebin / "uv"),
               EDITZ_CONTAINER="container", EDITZ_SHELLCHECK=str(fakebin / "shellcheck"))
    # Prevent caller overrides from changing the meaning of a fixture.
    for name in ("SWITCH_TO", "EDIT_DURING_TEST", "CONTAINER_EXIT", "EDITZ_SANDBOX_RUNTIMES", "BUILD_EXIT"):
        env.pop(name, None)
    return repo, env, sha_a, sha_b


def run_ci(ci, *args, **overrides):
    repo, env, _, _ = ci
    proc = subprocess.run(["/bin/bash", "scripts/ci-local.sh", *args], cwd=repo,
                          env={**env, **overrides}, text=True, capture_output=True, timeout=10)
    result_path = repo / "build/ci-local/results.json"
    result = json.loads(result_path.read_text()) if result_path.exists() else None
    return proc, result


def test_successful_fake_container_is_recognized(ci):
    proc, result = run_ci(ci, "--linux")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert result["ok"]
    assert len(result["steps"]) == 3


def test_linux_snapshot_matches_recorded_commit_after_head_changes(ci):
    repo, _, sha_a, sha_b = ci
    proc, result = run_ci(ci, "--linux", SWITCH_TO=sha_b)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert result["sha"] == sha_a
    claimed_source = call(GIT, "show", f"{result['sha']}:source-identity", cwd=repo).stdout
    actual_source = (repo / "build/ci-local/actual-container-source").read_text()
    assert actual_source == claimed_source, (
        f"manifest is clean/PASS for {sha_a[:7]} ({claimed_source.strip()}), "
        f"but container tested {sha_b[:7]} ({actual_source.strip()})"
    )


def test_macos_suites_are_isolated_from_live_source_edits(ci):
    repo, _, sha_a, _ = ci
    proc, result = run_ci(ci, "--macos", FAKE_OS="Darwin", EDIT_DURING_TEST="1")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert result["ok"] and result["sha"] == sha_a and not result["dirty"]
    assert call(GIT, "status", "--porcelain", cwd=repo).stdout == ""
    observed = (repo / "build/ci-local/actual-tested-source").read_text()
    assert observed == "commit A\ncommit A\n", (
        f"Both initial/final trees are clean at the claimed SHA, but suites tested: {observed!r}"
    )


def test_intel_macos_is_not_reported_as_arm64(ci):
    proc, result = run_ci(ci, "--macos", FAKE_OS="Darwin", FAKE_ARCH="x86_64")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert result["host"] == "Darwin/x86_64"
    names = {s["name"] for s in result["steps"] if s["kind"] == "suite"}
    assert names == {"macos-x86_64-core", "macos-x86_64-agents"}, names


def test_container_failure_is_not_lost_after_success_rows(ci):
    proc, result = run_ci(ci, "--linux", CONTAINER_EXIT="17")
    assert proc.returncode != 0 and not result["ok"], (
        f"container exited 17 but orchestrator exited {proc.returncode}: {proc.stdout}"
    )


def test_sandbox_suite_builds_editz_fx_and_runs_the_sandbox_marker_per_runtime(ci):
    repo = ci[0]
    proc, result = run_ci(ci, "--linux", "--sandbox", EDITZ_SANDBOX_RUNTIMES="container")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    suites = {s["name"]: s for s in result["steps"] if s["kind"] == "suite"}
    assert suites["sandbox-container-linux-arm64"]["status"] == "ok"
    builds = (repo / "build/ci-local/sandbox-builds").read_text()
    assert "build --tag editz-fx:1 --file container/fx/Containerfile container/fx" in builds
    runs = (repo / "build/ci-local/sandbox-runs").read_text()
    assert runs.startswith("container run pytest") and "-m sandbox" in runs


def test_sandbox_suite_fails_when_the_image_does_not_build(ci):
    proc, result = run_ci(ci, "--linux", "--sandbox", EDITZ_SANDBOX_RUNTIMES="container", BUILD_EXIT="1")
    assert proc.returncode != 0 and not result["ok"]
    assert any(s["name"] == "sandbox-container-linux-arm64" and s["status"] == "fail" for s in result["steps"])
