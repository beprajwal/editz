"""Tier 2 sandbox: the FxProfile argv per runtime, kill-by-name, the selftest verdict and availability (spec §11.2)."""
import json
import os
import sys
import time
from pathlib import Path

import pytest

from editz.config import FxConfig
from editz.runtime import Mount
from editz.tier2 import sandbox
from editz.tier2.sandbox import (REQUIRED_CHECKS, FxProfile, Tier2Status, build_fx_build_cmd, build_fx_run_cmd,
                                 image_digest, new_job_dir, parse_selftest, tier2_status)

MOUNTS = [Mount(Path("/j/in"), "/in", readonly=True), Mount(Path("/j/out"), "/out")]


def test_apple_container_argv_has_every_isolation_flag_it_supports():
    cmd = build_fx_run_cmd("container", "editz-fx:1", FxProfile(), ["selftest"], MOUNTS, name="editz-fx-t1")
    assert cmd == [
        "container", "run", "--rm", "--name", "editz-fx-t1", "--network", "none", "--read-only",
        "--user", "65534:65534", "--cap-drop", "ALL", "--cpus", "2", "--memory", "2g",
        "--ulimit", "nproc=128:128", "--tmpfs", "/tmp:size=256m",
        "--mount", "type=bind,source=/j/in,target=/in,readonly", "--mount", "type=bind,source=/j/out,target=/out",
        "editz-fx:1", "selftest",
    ]
    assert "--arch" not in cmd and "--rosetta" not in cmd  # native: never the SDK image's amd64 + Rosetta


@pytest.mark.parametrize("cli", ["docker", "podman"])
def test_docker_and_podman_argv_add_pids_no_new_privileges_and_no_swap(cli):
    cmd = build_fx_run_cmd(cli, "editz-fx:1", FxProfile(cpus=3, memory="1g", pids=64, tmpfs_mb=32),
                           ["run", "--job", "/in/job.json"], MOUNTS, env={"B": "2", "A": "1"}, name="n1")
    assert cmd[:4] == [cli, "run", "--rm", "--name"]
    for flags in (["--network", "none"], ["--read-only"], ["--user", "65534:65534"], ["--cap-drop", "ALL"],
                  ["--cpus", "3"], ["--memory", "1g"], ["--memory-swap", "1g"], ["--pids-limit", "64"],
                  ["--security-opt", "no-new-privileges"], ["--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=32m"]):
        i = cmd.index(flags[0])
        assert cmd[i:i + len(flags)] == flags
    assert "--platform" not in cmd
    image = cmd.index("editz-fx:1")
    assert cmd[image - 4:image] == ["-e", "A=1", "-e", "B=2"]
    assert cmd[image:] == ["editz-fx:1", "run", "--job", "/in/job.json"]


def test_every_run_gets_a_unique_name():
    a = build_fx_run_cmd("docker", "i:1", FxProfile(), [])
    b = build_fx_run_cmd("docker", "i:1", FxProfile(), [])
    assert a[a.index("--name") + 1].startswith("editz-fx-") and a[a.index("--name") + 1] != b[b.index("--name") + 1]


def test_build_is_native_for_every_runtime(tmp_path):
    for cli in ("container", "docker", "podman"):
        assert build_fx_build_cmd(cli, "editz-fx:1", tmp_path) == [
            cli, "build", "--tag", "editz-fx:1", "--file", str(tmp_path / "Containerfile"), str(tmp_path)]


def test_profile_from_config():
    assert FxProfile.from_config(FxConfig(cpus=4, memory="3G", pids=99, tmpfs_mb=64)) == FxProfile(4, "3g", 99, 64)


def test_fx_config_validates():
    with pytest.raises(ValueError):
        FxConfig(image="Bad Image")
    with pytest.raises(ValueError):
        FxConfig(chunk_frames=49)
    assert FxConfig().enabled is False  # opt in


