import importlib.util
import platform
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from editz.config import Config, FxConfig, SdkConfig, fonts_root
from editz.fonts import FontError, load_catalog
from editz.raster import BytesRunner, run_bytes
from editz.runtime import RuntimeUnavailable, build_run_cmd, select_runtime
from editz.sdkrun import json_lines
from editz.textpreview import TextError, libass_ffmpeg

Runner = Callable[[list[str], int], tuple[int, str]]

PROBE_TIMEOUT = 15
CONTAINER_TIMEOUT = 600
KNOWN_BAD_CONTAINER = "1.5.0"
SHIMS = ("ins-probe", "ins-telemetry", "ins-stitch-frames")
# One container run for all three (each run boots a VM): every shim prints {"name": ..., "version": ...}.
SHIM_VERSION_SCRIPT = "; ".join(f"{s} --version" for s in SHIMS)


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""


def default_runner(cmd: list[str], timeout: int) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)
    return p.returncode, p.stdout + p.stderr


def ffmpeg_hint(system: str) -> str:
    return "brew install ffmpeg" if system == "Darwin" else "install ffmpeg (e.g. `sudo apt-get install ffmpeg` or `sudo dnf install ffmpeg`)"


def engine_name(cli: str, run: Runner) -> str:
    """Which engine a docker/podman CLI talks to: its context (docker) and the server's name, for the report."""
    parts = []
    if cli == "docker":
        code, out = run(["docker", "context", "show"], PROBE_TIMEOUT)
        if code == 0 and out.strip():
            parts.append(f"context {out.strip().splitlines()[0]}")
    code, out = run([cli, "info", "--format", "{{.Name}}"], PROBE_TIMEOUT)
    if code == 0 and out.strip():
        parts.append(f"server {out.strip().splitlines()[0]}")
    return ", ".join(parts)


def _bytes(size: str) -> int:
    return int(size[:-1]) * {"k": 1 << 10, "m": 1 << 20, "g": 1 << 30}[size[-1].lower()]


def resource_check(cli: str, cfg: SdkConfig, run: Runner) -> Check:
    """docker/podman reject --cpus above the VM's CPU count; --memory above the VM's RAM gets OOM-killed."""
    code, out = run([cli, "info", "--format", "{{.NCPU}} {{.MemTotal}}"], PROBE_TIMEOUT)
    parts = out.split()
    if code != 0 or len(parts) != 2 or not all(p.isdigit() for p in parts):
        return Check("engine resources", True, "could not read the engine's CPU/memory")
    ncpu, mem = int(parts[0]), int(parts[1])
    problems = []
    if cfg.cpus > ncpu:
        problems.append(f"[sdk] cpus = {cfg.cpus} but the engine has {ncpu}: set cpus = {ncpu} or give the VM more")
    if _bytes(cfg.memory) > mem:
        problems.append(f"[sdk] memory = {cfg.memory} but the engine has {mem >> 30}g: lower it or give the VM more")
    return Check("engine resources", not problems, "; ".join(problems) or f"{ncpu} CPUs, {mem >> 30}g")


def engine_unreachable_hint(cli: str, system: str) -> str:
    if system == "Darwin":
        return f"`{cli} info` failed: start Docker Desktop, `colima start`, or OrbStack"
    return f"`{cli} info` failed: start the daemon (`sudo systemctl start {cli}`) and make sure your user may use it (docker group)"


def amd64_hint(cli: str, context: str, system: str) -> str:
    if system != "Darwin":
        return ("install qemu-user-static / binfmt: "
                "`docker run --privileged --rm tonistiigi/binfmt --install amd64`")
    if "colima" in context:
        return "Colima: `colima start --arch x86_64`, or `colima start --vm-type vz --vz-rosetta`"
    if "orbstack" in context:
        return "OrbStack runs amd64 images by default; update OrbStack"
    return "Docker Desktop: enable Rosetta for x86_64/amd64 emulation (Settings > General)"


