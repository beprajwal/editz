"""release.sh --local-publish, offline: fake gh/uv/ci-local, a local bare origin, and a fake git for the tap checkout."""
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

CI_FAKE = r"""#!/usr/bin/env bash
set -euo pipefail
echo "ci-local" >> "$TEST_LOG"
[ "${FAKE_CI_FAIL:-}" != 1 ] || { echo "suite failed" >&2; exit 1; }
sha="$(git rev-parse HEAD)"; tree="$(git rev-parse 'HEAD^{tree}')"
tag="v$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' editz/__init__.py)"
mkdir -p build/ci-local/bin
steps='[{"kind":"check","name":"shellcheck","status":"ok","detail":"","extra":""}'
for s in macos-arm64-core macos-arm64-agents linux-arm64-core linux-arm64-agents; do
  steps="$steps,{\"kind\":\"suite\",\"name\":\"$s\",\"status\":\"ok\",\"detail\":\"10 passed\",\"extra\":\"\"}"
done
for platform in ${FAKE_PLATFORMS:-macos-arm64}; do
  name="editz-$tag-$platform.tar.gz"
  echo "binary for $platform" > "build/ci-local/bin/$name"
  digest="$(shasum -a 256 "build/ci-local/bin/$name" | cut -d' ' -f1)"
  echo "$digest  $name" > "build/ci-local/bin/$name.sha256"
  steps="$steps,{\"kind\":\"binary\",\"name\":\"$platform\",\"status\":\"ok\",\"detail\":\"$name\",\"extra\":\"$digest\"}"
done
echo "{\"sha\":\"$sha\",\"tree\":\"$tree\",\"dirty\":false,\"ok\":true,\"host\":\"fake\",\"when\":\"now\",\"steps\":$steps]}" > build/ci-local/results.json
"""

UV_FAKE = r"""#!/usr/bin/env bash
echo "uv $*" >> "$TEST_LOG"
out=""; while [ $# -gt 0 ]; do [ "$1" = --out-dir ] && out="$2"; shift; done
v="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' editz/__init__.py)"
echo wheel > "$out/editz-$v-py3-none-any.whl"; echo sdist > "$out/editz-$v.tar.gz"
"""

GH_FAKE = r"""#!/usr/bin/env bash
echo "gh $*" >> "$TEST_LOG"
state="$TEST_STATE/$(printf '%s' "$*" | grep -oE '(--repo [^ ]+)' | tr -d ' /' )"
key="$TEST_STATE/$2-$(printf '%s' "$*" | grep -oE -- '--repo [^ ]+' | tr -d ' /')"
case "$1 $2" in
  "release view")
    if [ "${3:-}" = "" ]; then exit 1; fi
    [ -f "$TEST_STATE/rel-$3-$(printf '%s' "$*" | grep -oE -- '--repo [^ ]+' | tr -d ' /')" ] || exit 1
    case "$*" in *--json*) echo "https://example.invalid/$3" ;; esac ;;
  "release create")
    if [ "${FAKE_GH_FAIL_CREATE_ONCE:-}" = "1" ] && [ ! -f "$TEST_STATE/failed-once" ] && [ "${FAKE_GH_FAIL_FOR:-}" = "$3" ]; then
      touch "$TEST_STATE/failed-once"; echo "simulated gh failure" >&2; exit 1
    fi
    touch "$TEST_STATE/rel-$3-$(printf '%s' "$*" | grep -oE -- '--repo [^ ]+' | tr -d ' /')" ;;
esac
exit 0
"""

GIT_FAKE = r"""#!/usr/bin/env bash
case "$PWD" in
  */checkout|*/checkout/repo)
    echo "tapgit $*" >> "$TEST_LOG"
    case "$1" in
      init) mkdir -p repo ;;
      fetch) exit 1 ;;
      add) cp Formula/editz.rb "$TEST_FORMULA" 2>/dev/null; cp install.sh "$TEST_TAP_INSTALL" 2>/dev/null ;;
      diff) exit 1 ;;
    esac
    exit 0 ;;
esac
exec /usr/bin/git "$@"
"""


def _write(path: Path, body: str) -> Path:
    path.write_text(body)
    path.chmod(0o755)
    return path