def _report(**overrides):
    checks = {name: {"ok": True, "detail": "fine"} for name in REQUIRED_CHECKS}
    for name, ok in overrides.items():
        checks[name] = {"ok": ok, "detail": f"{name} detail"}
    return json.dumps({"fxhost": 1, "api": 1, "checks": checks})


def test_selftest_passes_only_when_every_required_check_passes():
    assert parse_selftest(0, "progress noise\n" + _report(), "").ok
    for name in REQUIRED_CHECKS:
        result = parse_selftest(0, _report(**{name: False}), "")
        assert not result.ok and result.problems[0].startswith(name)


def test_selftest_fails_closed_on_exit_codes_garbage_and_api_mismatch():
    assert not parse_selftest(1, _report(), "boom").ok
    assert not parse_selftest(0, "not json", "").ok
    assert not parse_selftest(0, "", "").ok
    stale = json.loads(_report())
    stale["fxhost"] = 0
    result = parse_selftest(0, json.dumps(stale), "")
    assert not result.ok and "build-image --fx" in result.problems[0]
    missing = json.loads(_report())
    del missing["checks"]["network_none"]
    assert not parse_selftest(0, json.dumps(missing), "").ok


def test_run_selftest_checks_the_mounts_from_the_host(tmp_path):
    seen = {}

    def fake(cmd, timeout):
        seen["cmd"] = cmd
        out = next(a for a in cmd if a.endswith("target=/out")).split(",")[1].split("=", 1)[1]
        Path(out, "selftest.txt").write_text("x")
        return 0, _report(), ""

    result = sandbox.run_selftest(FxConfig(), "docker", run=fake, root=tmp_path)
    assert result.ok, result.problems
    assert seen["cmd"][-2:] == ["editz-fx:1", "selftest"]
    assert list(tmp_path.iterdir()) == []  # the job folder is removed

    def silent(cmd, timeout):  # claims success but nothing reached /out
        return 0, _report(), ""

    result = sandbox.run_selftest(FxConfig(), "docker", run=silent, root=tmp_path)
    assert not result.ok and "out_writable" in result.problems[0]

    def tamper(cmd, timeout):  # a runtime that ignored ",readonly"
        src = next(a for a in cmd if a.endswith("target=/in,readonly")).split(",")[1].split("=", 1)[1]
        Path(src, "editz-fx-probe").write_text("x")
        out = next(a for a in cmd if a.endswith("target=/out")).split(",")[1].split("=", 1)[1]
        Path(out, "selftest.txt").write_text("x")
        return 0, _report(), ""

    result = sandbox.run_selftest(FxConfig(), "docker", run=tamper, root=tmp_path)
    assert not result.ok and "in_readonly" in result.problems[0]


def test_job_dir_permissions(tmp_path):
    job = new_job_dir(tmp_path / "jobs")
    assert oct(job.stat().st_mode & 0o777) == oct(0o700)
    assert oct((job / "out").stat().st_mode & 0o777) == oct(0o777)
    assert oct((job / "in").stat().st_mode & 0o777) == oct(0o755)


def test_image_digest_reads_apple_container_and_docker_formats():
    apple = json.dumps([{"configuration": {"descriptor": {"digest": "sha256:abc"}}}])
    docker = json.dumps([{"Id": "sha256:def"}])
    assert image_digest("container", "i", lambda c, t: (0, apple, "")) == "sha256:abc"
    assert image_digest("docker", "i", lambda c, t: (0, docker, "")) == "sha256:def"
    assert image_digest("docker", "i", lambda c, t: (1, "", "No such image")) is None
    assert image_digest("docker", "i", lambda c, t: (0, "garbage", "")) is None


def _fake_runtime(digest_ok=True, report=None):
    calls = []

    def run(cmd, timeout):
        calls.append(cmd)
        if cmd[1:3] == ["image", "inspect"]:
            return (0, json.dumps([{"Id": "sha256:feed"}]), "") if digest_ok else (1, "", "missing")
        if cmd[1] == "run":
            out = next(a for a in cmd if a.endswith("target=/out")).split(",")[1].split("=", 1)[1]
            Path(out, "selftest.txt").write_text("x")
            return 0, report or _report(), ""
        return 0, "", ""
    return run, calls


