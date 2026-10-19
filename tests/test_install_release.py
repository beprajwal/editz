"""Offline regressions for the installer and tap publisher: no build, network access or publication."""
import hashlib
import json
import os
import shlex
import subprocess
import tarfile
from pathlib import Path

import pytest
from sandbox import python_env


ROOT = Path(__file__).resolve().parent.parent
TAG = "v0.1.1"
TARGET = "linux-x86_64"


def executable(path: Path, body: str):
    path.write_text("#!/bin/bash\n" + body + "\n")
    path.chmod(0o755)


@pytest.fixture
def sandbox(tmp_path):
    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    executable(fakebin / "uname", '[ "$1" = -s ] && echo Linux || echo x86_64')
    executable(fakebin / "ffmpeg", 'echo " .. ass V->V Render ASS"')
    executable(fakebin / "docker", "exit 0")
    # Only local file URLs may reach real curl. All HTTP(S) paths fail without making a request.
    executable(fakebin / "curl", '''
for arg in "$@"; do
  case "$arg" in http://*|https://*) echo "network blocked by fixture" >&2; exit 22 ;; esac
done
exec /usr/bin/curl "$@"
''')
    executable(fakebin / "gh", "exit 1")
    env = {
        "PATH": f"{fakebin}:/usr/bin:/bin",
        **python_env(),
        "HOME": os.environ["HOME"],
        "TMPDIR": str(tmp_path),
        "EDITZ_PREFIX": str(tmp_path / "prefix"),
        "EDITZ_TAP": "example/offline-test-tap",
        "EDITZ_REPO": "example/offline-test-source",
        "TEST_LOG": str(tmp_path / "commands.log"),
        "TEST_FORMULA": str(tmp_path / "rendered-formula.rb"),
    }
    return tmp_path, fakebin, env


def local_release(tmp_path: Path, body: str = "echo 0.1.1") -> str:
    name = f"editz-{TAG}-{TARGET}"
    package = tmp_path / "pkg" / name
    package.mkdir(parents=True)
    executable(package / "editz-bin", body)
    directory = tmp_path / "releases" / TAG
    directory.mkdir(parents=True)
    archive = directory / f"{name}.tar.gz"
    with tarfile.open(archive, "w:gz") as handle:
        handle.add(package, arcname=name)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    (directory / f"{name}.tar.gz.sha256").write_text(f"{digest}  {archive.name}\n")
    return (tmp_path / "releases").as_uri()


def run_installer(sandbox, *args, url=None):
    tmp_path, _, env = sandbox
    if url:
        env = {**env, "EDITZ_RELEASE_URL": url}
    return subprocess.run(
        ["/bin/bash", str(ROOT / "install.sh"), *args], cwd=tmp_path, env=env,
        capture_output=True, text=True, timeout=20,
    )


def test_relative_prefix_produces_a_working_entrypoint(sandbox):
    tmp_path, _, _ = sandbox
    result = run_installer(sandbox, "--version", TAG, "--prefix", "local", url=local_release(tmp_path))
    entrypoint = tmp_path / "local/bin/editz"
    assert result.returncode == 0, result.stdout + result.stderr
    assert entrypoint.exists(), (
        f"installer returned 0 but left dangling symlink to {os.readlink(entrypoint)!r}\n"
        + result.stdout + result.stderr
    )


def test_nonworking_binary_is_not_reported_as_success(sandbox):
    tmp_path, _, _ = sandbox
    url = local_release(tmp_path, 'echo "simulated dynamic-loader failure" >&2; exit 42')
    result = run_installer(sandbox, "--version", TAG, url=url)
    assert result.returncode != 0, (
        "editz-bin exited 42, but installer exited 0 and printed success\n" + result.stdout + result.stderr
    )


def test_latest_skips_prereleases(sandbox):
    _, fakebin, _ = sandbox
    releases = [
        {"tag_name": "editz-v0.2.0-rc1", "prerelease": True, "draft": False},
        {"tag_name": "editz-v0.1.1", "prerelease": False, "draft": False},
    ]
    executable(fakebin / "curl", "printf '%s\\n' " + shlex.quote(json.dumps(releases, indent=2)))
    result = run_installer(sandbox, "--dry-run")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "release v0.1.1 " in result.stdout, "latest selected the RC instead of stable:\n" + result.stdout


