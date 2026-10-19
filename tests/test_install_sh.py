"""install.sh against fake gh/curl/uv/ffmpeg on PATH; nothing is downloaded or installed."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from sandbox import python_env

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "install.sh"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None or not SCRIPT.is_file(), reason="needs bash and a checkout")

WHEEL = "editz-0.1.0-py3-none-any.whl"


def _exe(path: Path, body: str) -> None:
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(0o755)


@pytest.fixture
def env(tmp_path: Path):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    log = tmp_path / "uv.log"
    _exe(bin_ / "uv", f'''
if [ "$1 $2" = "tool dir" ]; then echo {bin_}; exit 0; fi
echo "uv $*" >> {log}
''')
    _exe(bin_ / "editz", 'echo "editz v0.1.0"\n')
    _exe(bin_ / "ffmpeg", 'echo " .. ass V->V Render ASS"\n')
    _exe(bin_ / "container", "exit 0\n")
    _exe(bin_ / "curl", "exit 22\n")  # offline: every download fails unless a test overrides or removes this
    _exe(bin_ / "gh", "exit 1\n")  # unauthenticated unless a test overrides it
    e = {"PATH": f"{bin_}:/usr/bin:/bin", "HOME": str(tmp_path), "TMPDIR": str(tmp_path), "LOG": str(log), **python_env()}
    return e, bin_, tmp_path


def _run(env, *args: str, extra: dict | None = None):
    e, _, _ = env
    return subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, env={**e, **(extra or {})})


def _uv_calls(env) -> str:
    log = Path(env[0]["LOG"])
    return log.read_text() if log.exists() else ""


def test_help():
    r = subprocess.run(["bash", str(SCRIPT), "--help"], capture_output=True, text=True)
    assert r.returncode == 0 and "--dry-run" in r.stdout and "EDITZ_RELEASE_URL" in r.stdout


def test_unknown_option_fails(env):
    r = _run(env, "--nope")
    assert r.returncode != 0 and "unknown option" in r.stderr


def test_dry_run_with_wheel_changes_nothing(env):
    wheel = env[2] / WHEEL
    wheel.write_bytes(b"x")
    r = _run(env, "--dry-run", "--wheel", str(wheel), "--extras", "agents,vision")
    assert r.returncode == 0, r.stderr
    assert f"editz[agents,vision] @ {wheel}" in r.stdout and "[dry-run] uv tool install --force" in r.stdout
    assert _uv_calls(env) == ""


def test_installs_wheel_from_release_url(env):
    (env[1] / "curl").unlink()  # real curl for file://
    base = env[2] / "rel"
    (base / "v0.1.0").mkdir(parents=True)
    (base / "v0.1.0" / WHEEL).write_bytes(b"wheel")
    (base / "LATEST").write_text("v0.1.0\n")
    r = _run(env, "--uv", extra={"EDITZ_RELEASE_URL": f"file://{base}"})
    assert r.returncode == 0, r.stderr
    assert "release v0.1.0" in r.stdout and "installed: editz v0.1.0" in r.stdout
    assert "uv tool install --force editz @ " in _uv_calls(env) and WHEEL in _uv_calls(env)


def test_gh_download_path(env):
    _, bin_, _ = env
    _exe(bin_ / "gh", f'''
case "$1 $2" in
  "auth status") exit 0 ;;
  "release view") echo v0.1.0 ;;
  "release download") dir=""; while [ $# -gt 0 ]; do [ "$1" = --dir ] && dir="$2"; shift; done; echo w > "$dir/{WHEEL}" ;;
  *) exit 1 ;;
esac
''')
    r = _run(env, "--uv")
    assert r.returncode == 0, r.stderr
    assert "release v0.1.0" in r.stdout and WHEEL in _uv_calls(env)


def test_token_api_path(env):
    _, bin_, tmp = env
    _exe(bin_ / "curl", f'''
out=""; url=""
while [ $# -gt 0 ]; do case "$1" in -o) out="$2"; shift ;; http*) url="$1" ;; esac; shift; done
case "$url" in
  */releases/tags/v0.1.0) cat <<'JSON'
{{"assets": [
 {{"url": "https://api.github.com/repos/o/r/releases/assets/11", "name": "editz-0.1.0.tar.gz"}},
 {{"url": "https://api.github.com/repos/o/r/releases/assets/22",
   "id": 22,
   "name": "{WHEEL}"}}
]}}
JSON
  ;;
  */releases/assets/22) echo wheel > "$out" ;;
  *) exit 22 ;;
esac
''')
    r = _run(env, "--uv", "--version", "0.1.0", extra={"GITHUB_TOKEN": "t"})
    assert r.returncode == 0, r.stderr
    assert WHEEL in _uv_calls(env)


def test_private_repo_without_auth_explains(env):
    _, bin_, _ = env
    _exe(bin_ / "curl", "exit 22\n")
    r = _run(env, "--version", "v0.1.0")
    assert r.returncode == 1
    assert "private" in r.stderr and "gh auth login" in r.stderr and "GITHUB_TOKEN" in r.stderr


def test_reports_missing_deps_without_installing(env):
    _, bin_, tmp = env
    _exe(bin_ / "ffmpeg", "exit 0\n")  # present but without libass
    wheel = tmp / WHEEL
    wheel.write_bytes(b"x")
    r = _run(env, "--wheel", str(wheel), extra={"EDITZ_FFMPEG_FULL": "/nonexistent/ffmpeg"})
    assert r.returncode == 0, r.stderr
    assert "Missing runtime dependencies" in r.stdout and "libass" in r.stdout
    assert "brew" not in _uv_calls(env)  # reported, not run


# ---- binary mode (default) ----

def _target() -> str | None:
    import platform

    os_ = {"Darwin": "macos", "Linux": "linux"}.get(platform.system())
    arch = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "x86_64", "AMD64": "x86_64"}.get(platform.machine())
    return f"{os_}-{arch}" if os_ and arch and f"{os_}-{arch}" in ("macos-arm64", "linux-arm64", "linux-x86_64") else None


needs_target = pytest.mark.skipif(_target() is None, reason="no binary target for this host")


def _release(tmp: Path, tag: str = "v0.1.1", sha: str | None = None) -> str:
    import hashlib
    import tarfile

    name = f"editz-{tag}-{_target()}"
    pkg = tmp / "pkg" / name
    pkg.mkdir(parents=True)
    exe = pkg / "editz-bin"
    exe.write_text(f"#!/usr/bin/env bash\necho {tag[1:]}\n")
    exe.chmod(0o755)
    rel = tmp / "rel" / tag
    rel.mkdir(parents=True)
    tgz = rel / f"{name}.tar.gz"
    with tarfile.open(tgz, "w:gz") as t:
        t.add(pkg, arcname=name)
    digest = sha or hashlib.sha256(tgz.read_bytes()).hexdigest()
    (rel / f"{name}.tar.gz.sha256").write_text(f"{digest}  {name}.tar.gz\n")
    (tmp / "rel" / "LATEST").write_text(tag + "\n")
    return f"file://{tmp / 'rel'}"


@needs_target
def test_binary_install_into_prefix_is_idempotent(env):
    tmp = env[2]
    (env[1] / "curl").unlink()
    url = _release(tmp)
    prefix = tmp / "prefix"
    for _ in range(2):
        r = _run(env, "--prefix", str(prefix), extra={"EDITZ_RELEASE_URL": url})
        assert r.returncode == 0, r.stderr
        assert "sha256 ok" in r.stdout and "installed: 0.1.1" in r.stdout
    link = prefix / "bin" / "editz"
    target = link.resolve()
    assert link.is_symlink() and target.name == "editz-bin" and target.parent.name.startswith("0.1.1-")
    assert [p.name for p in (prefix / "share/editz").iterdir()] == [target.parent.name]  # one install, no leftovers
    assert _uv_calls(env) == ""  # no uv in binary mode


@needs_target
def test_binary_install_rejects_a_bad_checksum(env):
    tmp = env[2]
    (env[1] / "curl").unlink()
    url = _release(tmp, sha="0" * 64)
    r = _run(env, "--prefix", str(tmp / "prefix"), extra={"EDITZ_RELEASE_URL": url})
    assert r.returncode == 1 and "sha256 mismatch" in r.stderr
    assert not (tmp / "prefix" / "bin" / "editz").exists()


@needs_target
def test_binary_dry_run_downloads_nothing(env):
    r = _run(env, "--dry-run", "--version", "v0.1.1", "--prefix", str(env[2] / "p"))
    assert r.returncode == 0, r.stderr
    assert f"editz-v0.1.1-{_target()}.tar.gz" in r.stdout and not (env[2] / "p").exists()