def run_checks(
    cfg: SdkConfig,
    which: Callable[[str], str | None] = shutil.which,
    run: Runner = default_runner,
    system: str | None = None,
    machine: str | None = None,
) -> list[Check]:
    system = system or platform.system()
    machine = (machine or platform.machine()).lower()
    arm_host = machine in ("arm64", "aarch64")
    try:
        sel = select_runtime(cfg.runtime, which, ok=lambda c: run(c, PROBE_TIMEOUT)[0] == 0, system=system)
    except RuntimeUnavailable as e:
        return [Check("container runtime", False, e.message)]
    cli = sel.cli
    cfg = cfg.model_copy(update={"runtime": cli})
    path = which(cli)
    if path is None:
        return [Check(f"{cli} CLI", False, f"`{cli}` not on PATH")]
    checks = [Check(f"{cli} CLI", True, path)]
    if sel.note:
        checks.append(Check("runtime choice", True, sel.note))

    code, out = run([cli, "--version"], PROBE_TIMEOUT)
    m = re.search(r"\d+\.\d+\.\d+", out)
    version = m.group(0) if m else "unknown"
    detail = version
    if cli == "container" and version == KNOWN_BAD_CONTAINER:
        # informational (ok): editz works around it by signalling containers by name
        detail += " (known bug: `container run` does not forward SIGINT/SIGTERM, upstream #1941; worked around)"
    checks.append(Check("runtime version", True, detail))

    context = ""
    if cli == "container":
        if system == "Darwin" and arm_host:
            code, _ = run(["/usr/bin/arch", "-x86_64", "/usr/bin/true"], PROBE_TIMEOUT)
            checks.append(Check("Rosetta", code == 0, "" if code == 0 else "softwareupdate --install-rosetta --agree-to-license"))
        code, _ = run(["container", "system", "status"], PROBE_TIMEOUT)
        checks.append(Check("container system", code == 0, "" if code == 0 else "container system start"))
    else:
        code, _ = run([cli, "info"], PROBE_TIMEOUT)
        if code == 0:
            detail = engine_name(cli, run)
            context = detail.lower()
            checks.append(Check(f"{cli} engine", True, detail))
            checks.append(resource_check(cli, cfg, run))
        else:
            checks.append(Check(f"{cli} engine", False, engine_unreachable_hint(cli, system)))

    code, _ = run([cli, "image", "inspect", cfg.image], PROBE_TIMEOUT)
    has_image = code == 0
    checks.append(Check("SDK image", has_image, cfg.image if has_image else "missing: run `editz build-image`"))

    if cli != "container" and arm_host and has_image:
        code, out = run([cli, "run", "--rm", "--platform", "linux/amd64", "--entrypoint", "uname", cfg.image, "-m"],
                        CONTAINER_TIMEOUT)
        ok = code == 0 and "x86_64" in out
        checks.append(Check("amd64 emulation", ok, "" if ok else amd64_hint(cli, context, system)))

    ffmpeg = which("ffmpeg")
    checks.append(Check("ffmpeg", ffmpeg is not None, "" if ffmpeg else ffmpeg_hint(system)))

    if not all(c.ok for c in checks):
        return checks

    code, out = run(build_run_cmd(cfg, ["MediaSDKTest", "-help"]), CONTAINER_TIMEOUT)
    ok = "-inputs" in out
    checks.append(Check("MediaSDK runs", ok, "" if ok else f"exit {code}: {out[-400:]}"))

    if cfg.gl == "xvfb":
        code, out = run(build_run_cmd(cfg, ["glxinfo", "-B"]), CONTAINER_TIMEOUT)
        ok = "llvmpipe" in out
        checks.append(Check("software GL (xvfb)", ok, "" if ok else f"exit {code}: {out[-400:]}"))

    code, out = run(build_run_cmd(cfg, ["sh", "-c", SHIM_VERSION_SCRIPT]), CONTAINER_TIMEOUT)
    versions = {o.get("name"): o.get("version") for o in json_lines(out)}
    if code != 0 and not versions:  # the container run itself failed: don't blame the image
        for shim in SHIMS:
            checks.append(Check(f"shim {shim}", False, f"exit {code}: {out[-400:].strip()}"))
        return checks
    for shim in SHIMS:
        ok = shim in versions
        detail = f"v{versions[shim]}" if ok else "missing: rebuild with `editz build-image`"
        checks.append(Check(f"shim {shim}", ok, detail))

    return checks


FFMPEG_FILTERS = ("v360", "scdet", "signalstats")


def ffmpeg_names(run: Runner, flag: str) -> set[str]:
    """Names listed by `ffmpeg -filters` / `-encoders` (third column of each table row)."""
    code, out = run(["ffmpeg", "-hide_banner", flag], PROBE_TIMEOUT)
    names: set[str] = set()
    for line in out.splitlines():
        parts = line.split()
        if code == 0 and len(parts) >= 3 and re.fullmatch(r"[A-Z.]{2,8}", parts[0]):
            names.add(parts[1])
    return names


def ffmpeg_checks(run: Runner = default_runner) -> list[Check]:
    filters, encoders = ffmpeg_names(run, "-filters"), ffmpeg_names(run, "-encoders")
    missing = [f for f in FFMPEG_FILTERS if f not in filters]
    return [
        Check("ffmpeg filters", not missing,
              ", ".join(FFMPEG_FILTERS) if not missing else f"missing: {', '.join(missing)} (needs a full ffmpeg build)"),
        Check("ffmpeg libx264", "libx264" in encoders, "" if "libx264" in encoders else "no libx264 encoder in this ffmpeg"),
    ]


