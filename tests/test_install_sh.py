"""install.sh against fake gh/curl/uv/ffmpeg on PATH; nothing is downloaded or installed."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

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
if [ "$1 $2" = "tool dir" ]; then echo {tmp_path}/toolbin; exit 0; fi
echo "uv $*" >> {log}
''')
    _exe(bin_ / "editz", 'echo "editz v0.1.0"\n')
    _exe(bin_ / "ffmpeg", 'echo " .. ass V->V Render ASS"\n')
    _exe(bin_ / "container", "exit 0\n")
    _exe(bin_ / "curl", "exit 22\n")  # no network: the tap and every other download fail unless a test overrides it
    _exe(bin_ / "gh", "exit 1\n")  # unauthenticated unless a test overrides it
    e = {"PATH": f"{bin_}:/usr/bin:/bin", "HOME": str(tmp_path), "TMPDIR": str(tmp_path), "LOG": str(log)}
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
    r = _run(env, extra={"EDITZ_RELEASE_URL": f"file://{base}"})
    assert r.returncode == 0, r.stderr
    assert "release v0.1.0" in r.stdout and "installed: editz v0.1.0" in r.stdout
    assert "uv tool install --force editz @ " in _uv_calls(env) and WHEEL in _uv_calls(env)


def test_public_tap_is_the_default_source(env):
    _, bin_, _ = env
    _exe(bin_ / "curl", f'''
out=""; url=""
while [ $# -gt 0 ]; do case "$1" in -o) out="$2"; shift ;; http*) url="$1" ;; esac; shift; done
case "$url" in
  https://api.github.com/repos/beprajwal/homebrew-tap/releases*) printf '[{{"tag_name": "editz-v0.2.0"}},\\n{{"tag_name": "editz-v0.1.0"}}]' ;;
  https://github.com/beprajwal/homebrew-tap/releases/download/editz-v0.2.0/editz-0.2.0-py3-none-any.whl) echo w > "$out" ;;
  *) exit 22 ;;
esac
''')
    r = _run(env)
    assert r.returncode == 0, r.stderr
    assert "release v0.2.0" in r.stdout and "editz-0.2.0-py3-none-any.whl" in _uv_calls(env)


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
    r = _run(env)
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
    r = _run(env, "--version", "0.1.0", extra={"GITHUB_TOKEN": "t"})
    assert r.returncode == 0, r.stderr
    assert WHEEL in _uv_calls(env)


def test_private_repo_without_auth_explains(env):
    _, bin_, _ = env
    r = _run(env, "--version", "v0.1.0")
    assert r.returncode == 1
    assert "private" in r.stderr and "gh auth login" in r.stderr and "GITHUB_TOKEN" in r.stderr


def test_reports_missing_deps_without_installing(env):
    _, bin_, tmp = env
    (bin_ / "ffmpeg").unlink()
    (bin_ / "container").unlink()
    wheel = tmp / WHEEL
    wheel.write_bytes(b"x")
    r = _run(env, "--wheel", str(wheel))
    assert r.returncode == 0, r.stderr
    assert "Missing runtime dependencies" in r.stdout and "ffmpeg" in r.stdout
    assert "brew" not in _uv_calls(env)  # reported, not run
