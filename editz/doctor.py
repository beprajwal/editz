import importlib.util
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from editz.config import Config, SdkConfig, fonts_root
from editz.fonts import FontError, load_catalog
from editz.raster import BytesRunner, run_bytes
from editz.runtime import build_run_cmd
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


def run_checks(
    cfg: SdkConfig,
    which: Callable[[str], str | None] = shutil.which,
    run: Runner = default_runner,
) -> list[Check]:
    cli = cfg.runtime
    path = which(cli)
    if path is None:
        return [Check(f"{cli} CLI", False, f"`{cli}` not on PATH")]
    checks = [Check(f"{cli} CLI", True, path)]

    code, out = run([cli, "--version"], PROBE_TIMEOUT)
    m = re.search(r"\d+\.\d+\.\d+", out)
    version = m.group(0) if m else "unknown"
    detail = version
    if cli == "container" and version == KNOWN_BAD_CONTAINER:
        # informational (ok): editz works around it by signalling containers by name
        detail += " (known bug: `container run` does not forward SIGINT/SIGTERM, upstream #1941; worked around)"
    checks.append(Check("runtime version", True, detail))

    code, _ = run(["/usr/bin/arch", "-x86_64", "/usr/bin/true"], PROBE_TIMEOUT)
    checks.append(Check("Rosetta", code == 0, "" if code == 0 else "softwareupdate --install-rosetta --agree-to-license"))

    if cli == "container":
        code, _ = run(["container", "system", "status"], PROBE_TIMEOUT)
        checks.append(Check("container system", code == 0, "" if code == 0 else "container system start"))

    code, _ = run([cli, "image", "inspect", cfg.image], PROBE_TIMEOUT)
    checks.append(Check("SDK image", code == 0, cfg.image if code == 0 else "missing: run `editz build-image`"))

    ffmpeg = which("ffmpeg")
    checks.append(Check("ffmpeg", ffmpeg is not None, "" if ffmpeg else "brew install ffmpeg"))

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
    """Host-side analysis dependencies: librosa (required), the optional `vision` extra and, when a runner
    is given, the ffmpeg filters/encoder the analysis stages use."""
    has_librosa = find_spec("librosa") is not None
    checks = [Check("librosa", has_librosa, "" if has_librosa else "missing: run `uv sync`")]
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
    return checks