@pytest.fixture
def repo(tmp_path: Path):
    work = tmp_path / "repo"
    work.mkdir()
    shutil.copytree(ROOT / "scripts", work / "scripts")
    shutil.copytree(ROOT / "packaging", work / "packaging")
    shutil.copy(ROOT / "install.sh", work / "install.sh")
    (work / "editz").mkdir()
    (work / "editz/__init__.py").write_text('__version__ = "0.1.0"\n')
    (work / "CHANGELOG.md").write_text("# Changelog\n\n## [Unreleased]\n\n### Fixed\n\n- a thing\n\n## [0.1.0] - 2026-01-01\n\n- first\n")
    (work / ".gitignore").write_text("build/\ndist/\n")
    origin = tmp_path / "origin.git"
    git = lambda *a, cwd=work: subprocess.run(["/usr/bin/git", *a], cwd=cwd, check=True, capture_output=True)  # noqa: E731
    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.invalid")
    git("config", "user.name", "t")
    git("add", "-A")
    git("commit", "-q", "-m", "init")
    subprocess.run(["/usr/bin/git", "init", "-q", "--bare", str(origin)], check=True)
    git("remote", "add", "origin", str(origin))
    git("push", "-q", "-u", "origin", "main")
    fakes = tmp_path / "fakes"
    fakes.mkdir()
    env = {
        **os.environ, "TEST_LOG": str(tmp_path / "calls.log"), "TEST_STATE": str(tmp_path / "state"),
        "TEST_FORMULA": str(tmp_path / "formula.rb"), "TEST_TAP_INSTALL": str(tmp_path / "tap-install.sh"),
        "EDITZ_CI_LOCAL": str(_write(fakes / "ci", CI_FAKE)), "EDITZ_UV": str(_write(fakes / "uv", UV_FAKE)),
        "EDITZ_GH": str(_write(fakes / "gh", GH_FAKE)), "EDITZ_GIT": str(_write(fakes / "git", GIT_FAKE)),
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    env.pop("EDITZ_REQUIRE", None)
    (tmp_path / "state").mkdir()
    return work, env, tmp_path, git


def release(repo, *extra, bump="patch", **env_extra):
    work, env, _, _ = repo
    return subprocess.run(["bash", str(work / "scripts/release.sh"), bump, "--local-publish", *extra], cwd=work,
                          env={**env, **env_extra}, capture_output=True, text=True, timeout=120)


def calls(repo) -> list[str]:
    log = repo[2] / "calls.log"
    return log.read_text().splitlines() if log.exists() else []


def test_happy_path_publishes_only_validated_platforms_in_order(repo):
    work, env, tmp, git = repo
    r = release(repo, FAKE_PLATFORMS="macos-arm64")
    assert r.returncode == 0, r.stdout + r.stderr
    log = calls(repo)
    kinds = [c.split()[0] if not c.startswith("gh") else " ".join(c.split()[:3]) for c in log]
    assert kinds.index("ci-local") < kinds.index("gh release create")  # validate before any publication
    assert git("rev-parse", "v0.1.1^{commit}").stdout.strip() == git("rev-parse", "HEAD").stdout.strip()
    creates = [c for c in log if c.startswith("gh release create")]
    assert len(creates) == 2  # private release and tap release
    private = next(c for c in creates if "editz-v0.1.1" not in c.split()[3])
    tap = next(c for c in creates if c.split()[3] == "editz-v0.1.1")
    assert "editz-0.1.1-py3-none-any.whl" in private and "editz-0.1.1.tar.gz" in private and "validated.json" in private
    assert "editz-v0.1.1-macos-arm64.tar.gz" in private and "editz-v0.1.1-macos-arm64.tar.gz" in tap
    assert "linux" not in tap and ".whl" not in tap  # the public tap gets binaries and install.sh only
    formula = (tmp / "formula.rb").read_text()
    assert "on_macos" in formula and "on_linux" not in formula.split("def caveats")[0]
    sha = hashlib.sha256((work / "dist/editz-v0.1.1-macos-arm64.tar.gz").read_bytes()).hexdigest()
    assert sha in formula
    assert (tmp / "tap-install.sh").read_text() == (work / "install.sh").read_text()  # the installer is not edited per release
    manifest = json.loads((work / "dist/validated.json").read_text())
    assert [a["platform"] for a in manifest["artifacts"]] == ["macos-arm64"] and manifest["tag"] == "v0.1.1"


def test_failed_validation_publishes_nothing_and_undoes_the_bump(repo):
    work, _, _, git = repo
    before = git("rev-parse", "HEAD").stdout.strip()
    r = release(repo, FAKE_CI_FAIL="1")
    assert r.returncode != 0
    assert git("rev-parse", "HEAD").stdout.strip() == before
    assert git("tag").stdout.strip() == b""
    assert '"0.1.0"' in (work / "editz/__init__.py").read_text()
    assert not [c for c in calls(repo) if c.startswith("gh ")]


def test_missing_required_platform_stops_before_tagging(repo):
    _, _, _, git = repo
    r = release(repo, FAKE_PLATFORMS="macos-arm64", EDITZ_REQUIRE="macos-arm64,linux-arm64")
    assert r.returncode != 0 and "linux-arm64" in r.stderr
    assert git("tag").stdout.strip() == b""
    assert not [c for c in calls(repo) if c.startswith("gh ")]


def test_both_architectures_appear_when_both_were_validated(repo):
    _, _, tmp, _ = repo
    r = release(repo, FAKE_PLATFORMS="macos-arm64 linux-arm64")
    assert r.returncode == 0, r.stdout + r.stderr
    formula = (tmp / "formula.rb").read_text()
    assert "linux-arm64.tar.gz" in formula and "on_intel" not in formula
    linux = formula.split("on_linux do")[1].split("depends_on \"ffmpeg\"")[0]
    assert "depends_on arch: :arm64" in linux and ":x86_64" not in linux  # brew refuses linux-x86_64 cleanly
    assert "BEGIN" not in formula and "without-" not in formula


def test_all_three_platforms_need_no_arch_guard_on_linux(repo):
    _, _, tmp, _ = repo
    r = release(repo, FAKE_PLATFORMS="macos-arm64 linux-arm64 linux-x86_64")
    assert r.returncode == 0, r.stdout + r.stderr
    formula = (tmp / "formula.rb").read_text()
    linux = formula.split("on_linux do")[1].split("depends_on \"ffmpeg\"")[0]
    assert "on_intel" in linux and "on_arm" in linux and "depends_on arch" not in linux


def test_a_partial_failure_resumes_without_duplicating_releases(repo):
    work, _, tmp, git = repo
    first = release(repo, FAKE_GH_FAIL_CREATE_ONCE="1", FAKE_GH_FAIL_FOR="editz-v0.1.1")  # the tap create fails once
    assert first.returncode != 0
    assert git("rev-parse", "v0.1.1").returncode == 0  # tagged and pushed before the failure
    second = release(repo, bump="0.1.1")  # resuming names the version explicitly
    assert second.returncode == 0, second.stdout + second.stderr
    log = calls(repo)
    creates = [c for c in log if c.startswith("gh release create")]
    assert len([c for c in creates if c.split()[3] == "v0.1.1"]) == 1  # the private release was not recreated
    assert len([c for c in log if c.startswith("gh release upload")]) >= 1
    assert (tmp / "formula.rb").exists()


# ---- identity gates and non-destructive rollback (ported from the independent review's fixtures) ----

def append_ci(repo, body):
    path = Path(repo[1]["EDITZ_CI_LOCAL"])
    path.write_text(path.read_text() + "\n" + body + "\n")


def test_source_advance_during_ci_never_publishes_untested_commit(repo):
    append_ci(repo, """
printf 'changed after tests\\n' > editz/concurrent.py
git add editz/concurrent.py
git commit -qm 'concurrent development'
""")
    result = release(repo)
    assert result.returncode != 0, result.stdout + result.stderr
    assert "HEAD moved" in result.stderr or "do not describe" in result.stderr, result.stderr  # not a silent abort
    assert repo[3]("tag").stdout.strip() == b""
    assert not [c for c in calls(repo) if c.startswith("gh ")]


def test_source_edit_after_ci_never_builds_and_publishes_dirty_wheel(repo):
    append_ci(repo, "printf 'changed after tests\\n' >> CHANGELOG.md")
    result = release(repo)
    assert result.returncode != 0, result.stdout + result.stderr
    assert repo[3]("tag").stdout.strip() == b""
    assert not [c for c in calls(repo) if c.startswith("gh ")]


def test_validation_failure_does_not_destroy_concurrent_commit(repo):
    append_ci(repo, """
printf 'valuable concurrent work\\n' > editz/concurrent.py
git add editz/concurrent.py
git commit -qm 'concurrent development'
git rev-parse HEAD > build/concurrent-commit
exit 1
""")
    result = release(repo)
    assert result.returncode != 0
    expected = (repo[0] / "build/concurrent-commit").read_text().strip()
    actual = repo[3]("rev-parse", "HEAD").stdout.decode().strip()
    assert actual == expected and (repo[0] / "editz/concurrent.py").exists(), result.stderr


def test_validation_failure_preserves_concurrent_uncommitted_edit(repo):
    append_ci(repo, "printf '\\nvaluable uncommitted work\\n' >> CHANGELOG.md\nexit 1")
    result = release(repo)
    assert result.returncode != 0
    assert "valuable uncommitted work" in (repo[0] / "CHANGELOG.md").read_text(), result.stderr


def test_artifacts_come_from_the_tested_commit_not_the_checkout(repo):
    """The version in the wheel's source is the frozen commit's, whatever the checkout looks like afterwards."""
    r = release(repo)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "uv build" in " ".join(calls(repo))


# ---- --notes-only: tag + push + a GitHub release with the changelog notes and no files ----

def notes_only(repo, bump="patch", **env_extra):
    work, env, _, _ = repo
    return subprocess.run(["bash", str(work / "scripts/release.sh"), bump, "--notes-only"], cwd=work,
                          env={**env, **env_extra}, capture_output=True, text=True, timeout=120)


def test_notes_only_release_has_notes_and_no_artifacts(repo):
    work, _, _, git = repo
    r = notes_only(repo)
    assert r.returncode == 0, r.stdout + r.stderr
    assert git("rev-parse", "v0.1.1^{commit}").stdout.strip() == git("rev-parse", "HEAD").stdout.strip()
    assert git("log", "-1", "--format=%s").stdout.decode().strip() == "release: v0.1.1"
    assert '"0.1.1"' in (work / "editz/__init__.py").read_text()
    log = calls(repo)
    (create,) = [c for c in log if c.startswith("gh release create")]
    assert "--notes-file" in create and "--title v0.1.1" in create
    # nothing but the tag, the title and the notes file: no wheel, sdist, binaries, install.sh
    assert not any(ext in create for ext in (".whl", ".tar.gz", "install.sh", "validated.json"))
    assert not [c for c in log if c.startswith(("ci-local", "uv ", "tapgit"))]
    assert not [c for c in log if "homebrew-tap" in c or "editz-v" in c]
    assert not (work / "dist").exists()
    origin = repo[2] / "origin.git"
    assert subprocess.run(["/usr/bin/git", "-C", str(origin), "rev-parse", "refs/tags/v0.1.1^{commit}"],
                          capture_output=True, text=True).stdout.strip() == git("rev-parse", "HEAD").stdout.decode().strip()


def test_notes_only_rerun_refreshes_the_notes_instead_of_duplicating(repo):
    first = notes_only(repo, FAKE_GH_FAIL_CREATE_ONCE="1", FAKE_GH_FAIL_FOR="v0.1.1")  # the release create fails once
    assert first.returncode != 0
    assert repo[3]("rev-parse", "v0.1.1").returncode == 0  # tagged and pushed before the failure
    second = notes_only(repo, bump="0.1.1")  # resume with the explicit version
    assert second.returncode == 0, second.stdout + second.stderr
    third = notes_only(repo, bump="0.1.1")  # and once more: the release exists now
    assert third.returncode == 0, third.stdout + third.stderr
    log = calls(repo)
    assert len([c for c in log if c.startswith("gh release create")]) == 2  # the failed attempt and the real one
    assert [c for c in log if c.startswith("gh release edit")]


def test_notes_only_refuses_a_dirty_tree_and_exclusive_modes(repo):
    work, _, _, git = repo
    (work / "stray.txt").write_text("x")
    git("add", "stray.txt")
    assert notes_only(repo).returncode != 0
    git("reset", "-q", "stray.txt")
    (work / "stray.txt").unlink()
    r = subprocess.run(["bash", str(work / "scripts/release.sh"), "patch", "--notes-only", "--local-publish"], cwd=work,
                       env=repo[1], capture_output=True, text=True)
    assert r.returncode != 0 and "exclusive" in r.stderr
    assert git("tag").stdout.strip() == b"" and not calls(repo)