def test_tier2_status_disabled_missing_image_and_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox, "work_root", lambda: tmp_path / "fx")
    which = lambda name: f"/bin/{name}" if name == "docker" else None
    run, calls = _fake_runtime()
    assert "off" in tier2_status(FxConfig(), run=run, which=which).reason
    assert calls == []  # disabled: no probing at all
    fx = FxConfig(enabled=True, runtime="docker")
    status = tier2_status(fx, run=run, which=which, cache=tmp_path / "s.json")
    assert status.available and status.digest == "sha256:feed" and status.cli == "docker"
    runs = sum(c[1] == "run" for c in calls)
    assert tier2_status(fx, run=run, which=which, cache=tmp_path / "s.json").available
    assert sum(c[1] == "run" for c in calls) == runs  # cached for this image digest
    tier2_status(fx, run=run, which=which, cache=tmp_path / "s.json", refresh=True)
    assert sum(c[1] == "run" for c in calls) == runs + 1
    run, _ = _fake_runtime(digest_ok=False)
    status = tier2_status(fx, run=run, which=which, cache=tmp_path / "s2.json")
    assert not status.available and "build-image --fx" in status.reason


def test_tier2_status_failed_selftest_disables_tier2(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox, "work_root", lambda: tmp_path / "fx")
    run, _ = _fake_runtime(report=_report(network_none=False))
    status = tier2_status(FxConfig(enabled=True, runtime="docker"), run=run, which=lambda n: "/bin/" + n,
                          cache=tmp_path / "s.json")
    assert not status.available and "network_none" in status.reason
    assert status.line().startswith("Tier 2: unavailable")


def test_tier2_status_without_any_runtime(tmp_path):
    status = tier2_status(FxConfig(enabled=True), which=lambda n: None, system="Linux", run=lambda c, t: (1, "", ""))
    assert not status.available and "install Docker or Podman" in status.reason


def test_default_run_kills_the_container_by_name_on_timeout(tmp_path):
    log = tmp_path / "log.jsonl"
    cli = tmp_path / "fakert"
    cli.write_text(f"#!{sys.executable}\nimport json, sys, time\n"
                   f"open({str(log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
                   "if sys.argv[1] == 'run':\n    time.sleep(60)\n")
    cli.chmod(0o755)
    start = time.monotonic()
    code, _, err = sandbox.default_run([str(cli), "run", "--rm", "--name", "editz-fx-abc", "i:1"], 1)
    assert code == 124 and "timed out" in err and time.monotonic() - start < 30
    calls = [json.loads(x) for x in log.read_text().splitlines()]
    assert ["kill", "--signal", "KILL", "editz-fx-abc"] in calls and ["rm", "-f", "editz-fx-abc"] in calls


def test_default_run_reports_a_missing_cli():
    code, _, err = sandbox.default_run(["/nonexistent/editz-no-such-cli", "run"], 5)
    assert code == 127 and "could not start" in err


def test_doctor_reports_tier2_without_failing_when_there_is_no_image():
    from editz.doctor import fx_checks
    checks = fx_checks(FxConfig(), Tier2Status(False, "no editz-fx:1 image: run `editz build-image --fx`", "docker"))
    assert all(c.ok for c in checks)
    assert any("Tier 2: unavailable (no editz-fx:1 image" in c.detail for c in checks)
    checks = fx_checks(FxConfig(), Tier2Status(False, "no container runtime found"))
    assert [c.name for c in checks] == ["Tier 2"] and checks[0].ok


def test_doctor_fails_when_the_selftest_fails_and_reports_the_digest():
    from editz.doctor import fx_checks
    bad = Tier2Status(False, "sandbox selftest failed: network_none: eth0", "docker", "sha256:feed")
    checks = fx_checks(FxConfig(), bad)
    assert any(c.name == "editz-fx image" and "sha256:feed" in c.detail for c in checks)
    failed = [c for c in checks if not c.ok]
    assert failed and "Tier 2 disabled" in failed[0].detail and "network_none" in failed[0].detail
    good = Tier2Status(True, "ok", "container", "sha256:feed", {"libraries": {"ok": True, "detail": "numpy 2"}})
    checks = fx_checks(FxConfig(enabled=True), good)
    assert all(c.ok for c in checks) and checks[-1].detail == "enabled"
    assert "apple/container" in checks[0].detail