def test_tap_publication_preserves_prerelease_channel(sandbox):
    tmp_path, fakebin, env = sandbox
    dist = tmp_path / "dist"
    dist.mkdir()
    tag = "v0.2.0-rc1"
    for target in ("macos-arm64", "linux-arm64", "linux-x86_64"):
        name = f"editz-{tag}-{target}.tar.gz"
        (dist / name).write_bytes(b"fixture: not uploaded or unpacked")
        (dist / f"{name}.sha256").write_text("0" * 64 + f"  {name}\n")
    executable(fakebin / "gh", '''
printf 'gh %s\\n' "$*" >> "$TEST_LOG"
if [ "$1 $2" = "release view" ]; then exit 1; fi
exit 0
''')
    executable(fakebin / "git", '''
printf 'git %s\\n' "$*" >> "$TEST_LOG"
if [ "$1" = init ]; then mkdir -p repo; fi
if [ "$1" = fetch ]; then exit 1; fi
if [ "$1" = add ] && [ -f Formula/editz.rb ]; then cp Formula/editz.rb "$TEST_FORMULA"; fi
exit 0
''')
    result = subprocess.run(
        ["/bin/bash", str(ROOT / "scripts/publish-tap.sh"), tag, "--dist", str(dist)],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    commands = Path(env["TEST_LOG"]).read_text().splitlines()
    creation = next((line for line in commands if line.startswith("gh release create ")), "")
    # Skipping public prerelease publication is also safe; publishing it as stable is not.
    assert not creation or "--prerelease" in creation, creation
    formula = Path(env["TEST_FORMULA"])
    assert not formula.exists() or 'version "0.2.0-rc1"' not in formula.read_text(), (
        "RC was written into the stable Formula/editz.rb"
    )
@pytest.mark.parametrize("old_version", ["0.1.0", "0.1.1"])
def test_failed_upgrade_keeps_the_previously_working_launcher(sandbox, old_version):
    tmp_path, _, env = sandbox
    prefix = Path(env['EDITZ_PREFIX'])
    old = prefix / f'share/editz/{old_version}/editz-bin'
    old.parent.mkdir(parents=True)
    executable(old, f'echo {old_version}')
    link = prefix / 'bin/editz'
    link.parent.mkdir(parents=True)
    link.symlink_to(old)
    url = local_release(tmp_path, 'echo "simulated dynamic-loader failure" >&2; exit 42')
    result = run_installer(sandbox, '--version', TAG, url=url)
    assert result.returncode != 0, result.stdout + result.stderr
    still = subprocess.run([str(link), '--version'], capture_output=True, text=True)
    assert still.returncode == 0 and still.stdout.strip() == old_version, (
        'failed upgrade replaced the working launcher with the broken candidate: '
        + str(link.resolve()) + '\n' + still.stdout + still.stderr
    )


def test_successful_upgrade_switches_the_launcher_and_removes_the_old_version(sandbox):
    tmp_path, _, env = sandbox
    prefix = Path(env["EDITZ_PREFIX"])
    old = prefix / "share/editz/0.1.0/editz-bin"
    old.parent.mkdir(parents=True)
    executable(old, "echo 0.1.0")
    link = prefix / "bin/editz"
    link.parent.mkdir(parents=True)
    link.symlink_to(old)
    result = run_installer(sandbox, "--version", TAG, url=local_release(tmp_path))
    assert result.returncode == 0, result.stdout + result.stderr
    assert subprocess.run([str(link), "--version"], capture_output=True, text=True).stdout.strip() == "0.1.1"
    assert not (prefix / "share/editz/0.1.0").exists()
    (current,) = (prefix / "share/editz").iterdir()  # the old version dir was garbage-collected; no staging leftovers
    assert current.name.startswith("0.1.1-")


def test_failed_same_version_directory_switch_preserves_launcher(sandbox):
    """A filesystem error after candidate validation must not strand the live symlink."""
    tmp_path, fakebin, env = sandbox
    old = Path(env["EDITZ_PREFIX"]) / "share/editz/0.1.1/editz-bin"
    old.parent.mkdir(parents=True)
    executable(old, "echo OLD-WORKING")
    link = Path(env["EDITZ_PREFIX"]) / "bin/editz"
    link.parent.mkdir(parents=True)
    link.symlink_to(old)
    executable(fakebin / "mv", """
case "$1" in
  */.staging-*) echo "simulated final rename failure" >&2; exit 73 ;;
esac
exec /bin/mv "$@"
""")
    result = run_installer(sandbox, "--version", TAG, url=local_release(tmp_path))
    assert result.returncode != 0, result.stdout + result.stderr
    still = subprocess.run([str(link), "--version"], capture_output=True, text=True)
    assert link.exists() and still.returncode == 0 and still.stdout.strip() == "OLD-WORKING"
    assert not [p for p in (Path(env["EDITZ_PREFIX"]) / "share/editz").iterdir() if p.name.startswith(".staging-")]


@pytest.mark.parametrize("fail_at", [1, 2, 3, 4])
@pytest.mark.parametrize("command", ["tar", "mv", "ln", "mkdir", "rm", "readlink", "date", "cut", "rmdir"])
def test_installer_fault_injection_never_breaks_a_working_install(sandbox, command, fail_at):
    """Make the Nth call of one command fail: whatever the installer does next, `editz --version` keeps working
    (the old version, or the new one if the launcher switch completed)."""
    tmp_path, fakebin, env = sandbox
    prefix = Path(env["EDITZ_PREFIX"])
    old = prefix / "share/editz/0.1.0/editz-bin"
    old.parent.mkdir(parents=True)
    executable(old, "echo 0.1.0")
    link = prefix / "bin/editz"
    link.parent.mkdir(parents=True)
    link.symlink_to(old)
    real = subprocess.run(["which", command], capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"}).stdout.strip()
    counter = tmp_path / f"{command}.count"
    executable(fakebin / command, f'''
n=$(cat "{counter}" 2>/dev/null || echo 0); n=$((n + 1)); echo $n > "{counter}"
if [ "$n" = "{fail_at}" ]; then echo "injected failure: {command} call {fail_at}" >&2; exit 74; fi
exec {real} "$@"
''')
    run_installer(sandbox, "--version", TAG, url=local_release(tmp_path))
    out = subprocess.run([str(link), "--version"], capture_output=True, text=True)
    assert out.returncode == 0 and out.stdout.strip() in ("0.1.0", "0.1.1"), out.stdout + out.stderr
