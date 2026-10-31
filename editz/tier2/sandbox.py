"""The editz-fx sandbox: run argv per runtime (FxProfile), kill by name, the selftest and Tier 2 availability.

Isolation measured on apple/container 1.5.0 and Docker 29 (Colima) in v0.10.0 (spec §11.2, docs/tier2-sandbox.md):
both enforce --network none, --read-only, --user, --cap-drop ALL, --cpus/--memory (cgroup) and read-only bind
mounts. apple/container has no --pids-limit (its `--ulimit nproc` is used instead; each container is its own VM) and
no no-new-privileges (the image has no setuid binaries and every capability is dropped). `fxhost selftest` checks
each of these on the selected runtime; any failure disables Tier 2.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import signal
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from editz.config import FxConfig
from editz.runtime import Mount, RuntimeUnavailable, select_runtime

FX_API = 1
FXHOST_VERSION = 1
NOBODY = "65534:65534"
SELFTEST_TIMEOUT = 180
SELFTEST_MAX_AGE_S = 24 * 3600
REQUIRED_CHECKS = ("uid_nonroot", "network_none", "root_readonly", "in_readonly", "out_writable", "caps_dropped",
                   "memory_limited", "cpu_limited", "fork_limited", "libraries", "harness_lockdown")
# The isolation each runtime enforces, as measured (spec §11.2); doctor prints it next to the selftest.
ISOLATION = {
    "container": "apple/container: per-container VM, network none, read-only root, uid 65534, caps dropped, "
                 "cgroup cpu/memory, nproc ulimit (no --pids-limit / no-new-privileges flag: no setuid binaries)",
    "docker": "docker: network none, read-only root, uid 65534, caps dropped, no-new-privileges, cgroup "
              "cpu/memory/pids",
    "podman": "podman: network none, read-only root, uid 65534, caps dropped, no-new-privileges, cgroup "
              "cpu/memory/pids",
}

# (cmd, timeout) -> (exit code, stdout, stderr); 124 = timed out (the container was killed by name)
Run = Callable[[list[str], float], tuple[int, str, str]]


class SandboxError(Exception):
    pass


@dataclass(frozen=True)
class FxProfile:
    """The resource and isolation profile of one sandbox run."""

    cpus: int = 2
    memory: str = "2g"
    pids: int = 128
    tmpfs_mb: int = 256
    user: str = NOBODY

    @classmethod
    def from_config(cls, fx: FxConfig) -> FxProfile:
        return cls(cpus=fx.cpus, memory=fx.memory.lower(), pids=fx.pids, tmpfs_mb=fx.tmpfs_mb)


def fx_runtime(fx: FxConfig, which=shutil.which, ok=None, system: str | None = None) -> str:
    """The container CLI for Tier 2 ([fx] runtime, else the same auto rule as [sdk])."""
    kwargs = {"which": which, "system": system}
    if ok is not None:
        kwargs["ok"] = ok
    return select_runtime(fx.runtime, **kwargs).cli


def new_fx_name() -> str:
    return f"editz-fx-{uuid.uuid4().hex[:8]}"


def build_fx_run_cmd(cli: str, image: str, profile: FxProfile, args: Sequence[str], mounts: Sequence[Mount] = (),
                     env: dict[str, str] | None = None, name: str | None = None) -> list[str]:
    """`<cli> run` for the editz-fx image: always named (kills go by name), native arch, every isolation flag the
    runtime has. The image's entrypoint is fxhost, so args are fxhost's (`run --job /in/job.json`, `selftest`)."""
    cmd = [cli, "run", "--rm", "--name", name or new_fx_name(), "--network", "none", "--read-only",
           "--user", profile.user, "--cap-drop", "ALL", "--cpus", str(profile.cpus), "--memory", profile.memory]
    if cli == "container":
        cmd += ["--ulimit", f"nproc={profile.pids}:{profile.pids}", "--tmpfs", f"/tmp:size={profile.tmpfs_mb}m"]
    else:
        cmd += ["--memory-swap", profile.memory, "--pids-limit", str(profile.pids),
                "--security-opt", "no-new-privileges", "--ipc", "none",
                "--tmpfs", f"/tmp:rw,noexec,nosuid,nodev,size={profile.tmpfs_mb}m"]
    for m in mounts:
        cmd += ["--mount", m.arg()]
    for key, value in sorted((env or {}).items()):
        cmd += ["-e", f"{key}={value}"]
    return cmd + [image, *args]


def build_fx_build_cmd(cli: str, image: str, context: Path) -> list[str]:
    """Native build (no --arch/--platform: arm64 on Apple silicon and arm64 Linux, amd64 on x86_64)."""
    return [cli, "build", "--tag", image, "--file", str(context / "Containerfile"), str(context)]


def fx_context_dir() -> Path | None:
    """container/fx in a checkout, else the copy packaged in the wheel or binary (editz/_assets/container/fx)."""
    from editz import config as config_mod
    from editz.assets import bundled_container_dir
    for candidate in (config_mod.REPO_ROOT / "container" / "fx", bundled_container_dir() / "fx"):
        if (candidate / "Containerfile").is_file() and (candidate / "fxhost.py").is_file():
            return candidate
    return None


def default_run(cmd: list[str], timeout: float) -> tuple[int, str, str]:
    """Run a sandbox command. On timeout (or Ctrl-C) the container is killed by its --name (apple/container does not
    forward signals sent to its client) and removed; then the client's whole session. Returns 124 on timeout."""
    from editz.runtime import container_name
    name = container_name(cmd)
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                start_new_session=True)
    except OSError as exc:
        return 127, "", f"`{cmd[0]}` could not start: {exc}"

    def kill() -> tuple[str, str]:
        if name:
            for argv in ([cmd[0], "kill", "--signal", "KILL", name], [cmd[0], "rm", "-f", name]):
                try:
                    subprocess.run(argv, capture_output=True, timeout=20)
                except (OSError, subprocess.SubprocessError):
                    pass
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            return proc.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            return "", ""

    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        out, err = kill()
        return 124, out or "", f"timed out after {timeout:g}s\n{err or ''}"
    except KeyboardInterrupt:
        kill()
        raise
    return proc.returncode, out, err