def test_packaged_context_is_shipped(tmp_path, monkeypatch):
    import editz.config as config_mod
    root = Path(__file__).resolve().parents[2]
    monkeypatch.setattr(config_mod, "REPO_ROOT", root)
    context = sandbox.fx_context_dir()
    assert context == root / "container" / "fx"
    text = (context / "Containerfile").read_text()
    assert "python:3.12-slim@sha256:" in text and "--require-hashes" in text and "USER 65534:65534" in text
    pyproject = (root / "pyproject.toml").read_text()
    for name in ("Containerfile", "fxhost.py", "requirements.txt"):
        assert f'"container/fx/{name}" = "editz/_assets/container/fx/{name}"' in pyproject
    reqs = (context / "requirements.txt").read_text()
    assert all("--hash=sha256:" in block for block in reqs.split("==")[1:])


def test_build_image_fx_runs_a_native_build_then_the_selftest(monkeypatch, tmp_path):
    from typer.testing import CliRunner
    import editz.cli as cli_mod
    import editz.tier2.sandbox as sb
    ran = []
    monkeypatch.setattr(cli_mod, "run_passthrough", lambda cmd: ran.append(cmd) or 0)
    monkeypatch.setattr(sb, "fx_context_dir", lambda: tmp_path)
    monkeypatch.setattr(sb, "fx_runtime", lambda fx: "docker")
    monkeypatch.setattr(sb, "image_digest", lambda cli, image, run=None: "sha256:feed")
    monkeypatch.setattr(sb, "tier2_status", lambda fx, **kw: Tier2Status(True, "ok", "docker", "sha256:feed"))
    result = CliRunner().invoke(cli_mod.app, ["build-image", "--fx"])
    assert result.exit_code == 0, result.output
    assert ran == [["docker", "build", "--tag", "editz-fx:1", "--file", str(tmp_path / "Containerfile"), str(tmp_path)]]
    assert "sha256:feed" in result.output and "selftest: passed" in result.output
    monkeypatch.setattr(sb, "tier2_status", lambda fx, **kw: Tier2Status(False, "sandbox selftest failed: x", "docker"))
    assert CliRunner().invoke(cli_mod.app, ["build-image", "--fx"]).exit_code == 1


@pytest.mark.skipif(os.environ.get("EDITZ_SANDBOX_TESTS") != "1", reason="set EDITZ_SANDBOX_TESTS=1")
@pytest.mark.sandbox
def test_real_selftest_passes_and_a_weakened_profile_fails(tmp_path, monkeypatch):
    """On the selected runtime: the real profile passes; dropping --network none / --read-only / --user is caught."""
    fx = FxConfig(enabled=True, runtime=os.environ.get("EDITZ_CONTAINER", "auto"))
    monkeypatch.setattr(sandbox, "work_root", lambda: Path.home() / ".cache" / "editz" / "fx-tests")
    status = tier2_status(fx, refresh=True, cache=tmp_path / "s.json")
    assert status.available, status.reason
    # (the image itself also runs as nobody, so the user check is exercised with an explicit root user)
    for drop, instead in ((["--network", "none"], []), (["--read-only"], []), (["--cap-drop", "ALL"], []),
                          (["--user", "65534:65534"], ["--user", "0:0"])):
        def weakened(cmd, timeout, drop=drop, instead=instead):
            i = cmd.index(drop[0])
            return sandbox.default_run(cmd[:i] + instead + cmd[i + len(drop):], timeout)
        result = sandbox.run_selftest(fx, status.cli, run=weakened)
        assert not result.ok, f"selftest passed without {drop}"