def analysis_checks(
    weights: Path, find_spec: Callable[[str], object | None] = importlib.util.find_spec,
    run: Runner | None = None,
) -> list[Check]:
    """Host-side analysis dependencies: the numpy beat backend (always there; librosa is an optional extra for
    comparison), the optional `vision` extra and, when a runner
    is given, the ffmpeg filters/encoder the analysis stages use."""
    has_librosa = find_spec("librosa") is not None
    extra = "; librosa also available (beat_backend = \"librosa\")" if has_librosa else ""
    checks = [Check("beat analysis", True, f"editz (numpy){extra}")]
    if run is not None:
        checks += ffmpeg_checks(run)
    if find_spec("ultralytics") is None:
        checks.append(Check("vision extra", True, "not installed (optional, for `editz track`: uv sync --extra vision)"))
        return checks
    missing = [m for m in ("torch", "lap") if find_spec(m) is None]
    if missing:
        checks.append(Check("vision extra", False, f"ultralytics installed but {', '.join(missing)} missing: "
                                                   "run `uv sync --extra vision`"))
    else:
        checks.append(Check("vision extra", True, "ultralytics, torch, lap installed"))
    detail = str(weights) if weights.exists() else f"{weights} not downloaded yet (fetched on the first `editz track`)"
    checks.append(Check("YOLO weights", True, detail))
    return checks


def text_checks(
    cfg: Config,
    run: BytesRunner = run_bytes,
    is_file: Callable[[Path], bool] = Path.is_file,
) -> list[Check]:
    """Plan 2c: an ffmpeg with libass for text, and the font library."""
    try:
        binary = libass_ffmpeg(cfg.text.ffmpeg, run, is_file)
        checks = [Check("ffmpeg with libass", True, binary)]
    except TextError as e:
        checks = [Check("ffmpeg with libass", False, str(e))]
    try:
        catalog = load_catalog(fonts_root(cfg))
        n = len(catalog.families)
        checks.append(Check("font library", n > 0, f"{n} families" if n else "empty: run `editz fonts sync`"))
    except FontError as e:
        checks.append(Check("font library", False, str(e)))
    return checks + graphics_checks(cfg)


def graphics_checks(cfg: Config, version: Callable[[], str | None] | None = None) -> list[Check]:
    """#36: the SVG renderer (resvg-py, a core dependency) and the graphic template library."""
    from editz.config import graphics_root
    from editz.graphics import GraphicsError, load_library, resvg_version

    v = (version or resvg_version)()
    checks = [Check("SVG renderer (resvg)", v is not None,
                    f"resvg-py {v}" if v else "resvg-py is missing: reinstall editz (`uv sync`)")]
    try:
        lib = load_library(graphics_root(cfg))
        user = sum(t.origin == "user" for t in lib.templates.values())
        detail = f"{len(lib.templates) - user} built-in, {user} yours"
        if lib.broken:
            detail += f"; skipped: {'; '.join(lib.broken)}"
        checks.append(Check("graphic templates", not lib.broken, detail))
    except (GraphicsError, OSError) as e:
        checks.append(Check("graphic templates", False, str(e)))
    return checks


def fx_checks(fx: FxConfig, status=None) -> list[Check]:
    """Tier 2 (spec §11.2): the runtime and the isolation it enforces, the editz-fx image digest and a fresh
    selftest. No image is not a failure ("Tier 2: unavailable"); an image whose selftest fails is, because Tier 2
    is then disabled even when [fx] enabled = true."""
    from editz.tier2.sandbox import ISOLATION, tier2_status
    status = status or tier2_status(fx, refresh=True, require_enabled=False)
    if status.cli is None:
        return [Check("Tier 2", True, f"unavailable ({status.reason})")]
    checks = [Check("Tier 2 runtime", True, ISOLATION.get(status.cli, status.cli))]
    if status.digest is None:
        checks.append(Check("editz-fx image", True, f"Tier 2: unavailable ({status.reason})"))
        return checks
    checks.append(Check("editz-fx image", True, f"{fx.image} {status.digest}"))
    if not status.available:
        checks.append(Check("Tier 2 sandbox selftest", False, f"Tier 2 disabled: {status.reason}"))
        return checks
    libraries = status.selftest.get("libraries", {}).get("detail", "")
    checks.append(Check("Tier 2 sandbox selftest", True, f"network, root, user, caps, limits, harness ok; {libraries}"))
    checks.append(Check("Tier 2", True, "enabled" if fx.enabled else "available, off ([fx] enabled = false)"))
    return checks