def work_root() -> Path:
    """Where job folders live: under the home directory, because Docker on macOS (Colima, Docker Desktop) shares
    only the home directory with its VM by default. The same rule on Linux."""
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg) if xdg and Path(xdg).is_absolute() else Path.home() / ".cache"
    return base / "editz" / "fx"


def new_job_dir(root: Path | None = None) -> Path:
    """A private job folder: in/ and code/ are mounted read-only; out/ is world-writable (the sandbox runs as
    nobody), which is safe because the job folder itself is 0700."""
    parent = Path(root) if root is not None else work_root() / "jobs"
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    sweep_stale_jobs(parent)
    job = Path(tempfile.mkdtemp(prefix="job-", dir=parent))
    for sub, mode in (("in", 0o755), ("code", 0o755), ("out", 0o777)):
        (job / sub).mkdir()
        os.chmod(job / sub, mode)
    return job


def job_mounts(job: Path, out: str = "out") -> list[Mount]:
    """in/ and code/ read-only; `out` (a fresh, empty folder per run) as /out."""
    if not (job / out).is_dir():
        (job / out).mkdir()
        os.chmod(job / out, 0o777)
    return [Mount(job / "in", "/in", readonly=True), Mount(job / "code", "/code", readonly=True),
            Mount(job / out, "/out")]


def remove_job(job: Path) -> None:
    shutil.rmtree(job, ignore_errors=True)


STALE_JOB_S = 6 * 3600  # longer than any run's timeouts: a job this old was left by a killed process


def sweep_stale_jobs(parent: Path, max_age_s: float = STALE_JOB_S) -> list[Path]:
    """Job folders are removed when their run ends, also on failure; this catches the ones a killed process left
    (whole-reel chunks are about 6 MB per 1080x1920 frame)."""
    removed = []
    now = time.time()
    for job in parent.glob("job-*"):
        try:
            if job.is_dir() and not job.is_symlink() and now - job.stat().st_mtime > max_age_s:
                remove_job(job)
                removed.append(job)
        except OSError:
            continue
    return removed


@dataclass
class Selftest:
    ok: bool
    problems: list[str]
    checks: dict = field(default_factory=dict)
    seconds: float = 0.0


def parse_selftest(code: int, stdout: str, stderr: str) -> Selftest:
    """Every required check must pass, and the harness must speak this editz's API."""
    if code != 0:
        return Selftest(False, [f"the selftest container exited {code}: {(stderr or stdout).strip()[-300:]}"])
    report = None
    for line in reversed(stdout.strip().splitlines()):
        try:
            report = json.loads(line)
            break
        except ValueError:
            continue
    if not isinstance(report, dict) or not isinstance(report.get("checks"), dict):
        return Selftest(False, ["the selftest printed no report"])
    problems = []
    if report.get("api") != FX_API or report.get("fxhost") != FXHOST_VERSION:
        problems.append(f"the image's fxhost is {report.get('fxhost')}/api {report.get('api')}, editz needs "
                        f"{FXHOST_VERSION}/api {FX_API}: rebuild with `editz build-image --fx`")
    checks = report["checks"]
    for name in REQUIRED_CHECKS:
        entry = checks.get(name)
        if not isinstance(entry, dict) or entry.get("ok") is not True:
            detail = entry.get("detail", "missing") if isinstance(entry, dict) else "missing"
            problems.append(f"{name}: {str(detail)[:200]}")
    return Selftest(not problems, problems, checks)


def run_selftest(fx: FxConfig, cli: str, run: Run = default_run, root: Path | None = None) -> Selftest:
    """`fxhost selftest` under the real profile, plus host-side checks of what reached the bind mounts."""
    job = new_job_dir(root)
    try:
        canary = job / "in" / "canary.txt"
        canary.write_text("editz-fx canary\n")
        cmd = build_fx_run_cmd(cli, fx.image, FxProfile.from_config(fx), ["selftest"], job_mounts(job))
        start = time.monotonic()
        code, out, err = run(cmd, SELFTEST_TIMEOUT)
        result = parse_selftest(code, out, err)
        result.seconds = time.monotonic() - start
        if result.ok:
            if sorted(p.name for p in (job / "in").iterdir()) != ["canary.txt"] or \
                    canary.read_text() != "editz-fx canary\n":
                result.problems.append("in_readonly: the sandbox changed the read-only input mount")
            if not (job / "out" / "selftest.txt").is_file():
                result.problems.append("out_writable: the sandbox's /out write did not reach the host")
            result.ok = not result.problems
        return result
    finally:
        remove_job(job)


def image_digest(cli: str, image: str, run: Run = default_run) -> str | None:
    """The image's content digest (apple/container: the index digest; docker/podman: the image ID); None if absent."""
    code, out, _ = run([cli, "image", "inspect", image], 30)
    if code != 0:
        return None
    try:
        data = json.loads(out)
    except ValueError:
        return None
    entry = data[0] if isinstance(data, list) and data else data
    if not isinstance(entry, dict):
        return None
    digest = (entry.get("Id") or entry.get("id")
              or entry.get("configuration", {}).get("descriptor", {}).get("digest"))
    if isinstance(digest, str) and digest and not digest.startswith("sha256:"):
        digest = f"sha256:{digest}"
    return digest if isinstance(digest, str) and digest else None


@dataclass
class Tier2Status:
    available: bool
    reason: str
    cli: str | None = None
    digest: str | None = None
    selftest: dict = field(default_factory=dict)

    def line(self) -> str:
        return f"Tier 2: {'available' if self.available else 'unavailable'} ({self.reason})"


def _cache_key(fx: FxConfig, cli: str, digest: str) -> str:
    template = build_fx_run_cmd(cli, fx.image, FxProfile.from_config(fx), ["selftest"], name="n")
    return hashlib.sha256(json.dumps([template, digest, FXHOST_VERSION, platform.system()]).encode()).hexdigest()


def tier2_status(fx: FxConfig, *, refresh: bool = False, run: Run = default_run, which=shutil.which,
                 system: str | None = None, cache: Path | None = None, require_enabled: bool = True) -> Tier2Status:
    """Whether Tier 2 may run here: [fx] enabled, a runtime, the editz-fx image and a passing selftest (cached per
    runtime + image digest + profile for a day; `editz doctor` refreshes it). Never falls back to the host."""
    if require_enabled and not fx.enabled:
        return Tier2Status(False, "off: set [fx] enabled = true or pass `editz run --tier2`")
    try:
        cli = fx_runtime(fx, which=which, ok=lambda c: run(c, 15)[0] == 0, system=system)
    except RuntimeUnavailable as e:
        return Tier2Status(False, e.message)
    if which(cli) is None:
        return Tier2Status(False, f"`{cli}` is not on PATH", cli)
    digest = image_digest(cli, fx.image, run)
    if digest is None:
        return Tier2Status(False, f"no {fx.image} image: run `editz build-image --fx`", cli)
    cache = cache or work_root() / "selftest.json"
    key = _cache_key(fx, cli, digest)
    if not refresh:
        try:
            saved = json.loads(cache.read_text())
            if saved.get("key") == key and time.time() - float(saved.get("at", 0)) < SELFTEST_MAX_AGE_S:
                return Tier2Status(bool(saved["ok"]), saved["reason"], cli, digest, saved.get("checks", {}))
        except (OSError, ValueError, KeyError, TypeError):
            pass
    result = run_selftest(fx, cli, run)
    reason = (f"{cli}, {fx.image} {digest[:19]}, selftest passed" if result.ok
              else "sandbox selftest failed: " + "; ".join(result.problems)[:600])
    try:
        cache.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache.with_suffix(".tmp")
        tmp.write_text(json.dumps({"key": key, "at": time.time(), "ok": result.ok, "reason": reason,
                                   "checks": result.checks}))
        tmp.replace(cache)
    except OSError:
        pass
    return Tier2Status(result.ok, reason, cli, digest, result.checks)


