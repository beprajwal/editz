# Plan 2a: Projects, SDK Shims, Probe/Telemetry/Stitch Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn a folder of Insta360 files into an `editz` project, and give it the first three container stages: `probe` (→ `probe.json`), `telemetry` (→ `telemetry/<id>/*.parquet`) and `stitch-frames` (→ the `stitched/<key>/` cache), plus the `import-stitched` fallback, all backed by three small C++ shims built into the SDK image.

**Architecture:** The Mac-side Python CLI owns project state (a `project.json` manifest plus `sources/` symlinks) and per-stage `status/<stage>.status.json` files. Container stages mount each source folder read-only at `/src/<n>` and the project read-write at `/project`, run one shim, and read its line-oriented JSON from stdout. The shims (`ins-probe`, `ins-telemetry`, `ins-stitch-frames`) are compiled in a `shims` build stage on top of the existing runtime stage, so only the binaries reach the final image. Every function that touches a subprocess takes an injected runner, so all Python logic is unit-tested without a container. Real-container smoke tests run against the sample photo.

**Tech Stack:** Python 3.12, typer, pydantic v2, pyarrow (parquet), pytest; C++17 / g++ 11.4, nlohmann-json 3.10.5 (Ubuntu jammy package), Insta360 MediaSDK 3.1.5, InsMetaDataSDK 2.0.2; apple/container 1.5.0 (Docker as fallback); host ffprobe.

---

**Facts this plan relies on (checked on this Mac on 2026-10-18):**
- The MediaSDK headers (`ins_stitcher.h`, `ins_common.h`) are **not** in the `.deb` or the image. They are only in `container/vendor/mediasdk-dev/include/`, which the current `container/.dockerignore` excludes. InsMetaDataSDK's headers are in the image at `/opt/InsMetaDataSDK/include`.
- `libMediaSDK.so` exports use `std::__cxx11::basic_string` (new ABI). Ubuntu 22.04's `g++` 11.4.0 links the shims against it with `-Wl,-rpath-link` to the SDK lib dir and no other tricks. `nlohmann-json3-dev` is version 3.10.5-2 in jammy.
- `GetMediaFileInfo({x5.insp})` returns `true` with **every field zero** (`media_type` 0 = VIDEO_NORMAL). Host `ffprobe` reads the `.insp` as `mjpeg` 11904×5952.
- `MetaDataParser::Parse` works on the `.insp`: `Insta360 X5`, firmware `v1.1.22_build1`, 6,240 gyro samples (timestamps step by 1000), 0 GPS, 0 exposure.
- `ImageStitcher` with `STITCH_TYPE::TEMPLATE` stitches the photo at 1920×960 in ~2 s inside the container (CPU, xvfb).
- The SDKs print chatter to **stdout** (e.g. `V3Reader::ReadHeader: total_size=…`), so the shims must keep stdout clean themselves.
- apple/container 1.5.0: `container builder start [--cpus N] [--memory M]`, `container builder stop`, `container builder delete [--force]`, `container image prune [--all]`. Docker: `docker image prune --force`. Other flags are as in Plan 1's Facts.
- Disk: ~54 GB free. A builder rebuilt from scratch needs up to ~44 GB of cache.

**How this plan was checked:** every Python file, test and edit below was replayed task by task on a fresh clone. Each "verify it fails" step failed and each "verify it passes" step passed, and the totals shown are the real ones (165 passed, 4 skipped at the end). The three shims were compiled against the real `editz-sdk:3.1.5` image with `scripts/shim-dev.sh`, and the photo smoke tests (Task 19) and `editz doctor` passed end to end with them. The new Containerfile `shims` stage itself was **not** built, to save disk; it runs the same `make` the dev script ran.

**Assumptions (flagged; change them here if wrong):**
1. **Insta360 naming.** `VID_<YYYYMMDD>_<HHMMSS>_<LL>_<NNN>.insv` is the video; `LL` = `00` for the first (or only) stream and `10` for the second stream of dual-file modes. `LRV_<YYYYMMDD>_<HHMMSS>_01_<NNN>.lrv` is its low-res proxy; `IMG_…_<LL>_<NNN>.insp` is a photo. Files that share (date, time, NNN) are one recording. This matches X3/X4 cards and the sample's `IMG_20250709_164528_00_005.insp`; no X5 video or LRV was available to confirm it. Unrecognised names still import, each as its own source with id = file stem and no LRV pairing. Extensions are matched case-insensitively (`.LRV` exists in the wild). Folders are scanned non-recursively (point at `DCIM/Camera01`, not the card root).
2. **Image-sequence file names** from `VideoStitcher::SetImageSequenceInfo` are unknown. editz never predicts them: it counts files with the image extension in `frames/` and requires the count to equal the frame range length. The `needs_video` test is where this gets confirmed.
3. A state callback with code 0 is informational, not an error.
4. Telemetry is read from the first stream file (`_00_`) of a recording.
5. Telemetry timestamps are stored as the SDK reports them (no unit conversion). `common.h` documents mixed units (`timestampMs // timestamp, in seconds`, exposure in ms, gyro unspecified).

**Out of scope (later plans):** proxy/candidates/beats/music/track (2b), looks/fonts/text (2c), reframe/compose/export (2d), agents and `editz run` (3). Not done here either: stripping CUDA libraries from the image (spike finding 4).

---

## File Structure

```
editz/
  config.py           # MODIFY: PathsConfig ([paths] projects_dir), projects_root()
  cli.py              # MODIFY: full-Config loading; new, add, probe, telemetry, stitch-frames, import-stitched; build-image --keep-builder
  runtime.py          # MODIFY: build_builder_start_cmd(), build_cleanup_cmds()
  proc.py             # MODIFY: run_streaming() (line callback), run_capture() (stdout/stderr split)
  doctor.py           # MODIFY: "shim <name>" checks from one container run
  fsutil.py           # NEW: atomic write_json(), read_json()
  status.py           # NEW: StageStatus, write/read status files, stage() context manager, outputs_exist()
  project.py          # NEW: file discovery + grouping (VID/LRV/IMG naming), Manifest/Source, create/add/load
  sdkrun.py           # NEW: guest mount layout (/src/<n>, /project), JSON-line parsing, exit-code hints
  ffprobe.py          # NEW: host ffprobe → VideoInfo (photo dims, imported MP4 checks)
  probe.py            # NEW: ins-probe → probe.json (ffprobe fallback, frame counts, incremental)
  telemetry.py        # NEW: ins-telemetry CSV → typed parquet + summary.json
  stitch.py           # NEW: StitchParams/StitchJob/ShimJob, frame ranges, cache key, stitch runner
  import_stitched.py  # NEW: Studio-exported MP4s → stitched/
container/
  .dockerignore       # MODIFY: let vendor/mediasdk-dev/include into the build context
  Containerfile       # MODIFY: name the runtime stage, add `shims` build stage, copy binaries
  shims/
    shim_common.h     # NEW: stdout/stderr split, JSON emit, helpers
    mediasdk_names.h  # NEW: SDKErrorCode / MediaFileType / feature-status / stitch-type / accessory names
    ins_probe.cc      # NEW
    ins_telemetry.cc  # NEW
    ins_stitch_frames.cc  # NEW
    Makefile          # NEW
scripts/
  shim-dev.sh         # NEW: compile shims against the current image and run a command (no rebuild)
tests/
  test_fsutil.py test_status.py test_project_grouping.py test_project.py test_cli_project.py
  test_sdkrun.py test_ffprobe.py test_probe.py test_telemetry.py test_stitch_model.py
  test_stitch_run.py test_import_stitched.py test_cli_stages.py      # NEW
  test_container_smoke.py                                          # NEW (opt-in, real image)
  test_config.py test_cli.py test_runtime.py test_proc.py test_doctor.py   # MODIFY
pyproject.toml        # MODIFY: pyarrow, pytest markers
config.toml           # MODIFY: commented [paths] example
.gitignore            # MODIFY: .shimbin/
docs/spike/2026-10-18-results.md  # MODIFY: shim findings
```

Boundaries: `project.py` knows files and manifests, not containers. `sdkrun.py` is the only module that maps host paths to guest paths. Each stage module (`probe`, `telemetry`, `stitch`, `import_stitched`) takes injected runners and returns data; `cli.py` only wires and prints. The shims know nothing about projects: they take paths and print JSON.

**Project layout produced by this plan:**

```
projects/<name>/
  project.json                 # {"version":1,"name","created_at","sources":[{"id","kind","files","lrv","added_at"}]}
  sources/                     # symlinks to the real .insv/.insp/.lrv files
  probe.json                   # {"sources": {"<id>": {kind, ok, error, media_type, width, height, fps, bitrate, duration_ms, frame_count, via}}}
  telemetry/<id>/              # gyro.parquet gps.parquet exposure.parquet timelapse.parquet summary.json
  stitched/<key>/              # job.json shim-job.json frames/ result.json   (or clip.mp4 when imported)
  stitched/imported/           # MP4s imported without a job
  status/<stage>.status.json   # {"stage","status":"ok|failed|skipped","error","duration_s","started_at"}
```

**Commands to know:** `uv run pytest -q` (all unit tests, no container), `scripts/shim-dev.sh -- <cmd>` (compile shims into `.shimbin/` and run them in the current image), `uv run editz build-image --keep-builder` (rebuild, keep the cache for the next rebuild).

---

## Tasks

### Task 1: `[paths] projects_dir` config and full-config CLI loading

**Files:**
- Modify: `editz/config.py`
- Modify: `editz/cli.py`
- Modify: `config.toml`
- Test: `tests/test_config.py`

- [ ] **Step 1: Write the failing tests**

Append to the end of `tests/test_config.py`:

```python


def test_projects_root_default_under_repo(isolated):
    cwd, repo = isolated
    assert config_mod.projects_root(Config()) == repo / "projects"


def test_projects_root_from_config(isolated, tmp_path: Path):
    cwd, repo = isolated
    (repo / "config.toml").write_text(f'[paths]\nprojects_dir = "{tmp_path / "elsewhere"}"\n')
    assert config_mod.projects_root(load_config()) == tmp_path / "elsewhere"


def test_projects_root_relative_is_under_repo(isolated):
    cwd, repo = isolated
    (repo / "config.toml").write_text('[paths]\nprojects_dir = "work/projects"\n')
    assert config_mod.projects_root(load_config()) == repo / "work" / "projects"


def test_paths_rejects_unknown_key(tmp_path: Path):
    p = tmp_path / "config.toml"
    p.write_text('[paths]\nprojectsdir = "x"\n')
    with pytest.raises(ValidationError):
        load_config(p)
```

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest tests/test_config.py -q`
Expected: FAIL with `AttributeError: module 'editz.config' has no attribute 'projects_root'`

- [ ] **Step 3: Add `PathsConfig` and `projects_root()`**

In `editz/config.py`, replace:

```python
class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sdk: SdkConfig = SdkConfig()
```

with:

```python
class PathsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    projects_dir: Path | None = None  # default: <repo root>/projects; relative paths are relative to the repo root


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sdk: SdkConfig = SdkConfig()
    paths: PathsConfig = PathsConfig()


def projects_root(cfg: Config) -> Path:
    """Where `editz new` creates projects. Read REPO_ROOT at call time so tests can patch it."""
    p = cfg.paths.projects_dir
    if p is None:
        return REPO_ROOT / "projects"
    p = p.expanduser()
    return p if p.is_absolute() else REPO_ROOT / p
```

- [ ] **Step 4: Run the config tests**

Run: `uv run pytest tests/test_config.py -q`
Expected: PASS (`18 passed`)

- [ ] **Step 5: Make the CLI load the whole `Config` (later commands need `[paths]`)**

In `editz/cli.py`, replace:

```python
from editz.config import SdkConfig, find_config_path, load_config
```

with:

```python
from editz.config import Config, SdkConfig, find_config_path, load_config
```

Then replace:

```python
def _load_config() -> tuple[SdkConfig, Path | None]:
    """Resolve and load config; on any problem print one line to stderr and exit 2."""
    path: Path | None = None
    try:
        path = find_config_path()
        return load_config(path).sdk, path
```

with:

```python
def _load_config() -> tuple[Config, Path | None]:
    """Resolve and load config; on any problem print one line to stderr and exit 2."""
    path: Path | None = None
    try:
        path = find_config_path()
        return load_config(path), path
```

Then replace:

```python
    cfg, _ = _load_config()
    return cfg if gl is None else cfg.model_copy(update={"gl": gl})
```

with:

```python
    cfg, _ = _load_config()
    return cfg.sdk if gl is None else cfg.sdk.model_copy(update={"gl": gl})
```

Then replace:

```python
    cmd = build_build_cmd(cfg, container_dir)
```

with:

```python
    cmd = build_build_cmd(cfg.sdk, container_dir)
```

Then replace:

```python
    checks = run_checks(cfg)
```

with:

```python
    checks = run_checks(cfg.sdk)
```

- [ ] **Step 6: Document the new key in `config.toml`**

Append to the end of `config.toml`:

```toml

[paths]
# projects_dir = "projects"  # default: <repo>/projects; relative paths are relative to the repo root
```

- [ ] **Step 7: Run the whole suite**

Run: `uv run pytest -q`
Expected: PASS (`62 passed`)

- [ ] **Step 8: Commit**

```bash
git add editz/config.py editz/cli.py config.toml tests/test_config.py
git commit -m "feat: [paths] projects_dir config"
```

---

### Task 2: Atomic JSON writes and stage status files

**Files:**
- Create: `editz/fsutil.py`
- Create: `editz/status.py`
- Test: `tests/test_fsutil.py`
- Test: `tests/test_status.py`

- [ ] **Step 1: Write the failing fsutil tests**

Create `tests/test_fsutil.py`:

```python
from pathlib import Path

from editz.fsutil import read_json, write_json


def test_write_then_read_roundtrip(tmp_path: Path):
    p = tmp_path / "a" / "b" / "x.json"
    write_json(p, {"b": 1, "a": [1, 2]})
    assert read_json(p) == {"a": [1, 2], "b": 1}
    assert p.read_text().endswith("\n")


def test_write_leaves_no_temp_files(tmp_path: Path):
    p = tmp_path / "x.json"
    write_json(p, {"v": 1})
    write_json(p, {"v": 2})
    assert read_json(p) == {"v": 2}
    assert [f.name for f in tmp_path.iterdir()] == ["x.json"]


def test_failed_write_keeps_old_file(tmp_path: Path):
    p = tmp_path / "x.json"
    write_json(p, {"v": 1})
    try:
        write_json(p, {"v": object()})
    except TypeError:
        pass
    assert read_json(p) == {"v": 1}
    assert [f.name for f in tmp_path.iterdir()] == ["x.json"]
```

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest tests/test_fsutil.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.fsutil'`

- [ ] **Step 3: Implement `editz/fsutil.py`**

Create `editz/fsutil.py`:

```python
import json
import os
import tempfile
from pathlib import Path
from typing import Any


def write_json(path: Path, data: Any) -> None:
    """Write JSON atomically (temp file in the same dir, then rename), creating parents."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2, sort_keys=True)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def read_json(path: Path) -> Any:
    with path.open() as f:
        return json.load(f)
```

- [ ] **Step 4: Run the fsutil tests**

Run: `uv run pytest tests/test_fsutil.py -q`
Expected: PASS (`3 passed`)

- [ ] **Step 5: Write the failing status tests**

Create `tests/test_status.py`:

```python
from datetime import UTC, datetime
from pathlib import Path

import pytest

from editz.status import StageStatus, outputs_exist, read_status, stage, status_path, write_status

T0 = datetime(2026, 10, 18, 12, 0, tzinfo=UTC)


def fake_clock(*values: float):
    it = iter(values)
    return lambda: next(it)


def test_status_path_project_and_reel(tmp_path: Path):
    assert status_path(tmp_path, "probe") == tmp_path / "status" / "probe.status.json"
    assert status_path(tmp_path, "compose", reel=2) == tmp_path / "status" / "2" / "compose.status.json"


def test_write_read_roundtrip(tmp_path: Path):
    s = StageStatus(stage="probe", status="ok", duration_s=1.5, started_at=T0)
    write_status(tmp_path, s)
    assert read_status(tmp_path, "probe") == s


def test_read_missing_is_none(tmp_path: Path):
    assert read_status(tmp_path, "probe") is None


def test_stage_ok(tmp_path: Path):
    with stage(tmp_path, "probe", clock=fake_clock(10.0, 12.25), now=lambda: T0):
        pass
    s = read_status(tmp_path, "probe")
    assert (s.status, s.error, s.duration_s, s.started_at) == ("ok", None, 2.25, T0)


def test_stage_failed_records_error_and_reraises(tmp_path: Path):
    with pytest.raises(RuntimeError, match="boom"):
        with stage(tmp_path, "telemetry", clock=fake_clock(0.0, 1.0), now=lambda: T0):
            raise RuntimeError("boom")
    s = read_status(tmp_path, "telemetry")
    assert (s.status, s.error) == ("failed", "boom")


def test_stage_interrupt_recorded(tmp_path: Path):
    with pytest.raises(KeyboardInterrupt):
        with stage(tmp_path, "stitch-frames", clock=fake_clock(0.0, 1.0), now=lambda: T0):
            raise KeyboardInterrupt
    assert read_status(tmp_path, "stitch-frames").error == "interrupted"


def test_stage_skipped(tmp_path: Path):
    with stage(tmp_path, "probe", reel=1, clock=fake_clock(0.0, 0.0), now=lambda: T0) as run:
        run.skip("probe.json up to date")
    s = read_status(tmp_path, "probe", reel=1)
    assert (s.status, s.error) == ("skipped", "probe.json up to date")


def test_outputs_exist(tmp_path: Path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_text("")
    assert outputs_exist([a]) is True
    assert outputs_exist([a, b]) is False
    assert outputs_exist([]) is False
```

- [ ] **Step 6: Run them to verify they fail**

Run: `uv run pytest tests/test_status.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.status'`

- [ ] **Step 7: Implement `editz/status.py`**

Create `editz/status.py`:

```python
"""Per-stage status files: status/<stage>.status.json (or status/<reel>/<stage>.status.json)."""
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from editz.fsutil import read_json, write_json

State = Literal["ok", "failed", "skipped"]


class StageStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stage: str
    status: State
    error: str | None = None
    duration_s: float
    started_at: datetime


def status_path(project_dir: Path, stage: str, reel: int | None = None) -> Path:
    base = project_dir / "status"
    if reel is not None:
        base = base / str(reel)
    return base / f"{stage}.status.json"


def write_status(project_dir: Path, status: StageStatus, reel: int | None = None) -> Path:
    path = status_path(project_dir, status.stage, reel)
    write_json(path, status.model_dump(mode="json"))
    return path


def read_status(project_dir: Path, stage: str, reel: int | None = None) -> StageStatus | None:
    path = status_path(project_dir, stage, reel)
    if not path.exists():
        return None
    return StageStatus.model_validate(read_json(path))


def outputs_exist(outputs: Sequence[Path]) -> bool:
    """True when every output exists: the stage can be skipped on a re-run."""
    return bool(outputs) and all(p.exists() for p in outputs)


class StageRun:
    def __init__(self) -> None:
        self.skipped_reason: str | None = None

    def skip(self, reason: str) -> None:
        """Mark the stage as skipped (e.g. outputs already exist). The with-block should then return."""
        self.skipped_reason = reason


@contextmanager
def stage(
    project_dir: Path,
    name: str,
    reel: int | None = None,
    clock: Callable[[], float] = time.monotonic,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Iterator[StageRun]:
    """Record a stage's outcome. Exceptions (incl. Ctrl-C) are recorded as `failed` and re-raised."""
    started_at = now()
    t0 = clock()
    run = StageRun()

    def record(state: State, error: str | None) -> None:
        write_status(
            project_dir,
            StageStatus(stage=name, status=state, error=error, duration_s=round(clock() - t0, 3), started_at=started_at),
            reel,
        )

    try:
        yield run
    except KeyboardInterrupt:
        record("failed", "interrupted")
        raise
    except BaseException as e:
        record("failed", str(e) or type(e).__name__)
        raise
    if run.skipped_reason is not None:
        record("skipped", run.skipped_reason)
    else:
        record("ok", None)
```

- [ ] **Step 8: Run the status tests**

Run: `uv run pytest tests/test_status.py -q`
Expected: PASS (`8 passed`)

- [ ] **Step 9: Commit**

```bash
git add editz/fsutil.py editz/status.py tests/test_fsutil.py tests/test_status.py
git commit -m "feat: atomic json writes and stage status files"
```

---

### Task 3: Source discovery and Insta360 file grouping

**Files:**
- Create: `editz/project.py`
- Test: `tests/test_project_grouping.py`

- [ ] **Step 1: Write the failing grouping tests**

Create `tests/test_project_grouping.py`:

```python
from pathlib import Path

import pytest

from editz.project import ProjectError, check_mountable, collect_files, group_sources, validate_name


def touch(d: Path, *names: str) -> list[Path]:
    d.mkdir(parents=True, exist_ok=True)
    out = []
    for n in names:
        (d / n).write_bytes(b"x")
        out.append((d / n).resolve())
    return out


def test_pairs_lrv_with_insv(tmp_path: Path):
    files = touch(tmp_path, "VID_20261012_101500_00_007.insv", "LRV_20261012_101500_01_007.lrv")
    groups, warnings = group_sources(files)
    assert warnings == []
    (g,) = groups
    assert (g.id, g.kind) == ("VID_20261012_101500_007", "video")
    assert [f.name for f in g.files] == ["VID_20261012_101500_00_007.insv"]
    assert g.lrv.name == "LRV_20261012_101500_01_007.lrv"


def test_dual_stream_insv_grouped_in_lens_order(tmp_path: Path):
    files = touch(tmp_path, "VID_20261012_101500_10_007.insv", "VID_20261012_101500_00_007.insv")
    (g,) = group_sources(files)[0]
    assert [f.name for f in g.files] == ["VID_20261012_101500_00_007.insv", "VID_20261012_101500_10_007.insv"]
    assert g.lrv is None


def test_uppercase_extensions(tmp_path: Path):
    files = touch(tmp_path, "VID_20261012_101500_00_007.INSV", "LRV_20261012_101500_01_007.LRV")
    (g,) = group_sources(files)[0]
    assert g.lrv is not None


def test_different_sequence_numbers_are_different_recordings(tmp_path: Path):
    files = touch(tmp_path, "VID_20261012_101500_00_007.insv", "LRV_20261012_101500_01_008.lrv")
    groups, warnings = group_sources(files)
    assert [g.id for g in groups] == ["VID_20261012_101500_007"]
    assert groups[0].lrv is None
    assert warnings == ["skipping LRV_20261012_101500_01_008.lrv: no matching .insv"]


def test_photo_and_unrecognised_names(tmp_path: Path):
    files = touch(tmp_path, "IMG_20250709_164528_00_005.insp", "my clip.insv")
    groups, _ = group_sources(files)
    assert [(g.id, g.kind) for g in groups] == [("IMG_20250709_164528_005", "photo"), ("my clip", "video")]


def test_collect_files_expands_folder_non_recursively(tmp_path: Path):
    touch(tmp_path / "card", "VID_20261012_101500_00_007.insv", "notes.txt")
    touch(tmp_path / "card" / "sub", "VID_20261012_111500_00_008.insv")
    files = collect_files([tmp_path / "card"])
    assert [f.name for f in files] == ["VID_20261012_101500_00_007.insv"]


def test_collect_files_dedupes(tmp_path: Path):
    (f,) = touch(tmp_path, "VID_20261012_101500_00_007.insv")
    assert collect_files([f, tmp_path]) == [f]


@pytest.mark.parametrize("name", ["clip.mp4", "missing.insv"])
def test_collect_files_rejects(tmp_path: Path, name: str):
    if name.endswith(".mp4"):
        touch(tmp_path, name)
    with pytest.raises(ProjectError):
        collect_files([tmp_path / name])


def test_collect_files_rejects_unmountable_path(tmp_path: Path):
    files = touch(tmp_path / "a,b", "VID_20261012_101500_00_007.insv")
    with pytest.raises(ProjectError, match="','"):
        collect_files(files)


def test_check_mountable_rejects_equals():
    with pytest.raises(ProjectError):
        check_mountable(Path("/x=y/clip.insv"))


@pytest.mark.parametrize("bad", ["", "../x", "a/b", "-x", "a b"])
def test_validate_name_rejects(bad: str):
    with pytest.raises(ProjectError):
        validate_name(bad)
```

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest tests/test_project_grouping.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.project'`

- [ ] **Step 3: Implement the discovery/grouping half of `editz/project.py`**

Create `editz/project.py`:

```python
"""Projects: projects/<name>/ with sources/ symlinks and a project.json manifest.

Insta360 file naming (assumed; see the plan's "Assumptions"):
  VID_<YYYYMMDD>_<HHMMSS>_<LL>_<NNN>.insv   LL = 00 (lens/stream 1), 10 (stream 2 on dual-file modes)
  LRV_<YYYYMMDD>_<HHMMSS>_01_<NNN>.lrv      low-res proxy of the same recording
  IMG_<YYYYMMDD>_<HHMMSS>_<LL>_<NNN>.insp   photo
Files sharing (date, time, NNN) are one recording. Extensions are matched case-insensitively.
"""
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from editz.runtime import Mount

VIDEO_EXT = ".insv"
PHOTO_EXT = ".insp"
LRV_EXT = ".lrv"
SOURCE_EXTS = (VIDEO_EXT, PHOTO_EXT, LRV_EXT)

_NAME_RE = re.compile(r"^(?P<prefix>VID|IMG|LRV)_(?P<date>\d{8})_(?P<time>\d{6})_(?P<lens>\d{2})_(?P<seq>\d{3})$", re.I)
_PROJECT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class ProjectError(Exception):
    pass


def check_mountable(path: Path) -> None:
    """Reject paths the container bind-mount syntax can't express (see runtime.Mount)."""
    try:
        Mount(path, "/check")
    except ValueError as e:
        raise ProjectError(f"{path}: {e}; rename it or move it to a path without ',' or '='") from e


def validate_name(name: str) -> None:
    if not _PROJECT_NAME_RE.match(name):
        raise ProjectError(f"invalid project name {name!r}: use letters, digits, '.', '_' or '-' (max 64)")


def collect_files(srcs: Sequence[Path]) -> list[Path]:
    """Expand folders (non-recursive), keep Insta360 files, resolve, de-duplicate, keep order stable."""
    out: list[Path] = []
    seen: set[Path] = set()
    for src in srcs:
        p = src.expanduser()
        if not p.exists():
            raise ProjectError(f"not found: {p}")
        if p.is_dir():
            found = sorted(f for f in p.iterdir() if f.is_file() and f.suffix.lower() in SOURCE_EXTS)
            if not found:
                raise ProjectError(f"no .insv/.insp/.lrv files in {p}")
        elif p.suffix.lower() in SOURCE_EXTS:
            found = [p]
        else:
            raise ProjectError(f"unsupported file (want .insv, .insp or .lrv): {p}")
        for f in found:
            r = f.resolve()
            check_mountable(r)
            if r not in seen:
                seen.add(r)
                out.append(r)
    return out


@dataclass
class SourceGroup:
    id: str
    kind: Literal["video", "photo"]
    files: list[Path]
    lrv: Path | None = None


def _key(path: Path) -> tuple[str, tuple[str, ...], str]:
    """(kind, recording key, lens) for a file. Unrecognised names are their own recording."""
    ext = path.suffix.lower()
    kind = "photo" if ext == PHOTO_EXT else "video"
    m = _NAME_RE.match(path.stem)
    if m and (m["prefix"].upper() == "LRV") == (ext == LRV_EXT):
        return kind, (m["date"], m["time"], m["seq"]), m["lens"]
    return kind, ("stem", path.stem), "00"


def _group_id(kind: str, rec: tuple[str, ...]) -> str:
    if rec[0] == "stem":
        return rec[1]
    prefix = "IMG" if kind == "photo" else "VID"
    return f"{prefix}_{rec[0]}_{rec[1]}_{rec[2]}"


def group_sources(files: Sequence[Path]) -> tuple[list[SourceGroup], list[str]]:
    """Group files into recordings: multi-stream .insv/.insp in lens order, plus the matching .lrv."""
    mains: dict[tuple, list[tuple[str, Path]]] = {}
    lrvs: dict[tuple, list[Path]] = {}
    warnings: list[str] = []
    for f in files:
        kind, rec, lens = _key(f)
        if f.suffix.lower() == LRV_EXT:
            lrvs.setdefault((kind, rec), []).append(f)
        else:
            mains.setdefault((kind, rec), []).append((lens, f))
    groups: list[SourceGroup] = []
    for (kind, rec), members in mains.items():
        members.sort(key=lambda lf: (lf[0], lf[1].name))
        lrv_list = sorted(lrvs.pop((kind, rec), []))
        if len(lrv_list) > 1:
            warnings.append(f"several LRVs for {_group_id(kind, rec)}; using {lrv_list[0].name}")
        groups.append(SourceGroup(
            id=_group_id(kind, rec), kind=kind, files=[f for _, f in members], lrv=lrv_list[0] if lrv_list else None,
        ))
    for lrv_list in lrvs.values():
        for f in lrv_list:
            warnings.append(f"skipping {f.name}: no matching .insv")
    groups.sort(key=lambda g: g.id)
    return groups, warnings
```

- [ ] **Step 4: Run the grouping tests**

Run: `uv run pytest tests/test_project_grouping.py -q`
Expected: PASS (`16 passed`)

- [ ] **Step 5: Commit**

```bash
git add editz/project.py tests/test_project_grouping.py
git commit -m "feat: discover and group insta360 source files"
```

---

### Task 4: Project manifest: create, add, load

**Files:**
- Modify: `editz/project.py`
- Test: `tests/test_project.py`

- [ ] **Step 1: Write the failing project tests**

Create `tests/test_project.py`:

```python
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from editz.project import ProjectError, add_sources, create_project, load_project

T1 = datetime(2026, 10, 18, 9, 0, tzinfo=UTC)
T2 = datetime(2026, 10, 19, 9, 0, tzinfo=UTC)


def touch(d: Path, *names: str) -> list[Path]:
    d.mkdir(parents=True, exist_ok=True)
    for n in names:
        (d / n).write_bytes(b"x")
    return [d / n for n in names]


@pytest.fixture
def card(tmp_path: Path) -> Path:
    touch(tmp_path / "card", "VID_20261012_101500_00_007.insv", "LRV_20261012_101500_01_007.lrv")
    return tmp_path / "card"


def test_create_project_links_sources_and_writes_manifest(tmp_path: Path, card: Path):
    root = tmp_path / "projects"
    project, report = create_project(root, "trip", [card], now=lambda: T1)
    assert report.added == ["VID_20261012_101500_007"]
    assert project.root == (root / "trip").resolve()
    link = project.sources_dir / "VID_20261012_101500_00_007.insv"
    assert link.is_symlink() and link.resolve() == (card / "VID_20261012_101500_00_007.insv").resolve()
    data = json.loads(project.manifest_path.read_text())
    assert data["name"] == "trip" and data["version"] == 1
    assert data["sources"] == [{
        "id": "VID_20261012_101500_007",
        "kind": "video",
        "files": ["VID_20261012_101500_00_007.insv"],
        "lrv": "LRV_20261012_101500_01_007.lrv",
        "added_at": "2026-10-18T09:00:00Z",
    }]


def test_create_refuses_existing(tmp_path: Path, card: Path):
    create_project(tmp_path / "p", "trip", [card])
    with pytest.raises(ProjectError, match="already exists"):
        create_project(tmp_path / "p", "trip", [card])


def test_create_refuses_lrv_only(tmp_path: Path):
    (lrv,) = touch(tmp_path / "c", "LRV_20261012_101500_01_007.lrv")
    with pytest.raises(ProjectError, match="no usable sources"):
        create_project(tmp_path / "p", "trip", [lrv])
    assert not (tmp_path / "p" / "trip").exists()


def test_add_new_clip_and_late_lrv(tmp_path: Path):
    (insv,) = touch(tmp_path / "c1", "VID_20261012_101500_00_007.insv")
    project, _ = create_project(tmp_path / "p", "trip", [insv], now=lambda: T1)
    touch(tmp_path / "c1", "LRV_20261012_101500_01_007.lrv")
    touch(tmp_path / "c2", "VID_20261013_080000_00_001.insv")
    report = add_sources(project, [tmp_path / "c1", tmp_path / "c2"], now=lambda: T2)
    assert report.added == ["VID_20261013_080000_001"]
    assert report.lrv_attached == ["VID_20261012_101500_007"]
    reloaded = load_project(tmp_path / "p", "trip")
    assert [s.id for s in reloaded.manifest.sources] == ["VID_20261012_101500_007", "VID_20261013_080000_001"]
    assert reloaded.source("VID_20261013_080000_001").added_at == T2
    assert reloaded.source("VID_20261012_101500_007").lrv == "LRV_20261012_101500_01_007.lrv"


def test_add_same_files_twice_is_unchanged(tmp_path: Path, card: Path):
    project, _ = create_project(tmp_path / "p", "trip", [card])
    report = add_sources(project, [card])
    assert report.added == [] and report.unchanged == ["VID_20261012_101500_007"]


def test_add_conflicting_name_from_other_folder(tmp_path: Path, card: Path):
    project, _ = create_project(tmp_path / "p", "trip", [card])
    (other,) = touch(tmp_path / "other", "VID_20261012_101500_00_007.insv")
    report = add_sources(project, [other])
    assert report.added == []
    assert "different files" in report.warnings[0]


def test_load_by_path_and_missing(tmp_path: Path, card: Path):
    project, _ = create_project(tmp_path / "p", "trip", [card])
    assert load_project(tmp_path / "elsewhere", str(project.root)).name == "trip"
    with pytest.raises(ProjectError, match="no project"):
        load_project(tmp_path / "p", "nope")


def test_host_path_reports_missing_target(tmp_path: Path, card: Path):
    project, _ = create_project(tmp_path / "p", "trip", [card])
    (card / "VID_20261012_101500_00_007.insv").unlink()
    with pytest.raises(ProjectError, match="drive mounted"):
        project.host_path("VID_20261012_101500_00_007.insv")


def test_source_lookup_error_lists_known(tmp_path: Path, card: Path):
    project, _ = create_project(tmp_path / "p", "trip", [card])
    with pytest.raises(ProjectError, match="VID_20261012_101500_007"):
        project.source("nope")
```

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest tests/test_project.py -q`
Expected: FAIL with `ImportError: cannot import name 'add_sources' from 'editz.project'`

- [ ] **Step 3: Extend the imports of `editz/project.py`**

In `editz/project.py`, replace:

```python
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from editz.runtime import Mount
```

with:

```python
import re
import shutil
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from editz.fsutil import read_json, write_json
from editz.runtime import Mount
```

- [ ] **Step 4: Add the manifest models and project operations**

Append to the end of `editz/project.py`:

```python


class Source(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    kind: Literal["video", "photo"]
    files: list[str]  # names inside sources/, stitch inputs in order (lens 00 first)
    lrv: str | None = None  # name inside sources/
    added_at: datetime


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    name: str
    created_at: datetime
    sources: list[Source] = []


@dataclass
class Project:
    root: Path
    manifest: Manifest

    @property
    def name(self) -> str:
        return self.manifest.name

    @property
    def manifest_path(self) -> Path:
        return self.root / "project.json"

    @property
    def sources_dir(self) -> Path:
        return self.root / "sources"

    @property
    def probe_path(self) -> Path:
        return self.root / "probe.json"

    @property
    def telemetry_dir(self) -> Path:
        return self.root / "telemetry"

    @property
    def stitched_dir(self) -> Path:
        return self.root / "stitched"

    def source(self, source_id: str) -> Source:
        for s in self.manifest.sources:
            if s.id == source_id:
                return s
        known = ", ".join(s.id for s in self.manifest.sources) or "none"
        raise ProjectError(f"no source {source_id!r} in project {self.name} (known: {known})")

    def host_path(self, name: str) -> Path:
        """Resolve a sources/ symlink to the real file; fail clearly if its target is gone."""
        link = self.sources_dir / name
        target = link.resolve()
        if not target.exists():
            raise ProjectError(f"source file missing: {link} -> {target} (is the drive mounted?)")
        return target

    def save(self) -> None:
        write_json(self.manifest_path, self.manifest.model_dump(mode="json"))


@dataclass
class AddReport:
    added: list[str] = field(default_factory=list)
    lrv_attached: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def project_dir(root: Path, name: str) -> Path:
    validate_name(name)
    return root / name


def load_project(root: Path, name_or_path: str) -> Project:
    """Load by name under `root`, or by a path to a project folder."""
    candidate = Path(name_or_path).expanduser()
    if "/" in name_or_path and (candidate / "project.json").is_file():
        pdir = candidate.resolve()
    else:
        pdir = project_dir(root, name_or_path)
    manifest_path = pdir / "project.json"
    if not manifest_path.is_file():
        raise ProjectError(f"no project at {pdir} (create it with `editz new {name_or_path} <src>...`)")
    return Project(pdir, Manifest.model_validate(read_json(manifest_path)))


def _link(project: Project, target: Path) -> str:
    """Create sources/<name> -> target. Re-linking the same target is a no-op."""
    link = project.sources_dir / target.name
    if link.is_symlink() or link.exists():
        if link.resolve() != target:
            raise ProjectError(f"{link} already links to {link.resolve()}, not {target}")
        return target.name
    link.symlink_to(target)
    return target.name


def _apply(project: Project, groups: Sequence[SourceGroup], now: datetime, report: AddReport) -> None:
    by_id = {s.id: s for s in project.manifest.sources}
    for g in groups:
        existing = by_id.get(g.id)
        if existing is None:
            src = Source(
                id=g.id, kind=g.kind, files=[_link(project, f) for f in g.files],
                lrv=_link(project, g.lrv) if g.lrv else None, added_at=now,
            )
            project.manifest.sources.append(src)
            by_id[g.id] = src
            report.added.append(g.id)
            continue
        if [project.host_path(n) for n in existing.files] != g.files:
            report.warnings.append(f"{g.id} is already in the project with different files; skipped")
            continue
        if g.lrv and existing.lrv is None:
            existing.lrv = _link(project, g.lrv)
            report.lrv_attached.append(g.id)
        else:
            report.unchanged.append(g.id)


def create_project(
    root: Path, name: str, srcs: Sequence[Path], now: Callable[[], datetime] = lambda: datetime.now(UTC)
) -> tuple[Project, AddReport]:
    pdir = project_dir(root, name)
    if pdir.exists():
        raise ProjectError(f"project already exists: {pdir} (use `editz add {name} <src>...`)")
    check_mountable(pdir.absolute())
    groups, warnings = group_sources(collect_files(srcs))
    if not groups:
        raise ProjectError("no usable sources (an .lrv alone can't be a source)")
    t = now()
    (pdir / "sources").mkdir(parents=True)
    try:
        project = Project(pdir.resolve(), Manifest(name=name, created_at=t))
        report = AddReport(warnings=warnings)
        _apply(project, groups, t, report)
        project.save()
    except BaseException:
        shutil.rmtree(pdir, ignore_errors=True)
        raise
    return project, report


def add_sources(
    project: Project, srcs: Sequence[Path], now: Callable[[], datetime] = lambda: datetime.now(UTC)
) -> AddReport:
    groups, warnings = group_sources(collect_files(srcs))
    report = AddReport(warnings=warnings)
    project.sources_dir.mkdir(exist_ok=True)
    _apply(project, groups, now(), report)
    project.save()
    return report
```

- [ ] **Step 5: Run the project tests**

Run: `uv run pytest tests/test_project.py tests/test_project_grouping.py -q`
Expected: PASS (`25 passed`)

- [ ] **Step 6: Commit**

```bash
git add editz/project.py tests/test_project.py
git commit -m "feat: project manifest with source symlinks"
```

---

### Task 5: `editz new` and `editz add`

**Files:**
- Modify: `editz/cli.py`
- Test: `tests/test_cli_project.py`

- [ ] **Step 1: Write the failing CLI tests**

Create `tests/test_cli_project.py`:

```python
from pathlib import Path

from typer.testing import CliRunner

import editz.config as config_mod
from editz.cli import app

runner = CliRunner()


def _card(tmp_path: Path) -> Path:
    card = tmp_path / "card"
    card.mkdir()
    for n in ("VID_20261012_101500_00_007.insv", "LRV_20261012_101500_01_007.lrv", "LRV_20261012_120000_01_009.lrv"):
        (card / n).write_bytes(b"x")
    return card


def test_new_creates_project_under_repo_projects(tmp_path: Path):
    card = _card(tmp_path)
    result = runner.invoke(app, ["new", "trip", str(card)])
    assert result.exit_code == 0, result.output
    root = config_mod.REPO_ROOT / "projects" / "trip"
    assert (root / "project.json").is_file()
    assert "+ VID_20261012_101500_007 (video: VID_20261012_101500_00_007.insv + LRV_20261012_101500_01_007.lrv)" in result.output
    assert "skipping LRV_20261012_120000_01_009.lrv" in result.output


def test_new_respects_projects_dir_config(tmp_path: Path, monkeypatch):
    card = _card(tmp_path)
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'[paths]\nprojects_dir = "{tmp_path / "pp"}"\n')
    monkeypatch.setenv("EDITZ_CONFIG", str(cfg))
    result = runner.invoke(app, ["new", "trip", str(card)])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "pp" / "trip" / "project.json").is_file()


def test_new_twice_fails_with_hint(tmp_path: Path):
    card = _card(tmp_path)
    runner.invoke(app, ["new", "trip", str(card)])
    result = runner.invoke(app, ["new", "trip", str(card)])
    assert result.exit_code == 1
    assert "editz add trip" in result.output


def test_add_to_missing_project_fails(tmp_path: Path):
    result = runner.invoke(app, ["add", "nope", str(_card(tmp_path))])
    assert result.exit_code == 1
    assert "no project" in result.output


def test_add_reports_unchanged(tmp_path: Path):
    card = _card(tmp_path)
    runner.invoke(app, ["new", "trip", str(card)])
    result = runner.invoke(app, ["add", "trip", str(card)])
    assert result.exit_code == 0, result.output
    assert "= VID_20261012_101500_007 (already in project)" in result.output
```

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest tests/test_cli_project.py -q`
Expected: FAIL with `AssertionError: … Error: No such command 'new'.`

- [ ] **Step 3: Import the project API in `editz/cli.py`**

In `editz/cli.py`, replace:

```python
from editz.config import Config, SdkConfig, find_config_path, load_config
```

with:

```python
from editz.config import Config, SdkConfig, find_config_path, load_config, projects_root
```

Then replace:

```python
from editz.proc import run_passthrough
```

with:

```python
from editz.proc import run_passthrough
from editz.project import AddReport, Project, ProjectError, add_sources, create_project, load_project
```

- [ ] **Step 4: Add shared CLI helpers above `build-image`**

In `editz/cli.py`, replace:

```python
@app.command("build-image")
```

with:

```python
def _fail(msg: str, code: int = 1) -> typer.Exit:
    typer.echo(f"editz: {msg}", err=True)
    return typer.Exit(code)


def _project(name: str) -> tuple[Config, Project]:
    cfg, _ = _load_config()
    try:
        return cfg, load_project(projects_root(cfg), name)
    except ProjectError as e:
        raise _fail(str(e)) from e


def _print_report(project: Project, report: AddReport) -> None:
    for sid in report.added:
        src = project.source(sid)
        extra = f" + {src.lrv}" if src.lrv else ""
        typer.echo(f"  + {sid} ({src.kind}: {', '.join(src.files)}{extra})")
    for sid in report.lrv_attached:
        typer.echo(f"  ~ {sid}: attached {project.source(sid).lrv}")
    for sid in report.unchanged:
        typer.echo(f"  = {sid} (already in project)")
    for w in report.warnings:
        typer.echo(f"  ! {w}", err=True)


@app.command("build-image")
```

- [ ] **Step 5: Add the `new` and `add` commands**

Append to the end of `editz/cli.py`:

```python


@app.command()
def new(
    name: Annotated[str, typer.Argument(help="Project name (folder under [paths] projects_dir).")],
    src: Annotated[list[Path], typer.Argument(help=".insv/.insp/.lrv files or folders of them.")],
) -> None:
    """Create a project and link its source footage."""
    cfg, _ = _load_config()
    try:
        project, report = create_project(projects_root(cfg), name, src)
    except ProjectError as e:
        raise _fail(str(e)) from e
    typer.echo(f"created {project.root} with {len(project.manifest.sources)} source(s)")
    _print_report(project, report)


@app.command()
def add(
    name: Annotated[str, typer.Argument(help="Existing project name or path.")],
    src: Annotated[list[Path], typer.Argument(help=".insv/.insp/.lrv files or folders of them.")],
) -> None:
    """Add more footage to an existing project."""
    _, project = _project(name)
    try:
        report = add_sources(project, src)
    except ProjectError as e:
        raise _fail(str(e)) from e
    typer.echo(f"{project.name}: {len(report.added)} added, {len(report.lrv_attached)} LRV attached")
    _print_report(project, report)
```

- [ ] **Step 6: Run the CLI tests**

Run: `uv run pytest tests/test_cli_project.py tests/test_cli.py -q`
Expected: PASS (`18 passed`)

- [ ] **Step 7: Try it by hand on the sample photo**

Run: `uv run editz new demo ~/Movies/editz/samples/IMG_20250709_164528_00_005.insp && ls -l projects/demo/sources && cat projects/demo/project.json && rm -rf projects/demo`
Expected: `created …/projects/demo with 1 source(s)`, `+ IMG_20250709_164528_005 (photo: IMG_20250709_164528_00_005.insp)`, a symlink in `sources/`, and a manifest with one `photo` source.

- [ ] **Step 8: Commit**

```bash
git add editz/cli.py tests/test_cli_project.py
git commit -m "feat: editz new and editz add"
```

---

### Task 6: `build-image`: size the builder, then clean it up

**Files:**
- Modify: `editz/runtime.py`
- Modify: `editz/cli.py`
- Test: `tests/test_runtime.py`
- Test: `tests/test_cli.py`

- [ ] **Step 1: Why**

The spike's builder VM cache reached ~44 GB and a build died with `No space left on device`. After a successful build we stop and delete the apple/container builder (that drops its cache) and prune dangling images. `--keep-builder` keeps it for fast iterative rebuilds (Tasks 10 and 12 use it). Before building we start the builder with the configured CPUs/memory; if a builder is already running, `builder start` may fail, which is only a warning (the build still runs).
- [ ] **Step 2: Write the failing runtime tests**

Append to the end of `tests/test_runtime.py`:

```python


def test_builder_start_cmd_uses_configured_resources():
    from editz.runtime import build_builder_start_cmd
    assert build_builder_start_cmd(SdkConfig(cpus=6, memory="12g")) == [
        "container", "builder", "start", "--cpus", "6", "--memory", "12g",
    ]
    assert build_builder_start_cmd(SdkConfig(runtime="docker")) is None


def test_cleanup_cmds_per_runtime():
    from editz.runtime import build_cleanup_cmds
    assert build_cleanup_cmds(SdkConfig()) == [
        ["container", "builder", "stop"],
        ["container", "builder", "delete", "--force"],
        ["container", "image", "prune"],
    ]
    assert build_cleanup_cmds(SdkConfig(runtime="docker")) == [["docker", "image", "prune", "--force"]]
```

- [ ] **Step 3: Write the failing CLI tests**

In `tests/test_cli.py`, replace:

```python
def test_build_image_uses_repo_container_dir(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    repo = _fake_repo(monkeypatch, tmp_path, with_file=True)
    calls = _capture_calls(monkeypatch)
    result = runner.invoke(app, ["build-image"])
    assert result.exit_code == 0, result.output
    assert calls[0][:2] == ["container", "build"]
    assert calls[0][-1] == str(repo / "container")
```

with:

```python
def test_build_image_uses_repo_container_dir(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    repo = _fake_repo(monkeypatch, tmp_path, with_file=True)
    calls = _capture_calls(monkeypatch)
    result = runner.invoke(app, ["build-image"])
    assert result.exit_code == 0, result.output
    assert calls[0] == ["container", "builder", "start", "--cpus", "8", "--memory", "16g"]
    assert calls[1][:2] == ["container", "build"]
    assert calls[1][-1] == str(repo / "container")
    assert calls[2:] == [
        ["container", "builder", "stop"],
        ["container", "builder", "delete", "--force"],
        ["container", "image", "prune"],
    ]


def test_build_image_keep_builder_skips_cleanup(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    _fake_repo(monkeypatch, tmp_path, with_file=True)
    calls = _capture_calls(monkeypatch)
    result = runner.invoke(app, ["build-image", "--keep-builder"])
    assert result.exit_code == 0, result.output
    assert [c[:2] for c in calls] == [["container", "builder"], ["container", "build"]]


def test_build_image_failure_keeps_builder_and_propagates(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    _fake_repo(monkeypatch, tmp_path, with_file=True)
    calls: list[list[str]] = []

    def fake_run(cmd):
        calls.append(list(cmd))
        return 1 if cmd[1] == "build" else 0

    monkeypatch.setattr(cli, "run_passthrough", fake_run)
    result = runner.invoke(app, ["build-image"])
    assert result.exit_code == 1
    assert len(calls) == 2  # start + build, no cleanup


def test_build_image_builder_start_failure_is_a_warning(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    _fake_repo(monkeypatch, tmp_path, with_file=True)

    def fake_run(cmd):
        return 1 if cmd[1] == "builder" and cmd[2] == "start" else 0

    monkeypatch.setattr(cli, "run_passthrough", fake_run)
    result = runner.invoke(app, ["build-image", "--keep-builder"])
    assert result.exit_code == 0
    assert "could not start the builder" in result.output
```

- [ ] **Step 4: Run them to verify they fail**

Run: `uv run pytest tests/test_runtime.py tests/test_cli.py -q`
Expected: FAIL with `ImportError: cannot import name 'build_builder_start_cmd' from 'editz.runtime'`

- [ ] **Step 5: Add the builder argv builders to `editz/runtime.py`**

Append to the end of `editz/runtime.py`:

```python


def build_builder_start_cmd(cfg: SdkConfig) -> list[str] | None:
    """apple/container only: give the builder VM the configured CPUs/memory (its defaults are tiny)."""
    if cfg.runtime != "container":
        return None
    return ["container", "builder", "start", "--cpus", str(cfg.cpus), "--memory", cfg.memory]


def build_cleanup_cmds(cfg: SdkConfig) -> list[list[str]]:
    """After a good build: drop the builder (its cache reached ~44 GB in the spike) and dangling images."""
    if cfg.runtime == "container":
        return [
            ["container", "builder", "stop"],
            ["container", "builder", "delete", "--force"],
            ["container", "image", "prune"],
        ]
    return [["docker", "image", "prune", "--force"]]
```

- [ ] **Step 6: Rewrite `build_image` in `editz/cli.py`**

In `editz/cli.py`, replace:

```python
from editz.runtime import build_build_cmd, build_run_cmd, parse_mount
```

with:

```python
from editz.runtime import build_build_cmd, build_builder_start_cmd, build_cleanup_cmds, build_run_cmd, parse_mount
```

Then replace:

```python
@app.command("build-image")
def build_image() -> None:
    """Build the amd64 SDK image from container/Containerfile."""
    cfg, _ = _load_config()
    container_dir = config_mod.REPO_ROOT / "container"
    containerfile = container_dir / "Containerfile"
    if not containerfile.exists():
        typer.echo(f"editz must run from a git checkout: {containerfile} not found", err=True)
        raise typer.Exit(1)
    cmd = build_build_cmd(cfg.sdk, container_dir)
    typer.echo(" ".join(cmd))
    raise typer.Exit(run_passthrough(cmd))
```

with:

```python
@app.command("build-image")
def build_image(
    keep_builder: Annotated[
        bool, typer.Option("--keep-builder", help="Keep the builder and its cache after a successful build.")
    ] = False,
) -> None:
    """Build the amd64 SDK image from container/Containerfile."""
    cfg, _ = _load_config()
    container_dir = config_mod.REPO_ROOT / "container"
    containerfile = container_dir / "Containerfile"
    if not containerfile.exists():
        typer.echo(f"editz must run from a git checkout: {containerfile} not found", err=True)
        raise typer.Exit(1)
    start = build_builder_start_cmd(cfg.sdk)
    if start:
        typer.echo(" ".join(start))
        if run_passthrough(start) != 0:
            typer.echo("warning: could not start the builder with the configured resources; continuing", err=True)
    cmd = build_build_cmd(cfg.sdk, container_dir)
    typer.echo(" ".join(cmd))
    code = run_passthrough(cmd)
    if code != 0 or keep_builder:
        raise typer.Exit(code)
    for cleanup in build_cleanup_cmds(cfg.sdk):
        typer.echo(" ".join(cleanup))
        run_passthrough(cleanup)  # best effort: a failed cleanup must not fail a good build
    raise typer.Exit(0)
```

- [ ] **Step 7: Run the suite**

Run: `uv run pytest -q`
Expected: PASS (`108 passed`)

- [ ] **Step 8: Commit**

```bash
git add editz/runtime.py editz/cli.py tests/test_runtime.py tests/test_cli.py
git commit -m "feat: build-image sizes the builder and cleans it up"
```

---

### Task 7: Streaming and capturing subprocess runners

**Files:**
- Modify: `editz/proc.py`
- Test: `tests/test_proc.py`

- [ ] **Step 1: Write the failing tests**

Append to the end of `tests/test_proc.py`:

```python


def test_run_streaming_hands_over_lines_in_order():
    lines: list[str] = []
    code = proc.run_streaming(
        [sys.executable, "-c", "import sys; print('a'); print('{\"progress\": 5}'); sys.exit(3)"], lines.append
    )
    assert code == 3
    assert lines == ["a", '{"progress": 5}']


def test_run_streaming_ctrl_c_forwards_sigint(monkeypatch):
    import io

    fake = FakeProc([KeyboardInterrupt, 0])
    fake.stdout = io.StringIO("x\n")
    seen = _patch(monkeypatch, fake)
    got: list[str] = []
    assert proc.run_streaming(["x"], got.append) == 130
    assert seen["kwargs"]["start_new_session"] is True
    assert _names(fake) == [signal.SIGINT]
    assert got == ["x"]


def test_run_streaming_missing_binary(monkeypatch):
    def popen(cmd, **kwargs):
        raise FileNotFoundError(cmd[0])

    monkeypatch.setattr(proc.subprocess, "Popen", popen)
    assert proc.run_streaming(["nope"], print) == 127


def test_run_capture_separates_streams():
    code, out, err = proc.run_capture(
        [sys.executable, "-c", "import sys; print('out'); print('err', file=sys.stderr)"], 30
    )
    assert (code, out, err) == (0, "out\n", "err\n")


def test_run_capture_missing_binary_and_timeout():
    assert proc.run_capture(["/nonexistent/bin"], 5)[0] == 127
    code, _, err = proc.run_capture([sys.executable, "-c", "import time; time.sleep(5)"], 1)
    assert code == 124 and "timed out" in err
```

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest tests/test_proc.py -q`
Expected: FAIL with `AttributeError: module 'editz.proc' has no attribute 'run_streaming'`

- [ ] **Step 3: Rewrite `editz/proc.py` (same `run_passthrough` behaviour, shared Ctrl-C escalation)**

Replace the entire contents of `editz/proc.py`:

```python
import signal
import subprocess
import sys
import threading
from collections.abc import Callable
from typing import IO


def _wait(proc: subprocess.Popen, timeout: float) -> bool:
    """True if the child exited within timeout. A Ctrl-C counts as 'stop waiting'."""
    try:
        proc.wait(timeout=timeout)
        return True
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        return False


def _stop(proc: subprocess.Popen) -> int:
    """After a Ctrl-C: forward SIGINT, then escalate SIGTERM, then SIGKILL. Returns 130."""
    proc.send_signal(signal.SIGINT)
    if not _wait(proc, 10):
        proc.terminate()
        if not _wait(proc, 5):
            proc.kill()
            while True:  # reap, even through further Ctrl-Cs
                try:
                    proc.wait()
                    break
                except KeyboardInterrupt:
                    continue
    return 130


def _spawn(cmd: list[str], **kwargs) -> subprocess.Popen | None:
    try:
        return subprocess.Popen(cmd, start_new_session=True, **kwargs)
    except FileNotFoundError:
        print(f"`{cmd[0]}` not found on PATH — run `editz doctor`", file=sys.stderr)
        return None


def run_passthrough(cmd: list[str]) -> int:
    """Run cmd with inherited stdio.

    The child runs in its own session so the tty's SIGINT reaches only us; on Ctrl-C we
    forward SIGINT, then escalate SIGTERM, then SIGKILL (a further Ctrl-C skips to the next
    step). Returns 130 after an interrupt, 127 if the binary is missing.
    """
    # Own session: only our forwarded SIGINT reaches the child. Consequence: terminal
    # SIGHUP / Ctrl-Z don't reach it, and interactive `-it` use would need a non-session mode.
    proc = _spawn(cmd)
    if proc is None:
        return 127
    try:
        return proc.wait()
    except KeyboardInterrupt:
        return _stop(proc)


def _pump(stream: IO[str], on_line: Callable[[str], None]) -> None:
    for line in stream:
        on_line(line.rstrip("\n"))


def run_streaming(cmd: list[str], on_line: Callable[[str], None]) -> int:
    """Like run_passthrough, but stdout is read line by line and handed to on_line (stderr is inherited)."""
    proc = _spawn(cmd, stdout=subprocess.PIPE, text=True, bufsize=1)
    if proc is None:
        return 127
    reader = threading.Thread(target=_pump, args=(proc.stdout, on_line), daemon=True)
    reader.start()
    try:
        code = proc.wait()
    except KeyboardInterrupt:
        code = _stop(proc)
    reader.join(timeout=5)
    return code


def run_capture(cmd: list[str], timeout: int) -> tuple[int, str, str]:
    """Run to completion, capturing stdout and stderr separately. Never raises for a missing binary or timeout."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return 127, "", f"`{cmd[0]}` not found on PATH — run `editz doctor`"
    except subprocess.TimeoutExpired:
        return 124, "", f"timed out after {timeout}s: {' '.join(cmd)}"
    return p.returncode, p.stdout, p.stderr
```

- [ ] **Step 4: Run the proc tests**

Run: `uv run pytest tests/test_proc.py -q`
Expected: PASS (`10 passed`)

- [ ] **Step 5: Commit**

```bash
git add editz/proc.py tests/test_proc.py
git commit -m "feat: streaming and capturing subprocess runners"
```

---

### Task 8: Container glue: guest paths, mounts, shim JSON

**Files:**
- Create: `editz/sdkrun.py`
- Test: `tests/test_sdkrun.py`

- [ ] **Step 1: Write the failing tests**

Create `tests/test_sdkrun.py`:

```python
from pathlib import Path

from editz.project import create_project
from editz.runtime import Mount
from editz.sdkrun import explain_exit, json_lines, last_result, layout_for


def _project(tmp_path: Path):
    for d, names in {
        "a": ["VID_20261012_101500_00_007.insv", "VID_20261012_101500_10_007.insv", "LRV_20261012_101500_01_007.lrv"],
        "b": ["VID_20261013_080000_00_001.insv"],
    }.items():
        (tmp_path / d).mkdir()
        for n in names:
            (tmp_path / d / n).write_bytes(b"x")
    project, _ = create_project(tmp_path / "projects", "trip", [tmp_path / "a", tmp_path / "b"])
    return project


def test_layout_mounts_source_dirs_readonly_and_project_rw(tmp_path: Path):
    project = _project(tmp_path)
    layout = layout_for(project, project.manifest.sources)
    a, b = (tmp_path / "a").resolve(), (tmp_path / "b").resolve()
    assert layout.mounts == (
        Mount(a, "/src/0", readonly=True),
        Mount(b, "/src/1", readonly=True),
        Mount(project.root, "/project"),
    )
    assert layout.guest(a / "VID_20261012_101500_10_007.insv") == "/src/0/VID_20261012_101500_10_007.insv"
    assert layout.guest(b / "VID_20261013_080000_00_001.insv") == "/src/1/VID_20261013_080000_00_001.insv"
    assert a / "LRV_20261012_101500_01_007.lrv" not in layout.host_to_guest


def test_layout_include_lrv(tmp_path: Path):
    project = _project(tmp_path)
    layout = layout_for(project, project.manifest.sources[:1], include_lrv=True)
    assert (tmp_path / "a").resolve() / "LRV_20261012_101500_01_007.lrv" in layout.host_to_guest


def test_project_guest_path(tmp_path: Path):
    project = _project(tmp_path)
    layout = layout_for(project, [])
    assert layout.project_guest(project, project.root / "telemetry" / "x" / "raw") == "/project/telemetry/x/raw"


def test_json_lines_skips_noise():
    text = '[1/6] Fetching image\n{"progress": 10}\nnot json {\n{"ok": true, "frames": 3}\n{broken\n'
    assert json_lines(text) == [{"progress": 10}, {"ok": True, "frames": 3}]
    assert last_result(text) == {"ok": True, "frames": 3}
    assert last_result('{"progress": 1}\n') is None


def test_explain_exit():
    assert "memory" in explain_exit(137)
    assert explain_exit(2) == "exit 2"
```

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest tests/test_sdkrun.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.sdkrun'`

- [ ] **Step 3: Implement `editz/sdkrun.py`**

Create `editz/sdkrun.py`:

```python
"""Glue for running the in-image shims against a project: mounts, guest paths, JSON output."""
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from editz.project import Project, Source
from editz.runtime import Mount

PROJECT_GUEST = "/project"
SOURCES_GUEST = "/src"
MODELS_DIR = "/opt/MediaSDK-3.1.5-linux/bin/models/"
SHIM_TIMEOUT = 1800  # seconds; probe/telemetry runs (stitching streams without a timeout)

CaptureRunner = Callable[[list[str], int], tuple[int, str, str]]


@dataclass(frozen=True)
class GuestLayout:
    mounts: tuple[Mount, ...]
    host_to_guest: dict[Path, str]

    def guest(self, host: Path) -> str:
        return self.host_to_guest[host]

    def project_guest(self, project: Project, host: Path) -> str:
        """Guest path of a file inside the project folder."""
        return str(PurePosixPath(PROJECT_GUEST) / host.relative_to(project.root))


def layout_for(project: Project, sources: Sequence[Source], include_lrv: bool = False) -> GuestLayout:
    """Mount each distinct source folder read-only at /src/<n> and the project read-write at /project.

    sources/ holds symlinks to host paths that don't exist in the guest, so shims get the real files.
    """
    host_files: list[Path] = []
    for s in sources:
        names = list(s.files) + ([s.lrv] if include_lrv and s.lrv else [])
        host_files += [project.host_path(n) for n in names]
    dirs = sorted({f.parent for f in host_files})
    guest_dir = {d: f"{SOURCES_GUEST}/{i}" for i, d in enumerate(dirs)}
    mounts = [Mount(d, guest_dir[d], readonly=True) for d in dirs] + [Mount(project.root, PROJECT_GUEST)]
    mapping = {f: f"{guest_dir[f.parent]}/{f.name}" for f in host_files}
    return GuestLayout(tuple(mounts), mapping)


def json_lines(text: str) -> list[dict]:
    """Parse every stdout line that is a JSON object; skip anything else (runtime chatter)."""
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def last_result(text: str) -> dict | None:
    """The last JSON object carrying an `ok` key: a shim's final result line."""
    results = [o for o in json_lines(text) if "ok" in o]
    return results[-1] if results else None


def explain_exit(code: int) -> str:
    if code == 137:
        return "exit 137: the container was killed, most likely out of memory; raise [sdk] memory in config.toml"
    if code == 127:
        return "exit 127: command not found; rebuild the image with `editz build-image`"
    if code == 130:
        return "interrupted"
    return f"exit {code}"
```

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_sdkrun.py -q`
Expected: PASS (`5 passed`)

- [ ] **Step 5: Commit**

```bash
git add editz/sdkrun.py tests/test_sdkrun.py
git commit -m "feat: guest path layout and shim json parsing"
```

---

### Task 9: Host-side ffprobe

**Files:**
- Create: `editz/ffprobe.py`
- Test: `tests/test_ffprobe.py`

- [ ] **Step 1: Write the failing tests**

Create `tests/test_ffprobe.py`:

```python
import json
from pathlib import Path

import pytest

from editz.ffprobe import ffprobe_cmd, parse_ffprobe, probe_file

MP4 = {
    "streams": [
        {"codec_type": "audio", "codec_name": "aac"},
        {"codec_type": "video", "codec_name": "h264", "width": 3840, "height": 1920,
         "avg_frame_rate": "30000/1001", "r_frame_rate": "30000/1001", "duration": "4.004", "nb_frames": "120"},
    ],
    "format": {"duration": "4.010"},
}
INSP = {"streams": [{"codec_type": "video", "codec_name": "mjpeg", "width": 11904, "height": 5952,
                     "r_frame_rate": "25/1"}], "format": {"format_name": "jpeg_pipe"}}


def test_parse_mp4():
    info = parse_ffprobe(json.dumps(MP4))
    assert (info.codec, info.width, info.height, info.nb_frames) == ("h264", 3840, 1920, 120)
    assert info.fps == pytest.approx(29.97003)
    assert info.duration_s == pytest.approx(4.004)


def test_parse_photo_has_no_duration():
    info = parse_ffprobe(json.dumps(INSP))
    assert (info.width, info.height, info.duration_s, info.nb_frames) == (11904, 5952, None, None)


def test_parse_rejects_audio_only():
    with pytest.raises(ValueError, match="no video stream"):
        parse_ffprobe(json.dumps({"streams": [{"codec_type": "audio"}]}))


def test_probe_file_uses_runner(tmp_path: Path):
    seen = []

    def run(cmd, timeout):
        seen.append(cmd)
        return 0, json.dumps(MP4), ""

    assert probe_file(tmp_path / "a.mp4", run=run).width == 3840
    assert seen == [ffprobe_cmd(tmp_path / "a.mp4")]


def test_probe_file_error(tmp_path: Path):
    with pytest.raises(ValueError, match="Invalid data"):
        probe_file(tmp_path / "a.mp4", run=lambda c, t: (1, "", "Invalid data found"))
```

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest tests/test_ffprobe.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.ffprobe'`

- [ ] **Step 3: Implement `editz/ffprobe.py`**

Create `editz/ffprobe.py`:

```python
"""Host-side ffprobe: fills photo dimensions the SDK doesn't report, and checks imported MP4s."""
import json
from fractions import Fraction
from pathlib import Path

from pydantic import BaseModel

from editz.proc import run_capture
from editz.sdkrun import CaptureRunner

FFPROBE_TIMEOUT = 60


class VideoInfo(BaseModel):
    codec: str
    width: int
    height: int
    fps: float | None = None
    duration_s: float | None = None
    nb_frames: int | None = None


def ffprobe_cmd(path: Path) -> list[str]:
    return ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)]


def _rate(value: str | None) -> float | None:
    if not value or value in ("0/0", "0"):
        return None
    return round(float(Fraction(value)), 6)


def _float(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_ffprobe(text: str) -> VideoInfo:
    data = json.loads(text)
    stream = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    if stream is None:
        raise ValueError("no video stream")
    fmt = data.get("format", {})
    nb = stream.get("nb_frames")
    return VideoInfo(
        codec=stream.get("codec_name", "unknown"),
        width=int(stream["width"]),
        height=int(stream["height"]),
        fps=_rate(stream.get("avg_frame_rate")) or _rate(stream.get("r_frame_rate")),
        duration_s=_float(stream.get("duration")) or _float(fmt.get("duration")),
        nb_frames=int(nb) if nb not in (None, "N/A") else None,
    )


def probe_file(path: Path, run: CaptureRunner = run_capture) -> VideoInfo:
    code, out, err = run(ffprobe_cmd(path), FFPROBE_TIMEOUT)
    if code != 0:
        raise ValueError(f"ffprobe failed on {path}: {err.strip() or f'exit {code}'}")
    try:
        return parse_ffprobe(out)
    except (ValueError, KeyError) as e:
        raise ValueError(f"ffprobe: {path}: {e}") from e
```

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_ffprobe.py -q`
Expected: PASS (`5 passed`)

- [ ] **Step 5: Check it against the real photo**

Run: `uv run python -c "from pathlib import Path; from editz.ffprobe import probe_file; print(probe_file(Path('~/Movies/editz/samples/IMG_20250709_164528_00_005.insp').expanduser()))"`
Expected: `codec='mjpeg' width=11904 height=5952 fps=25.0 duration_s=None nb_frames=None`

- [ ] **Step 6: Commit**

```bash
git add editz/ffprobe.py tests/test_ffprobe.py
git commit -m "feat: host-side ffprobe wrapper"
```

---

### Task 10: Shim build stage, shared helpers and `ins-probe`

**Files:**
- Modify: `container/.dockerignore`
- Modify: `container/Containerfile`
- Modify: `.gitignore`
- Create: `container/shims/shim_common.h`
- Create: `container/shims/mediasdk_names.h`
- Create: `container/shims/ins_probe.cc`
- Create: `container/shims/Makefile`
- Create: `scripts/shim-dev.sh`

- [ ] **Step 1: Know what you are compiling against**

The MediaSDK headers are **not** in the `.deb` or the image; they are only in
`container/vendor/mediasdk-dev/include/` (from `scripts/vendor-sdks.sh`), which `container/.dockerignore` currently
excludes. InsMetaDataSDK ships its headers in the image at `/opt/InsMetaDataSDK/include`. `libMediaSDK.so` uses the
C++11 string ABI (`std::__cxx11::basic_string` in its exports), which matches Ubuntu 22.04's g++ 11.4 default. JSON
comes from Ubuntu's `nlohmann-json3-dev` package (3.10.5, pinned by the jammy archive), so nothing is vendored.

Every shim follows the same contract: one JSON object per stdout line, logs on stderr, non-zero exit on failure,
`--version` prints `{"name","version"[,"sdk"]}`. The SDKs print their own chatter to stdout (e.g.
`V3Reader::ReadHeader: …`), so `shim::init_stdout()` keeps a private copy of fd 1 for JSON and points fd 1 at
stderr. The SDK's `SDK_LOG` macro is never used (it needs llog).

- [ ] **Step 2: Let the headers into the build context**

Replace the entire contents of `container/.dockerignore`:

```
vendor/.tmp.*
vendor/mediasdk-dev/example
shims/out
```

- [ ] **Step 3: Ignore the dev build output**

Append to the end of `.gitignore`:

```
.shimbin/
```

- [ ] **Step 4: Write `container/shims/shim_common.h`**

Create `container/shims/shim_common.h`:

```cpp
// Shared helpers for the editz shims: clean JSON on stdout, logs on stderr.
#pragma once

#include <unistd.h>

#include <cstdio>
#include <iostream>
#include <mutex>
#include <sstream>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#ifndef EDITZ_SHIM_VERSION
#define EDITZ_SHIM_VERSION "0.0.0"
#endif

namespace shim {

using json = nlohmann::json;

inline FILE*& json_stream() {
    static FILE* f = stdout;
    return f;
}

inline std::mutex& emit_mutex() {
    static std::mutex m;
    return m;
}

// The SDKs print their own chatter to stdout. Keep a private handle to the real stdout for
// our JSON, and point fd 1 at stderr so everything else lands in the log stream.
inline void init_stdout() {
    int fd = dup(STDOUT_FILENO);
    if (fd < 0) return;
    dup2(STDERR_FILENO, STDOUT_FILENO);
    FILE* f = fdopen(fd, "w");
    if (f) json_stream() = f;
}

// One JSON object per line. Invalid UTF-8 from the SDK (camera strings) is replaced, not fatal.
inline void emit(const json& j) {
    std::lock_guard<std::mutex> lock(emit_mutex());
    std::string s = j.dump(-1, ' ', false, json::error_handler_t::replace);
    std::fputs(s.c_str(), json_stream());
    std::fputc('\n', json_stream());
    std::fflush(json_stream());
}

inline void log(const char* tool, const std::string& msg) {
    std::cerr << "[" << tool << "] " << msg << std::endl;
}

inline std::vector<std::string> split(const std::string& s, char sep) {
    std::vector<std::string> out;
    std::stringstream ss(s);
    std::string item;
    while (std::getline(ss, item, sep)) {
        if (!item.empty()) out.push_back(item);
    }
    return out;
}

inline json error_result(const std::string& error, const std::string& message) {
    return json{{"ok", false}, {"error", error}, {"message", message}};
}

}  // namespace shim
```

- [ ] **Step 5: Write `container/shims/mediasdk_names.h`**

Create `container/shims/mediasdk_names.h`:

```cpp
// Name tables for MediaSDK enums (ins_common.h), so JSON carries names, not bare ints.
#pragma once

#include <map>
#include <optional>
#include <string>

#include <ins_common.h>

namespace shim {

inline std::string sdk_error_name(int code) {
    switch (static_cast<ins::SDKErrorCode>(code)) {
        case ins::SDKErrorCode::E_SUCCESS: return "E_SUCCESS";
        case ins::SDKErrorCode::E_OPEN_FILE: return "E_OPEN_FILE";
        case ins::SDKErrorCode::E_PARSE_METADATA: return "E_PARSE_METADATA";
        case ins::SDKErrorCode::E_CREATE_OFFSCREEN: return "E_CREATE_OFFSCREEN";
        case ins::SDKErrorCode::E_CREATE_RENDER_MODEL: return "E_CREATE_RENDER_MODEL";
        case ins::SDKErrorCode::E_FRAME_PARSE: return "E_FRAME_PARSE";
        case ins::SDKErrorCode::E_CREATE_RENDER_SOURCE: return "E_CREATE_RENDER_SOURCE";
        case ins::SDKErrorCode::E_UPDATE_RENDER_SOURCE: return "E_UPDATE_RENDER_SOURCE";
        case ins::SDKErrorCode::E_RENDER_FRAME: return "E_RENDER_FRAME";
        case ins::SDKErrorCode::E_SAVE_FRAME: return "E_SAVE_FRAME";
        case ins::SDKErrorCode::E_VIDEO_FRAME_EXPORTOR: return "E_VIDEO_FRAME_EXPORTOR";
        case ins::SDKErrorCode::E_FILE_TYPE_UNSUPPORT: return "E_FILE_TYPE_UNSUPPORT";
        case ins::SDKErrorCode::E_INTERNAL_ERROR: return "E_INTERNAL_ERROR";
        case ins::SDKErrorCode::E_UNKNOWN: return "E_UNKNOWN";
    }
    return "E_CODE_" + std::to_string(code);
}

inline std::string media_type_name(ins::MediaFileType t) {
    using M = ins::MediaFileType;
    switch (t) {
        case M::UNDEFINED: return "UNDEFINED";
        case M::VIDEO_NORMAL: return "VIDEO_NORMAL";
        case M::VIDEO_BULLETTIME: return "VIDEO_BULLETTIME";
        case M::VIDEO_TIMELAPSE: return "VIDEO_TIMELAPSE";
        case M::VIDEO_HDR: return "VIDEO_HDR";
        case M::VIDEO_STATIC_TIMELAPSE: return "VIDEO_STATIC_TIMELAPSE";
        case M::VIDEO_TIMESHIFT: return "VIDEO_TIMESHIFT";
        case M::VIDEO_SUPER_NORMAL: return "VIDEO_SUPER_NORMAL";
        case M::VIDEO_LOOPRECORDING: return "VIDEO_LOOPRECORDING";
        case M::VIDEO_FPV: return "VIDEO_FPV";
        case M::VIDEO_MOVIE: return "VIDEO_MOVIE";
        case M::VIDEO_SLOWMOTION: return "VIDEO_SLOWMOTION";
        case M::VIDEO_SELFIE: return "VIDEO_SELFIE";
        case M::VIDEO_PURE: return "VIDEO_PURE";
        case M::VIDEO_STARLAPSE: return "VIDEO_STARLAPSE";
        case M::VIDEO_DASH_CAM: return "VIDEO_DASH_CAM";
        case M::VIDEO_VIR_PTZ: return "VIDEO_VIR_PTZ";
        case M::PHOTO_NORMAL: return "PHOTO_NORMAL";
        case M::PHOTO_HDR: return "PHOTO_HDR";
        case M::PHOTO_INTERVALSHOOTING: return "PHOTO_INTERVALSHOOTING";
        case M::PHOTO_BURST: return "PHOTO_BURST";
        case M::PHOTO_AEB_NIGHT_MODE: return "PHOTO_AEB_NIGHT_MODE";
        case M::PHOTO_STARLAPSE: return "PHOTO_STARLAPSE";
        case M::PHOTO_PANO_MODE: return "PHOTO_PANO_MODE";
        case M::PHOTO_PURESHOTPLUS: return "PHOTO_PURESHOTPLUS";
        case M::PHOTO_STARTRAIL: return "PHOTO_STARTRAIL";
    }
    return "TYPE_" + std::to_string(static_cast<int>(t));
}

inline std::string feature_status_name(int v) {
    switch (v) {
        case -1: return "unknown";
        case 0: return "off";
        case 1: return "on";
        case 2: return "skipped";
        case 3: return "failed";
    }
    return std::to_string(v);
}

inline std::optional<ins::STITCH_TYPE> stitch_type_from_name(const std::string& s) {
    static const std::map<std::string, ins::STITCH_TYPE> m = {
        {"template", ins::STITCH_TYPE::TEMPLATE},
        {"optflow", ins::STITCH_TYPE::OPTFLOW},
        {"dynamicstitch", ins::STITCH_TYPE::DYNAMICSTITCH},
        {"aistitch", ins::STITCH_TYPE::AIFLOW},
    };
    auto it = m.find(s);
    if (it == m.end()) return std::nullopt;
    return it->second;
}

// Accessories relevant to the X5 (editz targets X5 only); names match editz/stitch.py.
inline std::optional<ins::CameraAccessoryType> accessory_from_name(const std::string& s) {
    using A = ins::CameraAccessoryType;
    static const std::map<std::string, A> m = {
        {"auto", A::kAutoDetect},
        {"normal", A::kNormal},
        {"invisible_dive_case_air", A::kInvisibleDiveCaseAir},
        {"invisible_dive_case_water", A::kInvisibleDiveCaseWater},
        {"lens_guard_a", A::kLensGuardA},
        {"lens_guard_s", A::kLensGuardS},
        {"nd16", A::kOnex5ND16},
        {"nd32", A::kOnex5ND32},
        {"nd64", A::kOnex5ND64},
    };
    auto it = m.find(s);
    if (it == m.end()) return std::nullopt;
    return it->second;
}

}  // namespace shim
```

- [ ] **Step 6: Write `container/shims/ins_probe.cc`**

Create `container/shims/ins_probe.cc`:

```cpp
// ins-probe <file>[,<file2>] ... : GetMediaFileInfo per source, one JSON result on stdout.
// A comma joins the streams of one recording (e.g. _00_ and _10_ files); editz never
// passes paths containing ',' (runtime.Mount rejects them).
#include <filesystem>

#include <ins_stitcher.h>

#include "mediasdk_names.h"
#include "shim_common.h"

static const char* TOOL = "ins-probe";

int main(int argc, char** argv) {
    shim::init_stdout();
    ins::SetLogLevel(ins::InsLogLevel::ERR);
    if (argc == 2 && std::string(argv[1]) == "--version") {
        ins::InitEnv();
        shim::emit({{"name", TOOL}, {"version", EDITZ_SHIM_VERSION}, {"sdk", ins::GetVersion()}});
        return 0;
    }
    if (argc < 2) {
        shim::log(TOOL, "usage: ins-probe <file>[,<file2>] ...");
        shim::emit(shim::error_result("E_USAGE", "no input files"));
        return 2;
    }
    ins::InitEnv();

    shim::json results = shim::json::array();
    bool all_ok = true;
    for (int i = 1; i < argc; ++i) {
        std::vector<std::string> inputs = shim::split(argv[i], ',');
        shim::json r = {{"inputs", inputs}};
        std::string missing;
        for (const auto& p : inputs) {
            if (!std::filesystem::exists(p)) missing = p;
        }
        if (inputs.empty() || !missing.empty()) {
            r.update(shim::error_result(shim::sdk_error_name(1), "file not found: " + missing));
            all_ok = false;
            results.push_back(r);
            continue;
        }
        ins::MediaFileInfo info{};
        if (!ins::GetMediaFileInfo(inputs, info)) {
            r.update(shim::error_result(shim::sdk_error_name(2), "GetMediaFileInfo returned false"));
            all_ok = false;
        } else {
            r["ok"] = true;
            r["media_type"] = {{"name", shim::media_type_name(info.media_type)},
                               {"value", static_cast<int>(info.media_type)}};
            r["width"] = info.width;
            r["height"] = info.height;
            r["fps"] = info.fps;
            r["bitrate"] = info.bitrate;
            r["duration_ms"] = info.duration_ms;
            // Photos come back all-zero (seen on an X5 .insp); flag it so editz can fall back to ffprobe.
            r["empty"] = info.width == 0 && info.height == 0 && info.duration_ms == 0;
        }
        shim::log(TOOL, std::string(argv[i]) + (r["ok"].get<bool>() ? ": ok" : ": failed"));
        results.push_back(r);
    }
    shim::emit({{"ok", all_ok}, {"results", results}});
    return all_ok ? 0 : 1;
}
```

- [ ] **Step 7: Write `container/shims/Makefile` (probe only for now; recipe lines start with a TAB)**

Create `container/shims/Makefile`:

```make
# Builds the editz shims inside the image's `shims` build stage (see ../Containerfile).
# MEDIASDK_INC holds ins_stitcher.h / ins_common.h (container/vendor/mediasdk-dev/include).
CXX ?= g++
MEDIASDK ?= /opt/MediaSDK-3.1.5-linux
METASDK ?= /opt/InsMetaDataSDK
MEDIASDK_INC ?= /usr/local/include/mediasdk
OUT ?= out
VERSION ?= 0.1.0

CXXFLAGS += -std=c++17 -O2 -Wall -Wextra -DEDITZ_SHIM_VERSION=\"$(VERSION)\" -I$(MEDIASDK_INC) -I$(METASDK)/include
MEDIA_LIBS = -L$(MEDIASDK)/lib -lMediaSDK -Wl,-rpath,$(MEDIASDK)/lib -Wl,-rpath-link,$(MEDIASDK)/lib -pthread
META_LIBS = -L$(METASDK)/lib -lInsMetaDataSDK -Wl,-rpath,$(METASDK)/lib

HEADERS = shim_common.h mediasdk_names.h
BINS = $(OUT)/ins-probe

all: $(BINS)

$(OUT):
	mkdir -p $(OUT)

$(OUT)/ins-probe: ins_probe.cc $(HEADERS) | $(OUT)
	$(CXX) $(CXXFLAGS) $< -o $@ $(MEDIA_LIBS)

clean:
	rm -rf $(OUT)

.PHONY: all clean
```

- [ ] **Step 8: Write `scripts/shim-dev.sh` (compile + run shims against the current image, no rebuild)**

Create `scripts/shim-dev.sh`:

```bash
#!/usr/bin/env bash
# Fast shim iteration without rebuilding the image: compile container/shims against the
# current SDK image into .shimbin/, then run a command with them first on PATH.
# Usage: scripts/shim-dev.sh [-m HOST:GUEST[:ro]]... -- <command...>
#   scripts/shim-dev.sh -- ins-probe --version
#   scripts/shim-dev.sh -m ~/Movies/editz/samples:/in:ro -- ins-probe /in/IMG_20250709_164528_00_005.insp
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
mkdir -p "$ROOT/.shimbin"
opts=()
while [ $# -gt 0 ] && [ "$1" != "--" ]; do opts+=("$1"); shift; done
[ "${1:-}" = "--" ] && shift
[ $# -gt 0 ] || { echo "usage: $0 [-m HOST:GUEST[:ro]]... -- <command...>" >&2; exit 2; }
BUILD='apt-get update -qq >/dev/null && apt-get install -y -qq --no-install-recommends g++ make nlohmann-json3-dev >/dev/null 2>&1 && cp -r /shims /tmp/shims && make -s -C /tmp/shims OUT=/shimbin MEDIASDK_INC=/inc >&2'
cd "$ROOT"
exec uv run editz sdk \
  -m "$ROOT/container/shims:/shims:ro" \
  -m "$ROOT/container/vendor/mediasdk-dev/include:/inc:ro" \
  -m "$ROOT/.shimbin:/shimbin" \
  ${opts[@]+"${opts[@]}"} -- sh -c "$BUILD && PATH=/shimbin:\$PATH exec \"\$@\"" shim-dev "$@"
```

- [ ] **Step 9: Make it executable and compile + run `ins-probe --version`**

Run: `chmod +x scripts/shim-dev.sh && scripts/shim-dev.sh -- ins-probe --version`
Expected: after ~1–2 min of apt/compile, the last line is `{"name":"ins-probe","sdk":"3.1.5","version":"0.1.0"}`. Compiler errors print above it.

- [ ] **Step 10: Probe the sample photo and a missing file**

Run: `scripts/shim-dev.sh -m ~/Movies/editz/samples:/in:ro -- ins-probe /in/IMG_20250709_164528_00_005.insp /in/nope.insv; echo exit=$?`
Expected: stderr shows `[ins-probe] /in/IMG_20250709_164528_00_005.insp: ok`; stdout is one line `{"ok":false,"results":[{"bitrate":0,"duration_ms":0,"empty":true,"fps":0.0,"height":0,"inputs":["/in/IMG_20250709_164528_00_005.insp"],"media_type":{"name":"VIDEO_NORMAL","value":0},"ok":true,"width":0},{"error":"E_OPEN_FILE","inputs":["/in/nope.insv"],"message":"file not found: /in/nope.insv","ok":false}]}` and `exit=1`. (All-zero info for photos is the SDK's real behaviour; `editz probe` fills it from ffprobe in Task 13.)

- [ ] **Step 11: Add the shim build stage to `container/Containerfile`**

The old final stage becomes the named `runtime` stage; its content is unchanged. The `unpack` stage is reused as is (no second copy of the 1.9 GB `.deb`). The `shims` stage only adds g++ (~250 MB of builder cache); the final image gains three small binaries.

In `container/Containerfile`, replace:

```dockerfile
# editz SDK image: Insta360 MediaSDK 3.1.5 + InsMetaDataSDK 2.0.2 on Ubuntu 22.04 amd64,
# with Mesa software GL. Build context = container/ (needs vendor/ from scripts/vendor-sdks.sh).
```

with:

```dockerfile
# editz SDK image: Insta360 MediaSDK 3.1.5 + InsMetaDataSDK 2.0.2 on Ubuntu 22.04 amd64,
# with Mesa software GL and the editz shims. Build context = container/ (needs vendor/ from
# scripts/vendor-sdks.sh).
```

Then replace:

```dockerfile
FROM --platform=linux/amd64 ubuntu:22.04
ENV DEBIAN_FRONTEND=noninteractive
```

with:

```dockerfile
FROM --platform=linux/amd64 ubuntu:22.04 AS runtime
ENV DEBIAN_FRONTEND=noninteractive
```

Then replace:

```dockerfile
CMD ["MediaSDKTest", "-help"]
```

with:

```dockerfile
CMD ["MediaSDKTest", "-help"]

# Shims are compiled on top of the runtime stage (every SDK dependency present, so linking is
# checked for real) but only the binaries reach the final image: no g++, no second SDK copy.
FROM runtime AS shims
RUN apt-get update && apt-get install -y --no-install-recommends g++ make nlohmann-json3-dev \
 && rm -rf /var/lib/apt/lists/*
COPY vendor/mediasdk-dev/include/ /usr/local/include/mediasdk/
COPY shims/ /src/shims/
RUN make -C /src/shims OUT=/out MEDIASDK_INC=/usr/local/include/mediasdk \
 && ! ldd /out/* | grep "not found"

FROM runtime
COPY --from=shims /out/ /usr/local/bin/
```

- [ ] **Step 12: Check disk, then rebuild the image keeping the builder**

Run: `df -h / | tail -1 && uv run editz build-image --keep-builder`
Expected: at least ~50 GB free before you start (the builder cache can reach ~44 GB; if the builder was deleted, this is a full rebuild of 20–40 min). The build ends with the `shims` stage running `make` and `ldd` without `not found`, then exits 0.

- [ ] **Step 13: Confirm the shim is in the image**

Run: `uv run editz sdk -- ins-probe --version`
Expected: `{"name":"ins-probe","sdk":"3.1.5","version":"0.1.0"}`

- [ ] **Step 14: Commit**

```bash
git add container/.dockerignore container/Containerfile .gitignore container/shims/shim_common.h container/shims/mediasdk_names.h container/shims/ins_probe.cc container/shims/Makefile scripts/shim-dev.sh
git commit -m "build: shim build stage and ins-probe"
```

---

### Task 11: `ins-telemetry` shim

**Files:**
- Create: `container/shims/ins_telemetry.cc`
- Modify: `container/shims/Makefile`

- [ ] **Step 1: Write `container/shims/ins_telemetry.cc`**

Create `container/shims/ins_telemetry.cc`:

```cpp
// ins-telemetry <file> <out_dir> : InsMetaDataSDK -> gyro.csv, gps.csv, exposure.csv,
// timelapse.csv in out_dir, plus one summary JSON object on stdout.
// Timestamps are written exactly as the SDK reports them (units differ per stream; see metaData.h).
#include <cstdio>
#include <filesystem>

#include <metaData.h>

#include "shim_common.h"

static const char* TOOL = "ins-telemetry";
namespace fs = std::filesystem;

static FILE* open_csv(const fs::path& p, const char* header) {
    FILE* f = std::fopen(p.c_str(), "w");
    if (f) std::fprintf(f, "%s\n", header);
    return f;
}

static const char* hemisphere(char c) {
    switch (c) {
        case 'N': return "N";
        case 'S': return "S";
        case 'E': return "E";
        case 'W': return "W";
    }
    return "";
}

int main(int argc, char** argv) {
    shim::init_stdout();
    if (argc == 2 && std::string(argv[1]) == "--version") {
        shim::emit({{"name", TOOL}, {"version", EDITZ_SHIM_VERSION}});
        return 0;
    }
    if (argc != 3) {
        shim::log(TOOL, "usage: ins-telemetry <file> <out_dir>");
        shim::emit(shim::error_result("E_USAGE", "expected <file> <out_dir>"));
        return 2;
    }
    const std::string file = argv[1];
    const fs::path out = argv[2];
    if (!fs::exists(file)) {
        shim::emit(shim::error_result("E_OPEN_FILE", "file not found: " + file));
        return 1;
    }
    std::error_code ec;
    fs::create_directories(out, ec);
    if (ec) {
        shim::emit(shim::error_result("E_OUTPUT_DIR", "cannot create " + out.string() + ": " + ec.message()));
        return 1;
    }

    ins_metadata::MetaDataParser parser;
    if (!parser.Parse(file)) {
        shim::emit(shim::error_result("E_PARSE_METADATA", "MetaDataParser::Parse failed for " + file));
        return 1;
    }
    std::vector<GyroDataItem_t> gyro;
    std::vector<GpsDataItem_t> gps;
    std::vector<ExposureDataItem_t> exposure;
    std::vector<RawTimelapseItem_t> timelapse;
    parser.GetGyroData(gyro);  // false/empty simply means the stream is absent
    parser.GetGPSData(gps);
    parser.GetExposureData(exposure);
    parser.GetTimelapsePtsData(timelapse);

    FILE* f = open_csv(out / "gyro.csv", "timestamp,ax,ay,az,gx,gy,gz");
    FILE* g = open_csv(out / "gps.csv", "timestamp,latitude,north_south,longitude,east_west,altitude");
    FILE* e = open_csv(out / "exposure.csv", "timestamp,shutter_speed_s");
    FILE* t = open_csv(out / "timelapse.csv", "timestamp");
    if (!f || !g || !e || !t) {
        shim::emit(shim::error_result("E_OUTPUT_DIR", "cannot write CSV files in " + out.string()));
        return 1;
    }
    for (const auto& x : gyro) {
        std::fprintf(f, "%lld,%.9g,%.9g,%.9g,%.9g,%.9g,%.9g\n", static_cast<long long>(x.timestamp),
                     x.acceleration[0], x.acceleration[1], x.acceleration[2],
                     x.rotation[0], x.rotation[1], x.rotation[2]);
    }
    for (const auto& x : gps) {
        std::fprintf(g, "%lld,%.9f,%s,%.9f,%s,%.3f\n", static_cast<long long>(x.timestampMs), x.latitude,
                     hemisphere(x.north_south), x.longitude, hemisphere(x.east_west), x.altitude);
    }
    for (const auto& x : exposure) {
        std::fprintf(e, "%lld,%.9g\n", static_cast<long long>(x.timestamp), x.shutter_speed_s);
    }
    for (const auto& x : timelapse) {
        std::fprintf(t, "%lld\n", static_cast<long long>(x.timestamp));
    }
    std::fclose(f);
    std::fclose(g);
    std::fclose(e);
    std::fclose(t);

    shim::log(TOOL, file + ": gyro=" + std::to_string(gyro.size()) + " gps=" + std::to_string(gps.size()));
    shim::emit({
        {"ok", true},
        {"camera_type", parser.GetCameraType()},
        {"firmware", parser.GetFireWareVersion()},
        {"serial", parser.GetSerialNumber()},
        {"first_timestamp", parser.GetFirstTimeStamp()},
        {"counts", {{"gyro", gyro.size()}, {"gps", gps.size()}, {"exposure", exposure.size()},
                    {"timelapse", timelapse.size()}}},
        {"files", {{"gyro", "gyro.csv"}, {"gps", "gps.csv"}, {"exposure", "exposure.csv"},
                   {"timelapse", "timelapse.csv"}}},
    });
    return 0;
}
```

- [ ] **Step 2: Add it to the Makefile**

In `container/shims/Makefile`, replace:

```make
BINS = $(OUT)/ins-probe
```

with:

```make
BINS = $(OUT)/ins-probe $(OUT)/ins-telemetry
```

Then replace:

```make
$(OUT)/ins-probe: ins_probe.cc $(HEADERS) | $(OUT)
	$(CXX) $(CXXFLAGS) $< -o $@ $(MEDIA_LIBS)

```

with:

```make
$(OUT)/ins-probe: ins_probe.cc $(HEADERS) | $(OUT)
	$(CXX) $(CXXFLAGS) $< -o $@ $(MEDIA_LIBS)

$(OUT)/ins-telemetry: ins_telemetry.cc shim_common.h | $(OUT)
	$(CXX) $(CXXFLAGS) $< -o $@ $(META_LIBS)

```

- [ ] **Step 3: Run it on the sample photo**

Run: `scripts/shim-dev.sh -m ~/Movies/editz/samples:/in:ro -m "$PWD/.shimbin:/w" -- sh -c 'ins-telemetry /in/IMG_20250709_164528_00_005.insp /w/tel && wc -l /w/tel/*.csv >&2' && rm -rf .shimbin/tel`
Expected: stdout `{"camera_type":"Insta360 X5","counts":{"exposure":0,"gps":0,"gyro":6240,"timelapse":0},"files":{…},"firmware":"v1.1.22_build1","first_timestamp":6098934,"ok":true,"serial":"…"}`; stderr shows `6241 /w/tel/gyro.csv` (header + 6240 rows) and 1-line (header-only) gps/exposure/timelapse CSVs.

- [ ] **Step 4: Check the failure path**

Run: `scripts/shim-dev.sh -- ins-telemetry /nope.insv /tmp/x; echo exit=$?`
Expected: `{"error":"E_OPEN_FILE","message":"file not found: /nope.insv","ok":false}` and `exit=1`

- [ ] **Step 5: Commit**

```bash
git add container/shims/ins_telemetry.cc container/shims/Makefile
git commit -m "build: ins-telemetry shim"
```

---

### Task 12: `ins-stitch-frames` shim

**Files:**
- Create: `container/shims/ins_stitch_frames.cc`
- Modify: `container/shims/Makefile`

- [ ] **Step 1: Design notes**

- Job JSON (from a file, or `-` for stdin) is validated strictly: unknown keys, out-of-range colour values, bad
  enums and empty frame ranges exit 2 with `E_BAD_JOB`. Python's `ShimJob` (Task 15) is the only producer.
- Video (`.insv`): `VideoStitcher` + `SetExportFrameSequence` + `SetImageSequenceInfo`. Progress callback lines
  `{"progress":N}`; the state callback with a non-zero code ends the run with the `SDKErrorCode` name. Code 0 from
  the state callback is logged, not treated as an error (the stock demo treats any call as an error; we never saw
  one with code 0, so this is a judgement call).
- `.insp` photos use `ImageStitcher` (synchronous, one output `000000.<ext>`). This is what makes the shim
  smoke-testable today without a video clip, including TEMPLATE, which stock `MediaSDKTest` cannot select.
- SIGTERM/SIGINT set a flag; the waiting loop wakes every 200 ms, calls `CancelStitch()`, prints
  `{"ok":false,"error":"E_CANCELLED",…}` and exits 128+signal. tini (PID 1) forwards the runtime's signal.
- The callbacks' mutex/condition variable are declared before the stitcher so they outlive it.
- `GetFeatureStatusMap()` goes into the final JSON as `{"feature": "on|off|skipped|failed|unknown"}`.

- [ ] **Step 2: Write `container/shims/ins_stitch_frames.cc`**

Create `container/shims/ins_stitch_frames.cc`:

```cpp
// ins-stitch-frames --job <file|-> : stitch selected frames of an Insta360 recording to a
// JPG/PNG sequence (VideoStitcher + SetExportFrameSequence), or a .insp photo to one image.
// stdout: {"progress":N} lines, then one final {"ok":...} object. SIGTERM/SIGINT -> CancelStitch().
#include <signal.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <filesystem>
#include <fstream>
#include <set>
#include <stdexcept>

#include <ins_stitcher.h>

#include "mediasdk_names.h"
#include "shim_common.h"

static const char* TOOL = "ins-stitch-frames";
namespace fs = std::filesystem;
using shim::json;

static std::atomic<int> g_signal{0};

extern "C" void on_signal(int sig) { g_signal = sig; }

struct Color {
    int exposure = 0, highlights = 0, shadows = 0, contrast = 0, brightness = 0, blackpoint = 0;
    int saturation = 0, vibrance = 0, warmth = 0, tint = 0, definition = 0;
};

struct Job {
    std::vector<std::string> inputs;
    std::string output_dir;
    std::vector<uint64_t> frames;
    ins::IMAGE_TYPE image_type = ins::IMAGE_TYPE::JPEG;
    std::string image_ext = "jpg";
    int width = 0, height = 0;
    ins::STITCH_TYPE stitch_type = ins::STITCH_TYPE::DYNAMICSTITCH;
    bool flowstate = false, direction_lock = false, denoise = false, deflicker = false, defringe = false;
    bool colorplus = false, cooling_shell = false, stitch_fusion = false;
    float colorplus_strength = 1.0f;
    ins::CameraAccessoryType accessory = ins::CameraAccessoryType::kNormal;
    Color color;
    bool disable_cuda = true, soft_encode = true, soft_decode = true;
    ins::ImageProcessingAccel accel = ins::ImageProcessingAccel::kCPU;
    std::string model_root_dir = "/opt/MediaSDK-3.1.5-linux/bin/models/";
};

static void require_keys(const json& j, const std::set<std::string>& allowed, const std::string& where) {
    if (!j.is_object()) throw std::runtime_error(where + " must be an object");
    for (auto it = j.begin(); it != j.end(); ++it) {
        if (!allowed.count(it.key())) throw std::runtime_error("unknown key in " + where + ": " + it.key());
    }
}

static int color_value(const json& c, const char* key, int lo, int hi) {
    int v = c.value(key, 0);
    if (v < lo || v > hi) {
        throw std::runtime_error(std::string("color.") + key + " out of range [" + std::to_string(lo) + "," +
                                 std::to_string(hi) + "]");
    }
    return v;
}

static Job parse_job(const json& j) {
    require_keys(j, {"inputs", "output_dir", "frame_ranges", "image_type", "output_size", "stitch_type",
                     "flowstate", "direction_lock", "denoise", "deflicker", "defringe", "colorplus",
                     "colorplus_strength", "cooling_shell", "stitch_fusion", "accessory", "color", "cpu",
                     "model_root_dir"},
                 "job");
    Job job;
    job.inputs = j.at("inputs").get<std::vector<std::string>>();
    if (job.inputs.empty()) throw std::runtime_error("inputs is empty");
    job.output_dir = j.at("output_dir").get<std::string>();
    for (const auto& r : j.at("frame_ranges")) {
        auto start = r.at(0).get<int64_t>();
        auto end = r.at(1).get<int64_t>();  // exclusive
        if (start < 0 || end <= start) throw std::runtime_error("bad frame range [" + r.dump() + "]");
        for (int64_t f = start; f < end; ++f) job.frames.push_back(static_cast<uint64_t>(f));
    }
    if (job.frames.empty()) throw std::runtime_error("frame_ranges selects no frames");
    std::string it = j.value("image_type", "jpg");
    if (it == "jpg") {
        job.image_type = ins::IMAGE_TYPE::JPEG;
    } else if (it == "png") {
        job.image_type = ins::IMAGE_TYPE::PNG;
    } else {
        throw std::runtime_error("image_type must be jpg or png");
    }
    job.image_ext = it;
    auto size = j.at("output_size");
    job.width = size.at(0).get<int>();
    job.height = size.at(1).get<int>();
    if (job.width <= 0 || job.height <= 0) throw std::runtime_error("output_size must be positive");
    auto st = shim::stitch_type_from_name(j.value("stitch_type", "dynamicstitch"));
    if (!st) throw std::runtime_error("unknown stitch_type " + j.value("stitch_type", ""));
    job.stitch_type = *st;
    job.flowstate = j.value("flowstate", false);
    job.direction_lock = j.value("direction_lock", false);
    job.denoise = j.value("denoise", false);
    job.deflicker = j.value("deflicker", false);
    job.defringe = j.value("defringe", false);
    job.colorplus = j.value("colorplus", false);
    job.colorplus_strength = j.value("colorplus_strength", 1.0f);
    job.cooling_shell = j.value("cooling_shell", false);
    job.stitch_fusion = j.value("stitch_fusion", false);
    auto acc = shim::accessory_from_name(j.value("accessory", "normal"));
    if (!acc) throw std::runtime_error("unknown accessory " + j.value("accessory", ""));
    job.accessory = *acc;
    json c = j.value("color", json::object());
    require_keys(c, {"exposure", "highlights", "shadows", "contrast", "brightness", "blackpoint", "saturation",
                     "vibrance", "warmth", "tint", "definition"},
                 "color");
    job.color.exposure = color_value(c, "exposure", -100, 100);
    job.color.highlights = color_value(c, "highlights", -100, 100);
    job.color.shadows = color_value(c, "shadows", -100, 100);
    job.color.contrast = color_value(c, "contrast", -100, 100);
    job.color.brightness = color_value(c, "brightness", -100, 100);
    job.color.blackpoint = color_value(c, "blackpoint", -100, 100);
    job.color.saturation = color_value(c, "saturation", -100, 100);
    job.color.vibrance = color_value(c, "vibrance", -100, 100);
    job.color.warmth = color_value(c, "warmth", -100, 100);
    job.color.tint = color_value(c, "tint", -100, 100);
    job.color.definition = color_value(c, "definition", 0, 100);
    json cpu = j.value("cpu", json::object());
    require_keys(cpu, {"disable_cuda", "soft_encode", "soft_decode", "accel"}, "cpu");
    job.disable_cuda = cpu.value("disable_cuda", true);
    job.soft_encode = cpu.value("soft_encode", true);
    job.soft_decode = cpu.value("soft_decode", true);
    std::string accel = cpu.value("accel", "cpu");
    if (accel == "cpu") {
        job.accel = ins::ImageProcessingAccel::kCPU;
    } else if (accel == "auto") {
        job.accel = ins::ImageProcessingAccel::kAuto;
    } else {
        throw std::runtime_error("cpu.accel must be cpu or auto");
    }
    job.model_root_dir = j.value("model_root_dir", job.model_root_dir);
    if (job.model_root_dir.empty() || job.model_root_dir.back() != '/') job.model_root_dir += '/';
    return job;
}

template <typename Stitcher>
static void apply_color(Stitcher& s, const Color& c) {
    s.SetExposure(c.exposure);
    s.SetHighlights(c.highlights);
    s.SetShadows(c.shadows);
    s.SetContrast(c.contrast);
    s.SetBrightness(c.brightness);
    s.SetBlackpoint(c.blackpoint);
    s.SetSaturation(c.saturation);
    s.SetVibrance(c.vibrance);
    s.SetWarmth(c.warmth);
    s.SetTint(c.tint);
    s.SetDefinition(c.definition);
}

static double seconds_since(std::chrono::steady_clock::time_point t0) {
    return std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
}

// .insp: ImageStitcher is synchronous and has no frame list, progress or feature map.
static int run_photo(const Job& job) {
    auto t0 = std::chrono::steady_clock::now();
    ins::ImageStitcher s;
    s.SetInputPath(job.inputs);
    s.SetOutputPath((fs::path(job.output_dir) / ("000000." + job.image_ext)).string());
    s.SetOutputSize(job.width, job.height);
    s.SetStitchType(job.stitch_type);
    s.EnableFlowState(job.flowstate);
    s.EnableDenoise(job.denoise);
    s.EnableColorPlus(job.colorplus, job.colorplus_strength);
    s.EnableCuda(!job.disable_cuda);
    s.EnableStitchFusion(job.stitch_fusion);
    s.EnableCoolingShellDetection(job.cooling_shell);
    s.SetCameraAccessoryType(job.accessory);
    s.SetImageProcessingAccelType(job.accel);
    apply_color(s, job.color);
    if (!s.Stitch()) {
        shim::emit(shim::error_result("E_RENDER_FRAME", "ImageStitcher::Stitch returned false"));
        return 1;
    }
    shim::emit({{"progress", 100}});
    shim::emit({{"ok", true}, {"frames", 1}, {"features", json::object()}, {"seconds", seconds_since(t0)}});
    return 0;
}

static json feature_map(const ins::VideoStitcher& s) {
    json out = json::object();
    for (const auto& [name, v] : s.GetFeatureStatusMap()) out[name] = shim::feature_status_name(v);
    return out;
}

static int run_video(const Job& job) {
    auto t0 = std::chrono::steady_clock::now();
    // Declared before the stitcher so they outlive it: SDK threads may call back while it is destroyed.
    std::mutex m;
    std::condition_variable cv;
    bool done = false;
    int error = 0;
    std::string error_info;
    int last = -1;
    ins::VideoStitcher s;
    s.SetInputPath(job.inputs);
    s.SetExportFrameSequence(job.frames);
    s.SetImageSequenceInfo(job.output_dir, job.image_type);
    s.SetOutputSize(job.width, job.height);
    s.SetStitchType(job.stitch_type);
    s.EnableCuda(!job.disable_cuda);
    s.SetSoftwareCodecUsage(job.soft_encode, job.soft_decode);
    s.SetImageProcessingAccelType(job.accel);
    s.EnableFlowState(job.flowstate);
    s.EnableDirectionLock(job.direction_lock);
    s.EnableDenoise(job.denoise);
    s.EnableDeflicker(job.deflicker);
    s.EnableDefringe(job.defringe);
    s.EnableColorPlus(job.colorplus, job.colorplus_strength);
    s.EnableCoolingShellDetection(job.cooling_shell);
    s.EnableStitchFusion(job.stitch_fusion);
    s.SetCameraAccessoryType(job.accessory);
    apply_color(s, job.color);

    s.SetStitchProgressCallback([&](int progress, int /*error*/) {
        std::lock_guard<std::mutex> lock(m);
        if (progress != last) {
            last = progress;
            shim::emit({{"progress", progress}});
        }
        if (progress >= 100) {
            done = true;
            cv.notify_one();
        }
    });
    s.SetStitchStateCallback([&](int code, const char* info) {
        std::lock_guard<std::mutex> lock(m);
        if (code == 0) {
            shim::log(TOOL, std::string("state: ") + (info ? info : ""));
            return;
        }
        error = code;
        error_info = info ? info : "";
        cv.notify_one();
    });

    s.StartStitch();
    bool cancelled = false;
    {
        std::unique_lock<std::mutex> lock(m);
        while (!done && error == 0) {
            cv.wait_for(lock, std::chrono::milliseconds(200));
            if (g_signal != 0) {
                cancelled = true;
                break;
            }
        }
    }
    if (cancelled) {
        shim::log(TOOL, "signal " + std::to_string(g_signal.load()) + ": cancelling");
        s.CancelStitch();
        json r = shim::error_result("E_CANCELLED", "cancelled by signal " + std::to_string(g_signal.load()));
        r["features"] = feature_map(s);
        shim::emit(r);
        return 128 + g_signal.load();
    }
    if (error != 0) {
        json r = shim::error_result(shim::sdk_error_name(error), error_info);
        r["code"] = error;
        r["features"] = feature_map(s);
        shim::emit(r);
        return 1;
    }
    shim::emit({{"ok", true},
                {"frames", job.frames.size()},
                {"features", feature_map(s)},
                {"seconds", seconds_since(t0)}});
    return 0;
}

static std::string lower_ext(const std::string& path) {
    std::string ext = fs::path(path).extension().string();
    std::transform(ext.begin(), ext.end(), ext.begin(), ::tolower);
    return ext;
}

int main(int argc, char** argv) {
    shim::init_stdout();
    ins::SetLogLevel(ins::InsLogLevel::ERR);
    if (argc == 2 && std::string(argv[1]) == "--version") {
        ins::InitEnv();
        shim::emit({{"name", TOOL}, {"version", EDITZ_SHIM_VERSION}, {"sdk", ins::GetVersion()}});
        return 0;
    }
    if (argc != 3 || std::string(argv[1]) != "--job") {
        shim::log(TOOL, "usage: ins-stitch-frames --job <job.json | ->");
        shim::emit(shim::error_result("E_USAGE", "expected --job <file|->"));
        return 2;
    }

    Job job;
    try {
        json j;
        if (std::string(argv[2]) == "-") {
            j = json::parse(std::cin);
        } else {
            std::ifstream in(argv[2]);
            if (!in) throw std::runtime_error(std::string("cannot read ") + argv[2]);
            j = json::parse(in);
        }
        job = parse_job(j);
        for (const auto& p : job.inputs) {
            if (!fs::exists(p)) throw std::runtime_error("input not found: " + p);
        }
        fs::create_directories(job.output_dir);
    } catch (const std::exception& e) {
        shim::emit(shim::error_result("E_BAD_JOB", e.what()));
        return 2;
    }

    struct sigaction sa {};
    sa.sa_handler = on_signal;
    sigemptyset(&sa.sa_mask);
    sigaction(SIGTERM, &sa, nullptr);
    sigaction(SIGINT, &sa, nullptr);

    ins::InitEnv();
    ins::SetModelFileRootDir(job.model_root_dir);
    shim::log(TOOL, std::to_string(job.frames.size()) + " frame(s) from " + job.inputs[0]);
    if (lower_ext(job.inputs[0]) == ".insp") return run_photo(job);
    return run_video(job);
}
```

- [ ] **Step 3: Add it to the Makefile**

In `container/shims/Makefile`, replace:

```make
BINS = $(OUT)/ins-probe $(OUT)/ins-telemetry
```

with:

```make
BINS = $(OUT)/ins-probe $(OUT)/ins-telemetry $(OUT)/ins-stitch-frames
```

Then replace:

```make
$(OUT)/ins-telemetry: ins_telemetry.cc shim_common.h | $(OUT)
	$(CXX) $(CXXFLAGS) $< -o $@ $(META_LIBS)

```

with:

```make
$(OUT)/ins-telemetry: ins_telemetry.cc shim_common.h | $(OUT)
	$(CXX) $(CXXFLAGS) $< -o $@ $(META_LIBS)

$(OUT)/ins-stitch-frames: ins_stitch_frames.cc $(HEADERS) | $(OUT)
	$(CXX) $(CXXFLAGS) $< -o $@ $(MEDIA_LIBS)

```

- [ ] **Step 4: Write a throwaway TEMPLATE job for the photo**

Create `.shimbin/job.json`:

```json
{"inputs":["/in/IMG_20250709_164528_00_005.insp"],"output_dir":"/w/frames","frame_ranges":[[0,1]],"image_type":"jpg","output_size":[1920,960],"stitch_type":"template","flowstate":false,"direction_lock":false,"denoise":false,"deflicker":false,"defringe":false,"colorplus":false,"colorplus_strength":1.0,"cooling_shell":false,"stitch_fusion":false,"accessory":"normal","color":{"exposure":10,"highlights":0,"shadows":0,"contrast":0,"brightness":0,"blackpoint":0,"saturation":0,"vibrance":0,"warmth":20,"tint":0,"definition":0},"cpu":{"disable_cuda":true,"soft_encode":true,"soft_decode":true,"accel":"cpu"},"model_root_dir":"/opt/MediaSDK-3.1.5-linux/bin/models/"}
```

- [ ] **Step 5: Stitch the photo**

Run: `scripts/shim-dev.sh -m ~/Movies/editz/samples:/in:ro -m "$PWD/.shimbin:/w" -- ins-stitch-frames --job /w/job.json && ls -l .shimbin/frames`
Expected: `{"progress":100}` then `{"features":{},"frames":1,"ok":true,"seconds":…}` (about 2 s), and `.shimbin/frames/000000.jpg` (~1 MB, a 1920×960 equirect; open it to check the seam).

- [ ] **Step 6: Check validation**

Run: `sed 's/"exposure":10/"exposure":101/' .shimbin/job.json > .shimbin/bad.json && scripts/shim-dev.sh -m "$PWD/.shimbin:/w" -- ins-stitch-frames --job /w/bad.json; echo exit=$?`
Expected: `{"error":"E_BAD_JOB","message":"color.exposure out of range [-100,100]","ok":false}` and `exit=2`.

- [ ] **Step 7: Rebuild the image with all three shims**

Run: `uv run editz build-image --keep-builder && uv run editz sdk -- sh -c 'ins-probe --version; ins-telemetry --version; ins-stitch-frames --version'`
Expected: three JSON lines, one per shim, each with `"version":"0.1.0"`.

- [ ] **Step 8: Commit**

```bash
git add container/shims/ins_stitch_frames.cc container/shims/Makefile
git commit -m "build: ins-stitch-frames shim"
```

---

### Task 13: `editz probe` → `probe.json`

**Files:**
- Create: `editz/probe.py`
- Modify: `editz/cli.py`
- Test: `tests/test_probe.py`
- Test: `tests/test_cli_stages.py`

- [ ] **Step 1: Behaviour**

One container run probes every source that is missing from `probe.json` (or failed before); `--force`
re-probes all. Dual-stream recordings pass their files comma-joined. When the SDK returns all zeros (`"empty":true`,
which is what X5 photos do), width/height (and, for video, fps/duration) come from host ffprobe and `via` becomes
`sdk+ffprobe`. `frame_count = floor(fps × duration + 0.01)`: the 0.01-frame tolerance turns 29.97 fps × 10.010 s =
299.9997 into 300. The stage writes `status/probe.status.json`: `ok`, `skipped` when nothing needed probing, or
`failed`.
- [ ] **Step 2: Write the failing module tests**

Create `tests/test_probe.py`:

```python
import json
from pathlib import Path

import pytest

from editz.config import SdkConfig
from editz.ffprobe import VideoInfo
from editz.probe import ProbeError, frame_count, load_probe, run_probe
from editz.project import create_project

VIDEO = "VID_20261012_101500_00_007.insv"
PHOTO = "IMG_20250709_164528_00_005.insp"


def _project(tmp_path: Path, *names: str):
    (tmp_path / "card").mkdir()
    for n in names:
        (tmp_path / "card" / n).write_bytes(b"x")
    project, _ = create_project(tmp_path / "projects", "trip", [tmp_path / "card"])
    return project


def _video_result(inputs):
    return {"inputs": inputs, "ok": True, "media_type": {"name": "VIDEO_NORMAL", "value": 0}, "width": 7680,
            "height": 3840, "fps": 29.97, "bitrate": 120000000, "duration_ms": 10010, "empty": False}


def _photo_result(inputs):
    return {"inputs": inputs, "ok": True, "media_type": {"name": "VIDEO_NORMAL", "value": 0}, "width": 0,
            "height": 0, "fps": 0.0, "bitrate": 0, "duration_ms": 0, "empty": True}


class FakeCapture:
    def __init__(self, make_results, code=0):
        self.make_results = make_results
        self.code = code
        self.cmds: list[list[str]] = []

    def __call__(self, cmd, timeout):
        self.cmds.append(cmd)
        args = cmd[cmd.index("ins-probe") + 1:]
        results = [self.make_results(a.split(",")) for a in args]
        out = "[1/6] Fetching image\n" + json.dumps({"ok": all(r["ok"] for r in results), "results": results})
        return self.code, out + "\n", "log line\n"


def no_ffprobe(path):
    raise AssertionError("ffprobe should not be called")


def test_frame_count():
    assert frame_count(29.97, 10010) == 300
    assert frame_count(30.0, 1000) == 30
    assert frame_count(0.0, 1000) == 0


def test_probe_video_writes_probe_json(tmp_path: Path):
    project = _project(tmp_path, VIDEO)
    fake = FakeCapture(_video_result)
    probe, probed = run_probe(project, SdkConfig(), capture=fake, ffprobe=no_ffprobe)
    assert probed == ["VID_20261012_101500_007"]
    (cmd,) = fake.cmds
    assert cmd[-2:] == ["ins-probe", f"/src/0/{VIDEO}"]
    assert f"type=bind,source={project.root},target=/project" in cmd
    p = load_probe(project).sources["VID_20261012_101500_007"]
    assert (p.ok, p.width, p.fps, p.frame_count, p.via) == (True, 7680, 29.97, 300, "sdk")
    assert p.media_type.name == "VIDEO_NORMAL"
    assert probe.sources["VID_20261012_101500_007"] == p


def test_probe_photo_falls_back_to_ffprobe(tmp_path: Path):
    project = _project(tmp_path, PHOTO)
    seen = []

    def ffprobe(path):
        seen.append(path)
        return VideoInfo(codec="mjpeg", width=11904, height=5952, fps=25.0)

    run_probe(project, SdkConfig(), capture=FakeCapture(_photo_result), ffprobe=ffprobe)
    p = load_probe(project).sources["IMG_20250709_164528_005"]
    assert (p.ok, p.kind, p.width, p.height, p.frame_count, p.via, p.media_type) == (
        True, "photo", 11904, 5952, 1, "sdk+ffprobe", None)
    assert seen == [(tmp_path / "card" / PHOTO).resolve()]


def test_probe_is_incremental_and_force_reprobes(tmp_path: Path):
    project = _project(tmp_path, VIDEO)
    run_probe(project, SdkConfig(), capture=FakeCapture(_video_result), ffprobe=no_ffprobe)
    again = FakeCapture(_video_result)
    _, probed = run_probe(project, SdkConfig(), capture=again, ffprobe=no_ffprobe)
    assert probed == [] and again.cmds == []
    _, probed = run_probe(project, SdkConfig(), force=True, capture=again, ffprobe=no_ffprobe)
    assert probed == ["VID_20261012_101500_007"]


def test_probe_dual_stream_joined_with_comma(tmp_path: Path):
    project = _project(tmp_path, VIDEO, "VID_20261012_101500_10_007.insv")
    fake = FakeCapture(_video_result)
    run_probe(project, SdkConfig(), capture=fake, ffprobe=no_ffprobe)
    assert fake.cmds[0][-1] == f"/src/0/{VIDEO},/src/0/VID_20261012_101500_10_007.insv"


def test_probe_failure_per_source_is_recorded(tmp_path: Path):
    project = _project(tmp_path, VIDEO)
    fake = FakeCapture(lambda inputs: {"inputs": inputs, "ok": False, "error": "E_PARSE_METADATA", "message": "x"}, 1)
    run_probe(project, SdkConfig(), capture=fake, ffprobe=no_ffprobe)
    p = load_probe(project).sources["VID_20261012_101500_007"]
    assert p.ok is False and p.error == "E_PARSE_METADATA: x"


def test_probe_without_result_raises(tmp_path: Path):
    project = _project(tmp_path, VIDEO)
    with pytest.raises(ProbeError, match="exit 137"):
        run_probe(project, SdkConfig(), capture=lambda c, t: (137, "", "Killed"), ffprobe=no_ffprobe)
    assert not project.probe_path.exists()
```

- [ ] **Step 3: Run them to verify they fail**

Run: `uv run pytest tests/test_probe.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.probe'`

- [ ] **Step 4: Implement `editz/probe.py`**

Create `editz/probe.py`:

```python
"""editz probe: ins-probe in the container -> probe.json (one entry per source id)."""
import math
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from editz.config import SdkConfig
from editz.ffprobe import VideoInfo, probe_file
from editz.fsutil import read_json, write_json
from editz.proc import run_capture
from editz.project import Project, Source
from editz.runtime import build_run_cmd
from editz.sdkrun import SHIM_TIMEOUT, CaptureRunner, explain_exit, last_result, layout_for


class MediaType(BaseModel):
    name: str
    value: int


class SourceProbe(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    kind: Literal["video", "photo"]
    ok: bool
    error: str | None = None
    media_type: MediaType | None = None
    width: int = 0
    height: int = 0
    fps: float = 0.0
    bitrate: int = 0
    duration_ms: int = 0
    frame_count: int = 0
    via: Literal["sdk", "sdk+ffprobe"] = "sdk"


class ProbeFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sources: dict[str, SourceProbe] = {}


class ProbeError(Exception):
    pass


def load_probe(project: Project) -> ProbeFile:
    if not project.probe_path.exists():
        return ProbeFile()
    return ProbeFile.model_validate(read_json(project.probe_path))


def frame_count(fps: float, duration_ms: int) -> int:
    # +0.01 frame tolerance: SDKs report 29.97 for 30000/1001, so 10.010 s gives 299.9997 frames
    return max(0, math.floor(fps * duration_ms / 1000 + 0.01))


def from_shim(source: Source, r: dict, ffprobe: Callable[[], VideoInfo]) -> SourceProbe:
    """Turn one ins-probe result into a SourceProbe, using ffprobe when the SDK reports nothing."""
    if not r.get("ok"):
        return SourceProbe(id=source.id, kind=source.kind, ok=False, error=f"{r.get('error')}: {r.get('message')}")
    p = SourceProbe(
        id=source.id, kind=source.kind, ok=True, media_type=MediaType(**r["media_type"]),
        width=r["width"], height=r["height"], fps=r["fps"], bitrate=r["bitrate"], duration_ms=r["duration_ms"],
    )
    if r.get("empty"):
        info = ffprobe()
        p.media_type = None  # the SDK's value is meaningless when everything else is zero
        p.width, p.height, p.via = info.width, info.height, "sdk+ffprobe"
        if source.kind == "video":
            p.fps = info.fps or 0.0
            p.duration_ms = round((info.duration_s or 0.0) * 1000)
    p.frame_count = 1 if source.kind == "photo" else frame_count(p.fps, p.duration_ms)
    if source.kind == "video" and p.frame_count == 0:
        p.ok, p.error = False, "no frames: fps or duration is zero"
    return p


def run_probe(
    project: Project,
    cfg: SdkConfig,
    force: bool = False,
    capture: CaptureRunner = run_capture,
    ffprobe: Callable[[Path], VideoInfo] = probe_file,
) -> tuple[ProbeFile, list[str]]:
    """Probe sources missing from probe.json (all with force). Returns (probe file, ids probed now)."""
    current = ProbeFile() if force else load_probe(project)
    todo = [s for s in project.manifest.sources if force or s.id not in current.sources or not current.sources[s.id].ok]
    if not todo:
        return current, []
    layout = layout_for(project, todo)
    args = ["ins-probe"] + [",".join(layout.guest(project.host_path(n)) for n in s.files) for s in todo]
    code, out, err = capture(build_run_cmd(cfg, args, layout.mounts), SHIM_TIMEOUT)
    result = last_result(out)
    if result is None or len(result.get("results", [])) != len(todo):
        raise ProbeError(f"ins-probe gave no usable result ({explain_exit(code)}): {err.strip()[-400:]}")
    for source, r in zip(todo, result["results"]):
        current.sources[source.id] = from_shim(source, r, lambda s=source: ffprobe(project.host_path(s.files[0])))
    write_json(project.probe_path, current.model_dump(mode="json"))
    return current, [s.id for s in todo]
```

- [ ] **Step 5: Run the module tests**

Run: `uv run pytest tests/test_probe.py -q`
Expected: PASS (`7 passed`)

- [ ] **Step 6: Write the failing CLI tests**

Create `tests/test_cli_stages.py`:

```python
import json
from pathlib import Path

from typer.testing import CliRunner

import editz.cli as cli
import editz.config as config_mod
from editz.cli import app
from editz.probe import ProbeFile, SourceProbe
from editz.status import read_status

runner = CliRunner()
SID = "VID_20261012_101500_007"


def _new(tmp_path: Path):
    card = tmp_path / "card"
    card.mkdir()
    (card / "VID_20261012_101500_00_007.insv").write_bytes(b"x")
    assert runner.invoke(app, ["new", "trip", str(card)]).exit_code == 0
    return config_mod.REPO_ROOT / "projects" / "trip"


def _probe_file(ok=True):
    return ProbeFile(sources={SID: SourceProbe(id=SID, kind="video", ok=ok, error=None if ok else "E_OPEN_FILE: x",
                                               width=7680, height=3840, fps=30.0, duration_ms=10000,
                                               frame_count=300)})


def test_probe_prints_and_records_ok(tmp_path: Path, monkeypatch):
    root = _new(tmp_path)
    monkeypatch.setattr(cli, "run_probe", lambda project, cfg, force: (_probe_file(), [SID]))
    result = runner.invoke(app, ["probe", "trip"])
    assert result.exit_code == 0, result.output
    assert f"* {SID}: video 7680x3840 30 fps 10 s (300 frames)" in result.output
    assert read_status(root, "probe").status == "ok"


def test_probe_up_to_date_is_skipped(tmp_path: Path, monkeypatch):
    root = _new(tmp_path)
    monkeypatch.setattr(cli, "run_probe", lambda project, cfg, force: (_probe_file(), []))
    assert runner.invoke(app, ["probe", "trip"]).exit_code == 0
    assert read_status(root, "probe").status == "skipped"


def test_probe_failure_exits_1_and_records_failed(tmp_path: Path, monkeypatch):
    root = _new(tmp_path)
    monkeypatch.setattr(cli, "run_probe", lambda project, cfg, force: (_probe_file(ok=False), [SID]))
    result = runner.invoke(app, ["probe", "trip"])
    assert result.exit_code == 1
    assert "E_OPEN_FILE: x" in result.output
    assert read_status(root, "probe").status == "failed"
```

- [ ] **Step 7: Run them to verify they fail**

Run: `uv run pytest tests/test_cli_stages.py -q`
Expected: FAIL with `AttributeError: <module 'editz.cli'> has no attribute 'run_probe'`

- [ ] **Step 8: Wire the command: imports**

In `editz/cli.py`, replace:

```python
from editz.proc import run_passthrough
```

with:

```python
from editz.probe import ProbeError, run_probe
from editz.proc import run_passthrough
```

Then replace:

```python
from editz.runtime import build_build_cmd, build_builder_start_cmd, build_cleanup_cmds, build_run_cmd, parse_mount
```

with:

```python
from editz.runtime import build_build_cmd, build_builder_start_cmd, build_cleanup_cmds, build_run_cmd, parse_mount
from editz.status import stage
```

- [ ] **Step 9: Wire the command: shared argument types and `probe`**

Append to the end of `editz/cli.py`:

```python


ProjectArg = Annotated[str, typer.Argument(help="Project name or path.")]
ForceOpt = Annotated[bool, typer.Option("--force", help="Redo work even if outputs exist.")]


@app.command()
def probe(project_name: ProjectArg, force: ForceOpt = False) -> None:
    """Read media info per source (ins-probe in the container) -> probe.json."""
    cfg, project = _project(project_name)
    result = None
    try:
        with stage(project.root, "probe") as run:
            result, probed = run_probe(project, cfg.sdk, force=force)
            if not probed:
                run.skip("probe.json already covers every source")
            bad = [p.id for p in result.sources.values() if not p.ok]
            if bad:
                raise ProbeError(f"probe failed for: {', '.join(bad)}")
    except (ProbeError, ProjectError) as e:
        for p in result.sources.values() if result else []:
            if not p.ok:
                typer.echo(f"  {p.id}: {p.error}", err=True)
        raise _fail(str(e)) from e
    for p in result.sources.values():
        mark = "*" if p.id in probed else " "
        typer.echo(f"{mark} {p.id}: {p.kind} {p.width}x{p.height} {p.fps:g} fps {p.duration_ms / 1000:g} s "
                   f"({p.frame_count} frames)")
```

- [ ] **Step 10: Run the suite**

Run: `uv run pytest -q`
Expected: PASS (`133 passed`)

- [ ] **Step 11: Commit**

```bash
git add editz/probe.py editz/cli.py tests/test_probe.py tests/test_cli_stages.py
git commit -m "feat: editz probe"
```

---

### Task 14: `editz telemetry` → `telemetry/<id>/*.parquet`

**Files:**
- Modify: `pyproject.toml`
- Create: `editz/telemetry.py`
- Modify: `editz/cli.py`
- Test: `tests/test_telemetry.py`
- Test: `tests/test_cli_stages.py`

- [ ] **Step 1: Why parquet (via pyarrow alone)**

The spec says `telemetry/*.parquet`. X5 gyro runs at ~1 kHz (the 0.5 s photo alone has 6,240 rows), so a
few minutes of footage is hundreds of thousands of rows that Plan 2b's candidate scoring reads repeatedly. Parquet is
typed and columnar, and with explicit schemas a header-only CSV still gives an empty but correctly typed table. The
shim writes CSV (no C++ parquet dependency); `pyarrow` converts it on the host and the raw CSVs are deleted. pandas
is not needed yet (YAGNI); Plan 2b can add it. Output per source: `{gyro,gps,exposure,timelapse}.parquet` +
`summary.json` (camera type, firmware, serial, first timestamp, row counts). Timestamps are kept exactly as the SDK
reports them: `common.h` documents mixed units, so normalising them waits for Plan 2b, where it can be checked
against a real clip.
- [ ] **Step 2: Add the dependency**

Run: `uv add 'pyarrow>=17'`
Expected: `pyproject.toml` dependencies gain `"pyarrow>=17"` and `uv.lock` updates.

- [ ] **Step 3: Write the failing module tests**

Create `tests/test_telemetry.py`:

```python
import json
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from editz.config import SdkConfig
from editz.fsutil import read_json
from editz.project import create_project
from editz.telemetry import SCHEMAS, TelemetryError, csv_to_parquet, run_telemetry, summary_path

VIDEO = "VID_20261012_101500_00_007.insv"
GYRO_CSV = "timestamp,ax,ay,az,gx,gy,gz\n5460211,-0.82,-0.69,0.07,0.017,0.027,-0.129\n5461211,-0.82,-0.68,0.07,0.021,0.022,-0.121\n"


def test_csv_to_parquet_typed(tmp_path: Path):
    (tmp_path / "gyro.csv").write_text(GYRO_CSV)
    assert csv_to_parquet(tmp_path / "gyro.csv", tmp_path / "gyro.parquet", SCHEMAS["gyro"]) == 2
    t = pq.read_table(tmp_path / "gyro.parquet")
    assert t.schema == SCHEMAS["gyro"]
    assert t.column("timestamp").to_pylist() == [5460211, 5461211]


def test_csv_to_parquet_header_only_and_empty_hemisphere(tmp_path: Path):
    (tmp_path / "e.csv").write_text("timestamp,shutter_speed_s\n")
    assert csv_to_parquet(tmp_path / "e.csv", tmp_path / "e.parquet", SCHEMAS["exposure"]) == 0
    assert pq.read_table(tmp_path / "e.parquet").schema == SCHEMAS["exposure"]
    (tmp_path / "g.csv").write_text(
        "timestamp,latitude,north_south,longitude,east_west,altitude\n1,27.7,N,85.3,E,1400.000\n2,0.0,,0.0,,0.000\n"
    )
    csv_to_parquet(tmp_path / "g.csv", tmp_path / "g.parquet", SCHEMAS["gps"])
    assert pq.read_table(tmp_path / "g.parquet").column("north_south").to_pylist() == ["N", ""]


def _project(tmp_path: Path):
    (tmp_path / "card").mkdir()
    (tmp_path / "card" / VIDEO).write_bytes(b"x")
    project, _ = create_project(tmp_path / "projects", "trip", [tmp_path / "card"])
    return project


class FakeTelemetry:
    """Pretends to be the container: writes the CSVs into the host folder behind /project."""

    def __init__(self, project, ok=True):
        self.project, self.ok, self.cmds = project, ok, []

    def __call__(self, cmd, timeout):
        self.cmds.append(cmd)
        out_dir = self.project.root / Path(cmd[-1]).relative_to("/project")
        if not self.ok:
            return 1, json.dumps({"ok": False, "error": "E_PARSE_METADATA", "message": "bad"}) + "\n", ""
        (out_dir / "gyro.csv").write_text(GYRO_CSV)
        (out_dir / "gps.csv").write_text("timestamp,latitude,north_south,longitude,east_west,altitude\n")
        (out_dir / "exposure.csv").write_text("timestamp,shutter_speed_s\n1000,0.001\n")
        (out_dir / "timelapse.csv").write_text("timestamp\n")
        result = {"ok": True, "camera_type": "Insta360 X5", "firmware": "v1.1.22_build1", "serial": "IAHEA",
                  "first_timestamp": 6098934, "counts": {"gyro": 2, "gps": 0, "exposure": 1, "timelapse": 0},
                  "files": {s: f"{s}.csv" for s in ("gyro", "gps", "exposure", "timelapse")}}
        return 0, json.dumps(result) + "\n", ""


def test_run_telemetry_writes_parquet_and_summary(tmp_path: Path):
    project = _project(tmp_path)
    fake = FakeTelemetry(project)
    (summary,) = run_telemetry(project, SdkConfig(), capture=fake)
    sid = "VID_20261012_101500_007"
    assert fake.cmds[0][-3:] == ["ins-telemetry", f"/src/0/{VIDEO}", f"/project/telemetry/{sid}/raw"]
    out = project.telemetry_dir / sid
    assert sorted(p.name for p in out.iterdir()) == [
        "exposure.parquet", "gps.parquet", "gyro.parquet", "summary.json", "timelapse.parquet"]
    assert summary["counts"] == {"gyro": 2, "gps": 0, "exposure": 1, "timelapse": 0}
    assert read_json(summary_path(project, sid))["camera_type"] == "Insta360 X5"


def test_run_telemetry_skips_done_unless_forced(tmp_path: Path):
    project = _project(tmp_path)
    run_telemetry(project, SdkConfig(), capture=FakeTelemetry(project))
    fake = FakeTelemetry(project)
    assert run_telemetry(project, SdkConfig(), capture=fake) == [] and fake.cmds == []
    assert len(run_telemetry(project, SdkConfig(), force=True, capture=fake)) == 1


def test_run_telemetry_error(tmp_path: Path):
    project = _project(tmp_path)
    with pytest.raises(TelemetryError, match="E_PARSE_METADATA: bad"):
        run_telemetry(project, SdkConfig(), capture=FakeTelemetry(project, ok=False))
    assert not summary_path(project, "VID_20261012_101500_007").exists()
```

- [ ] **Step 4: Run them to verify they fail**

Run: `uv run pytest tests/test_telemetry.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.telemetry'`

- [ ] **Step 5: Implement `editz/telemetry.py`**

Create `editz/telemetry.py`:

```python
"""editz telemetry: ins-telemetry in the container -> telemetry/<id>/{gyro,gps,exposure,timelapse}.parquet.

Timestamps are stored exactly as InsMetaDataSDK reports them; unit normalisation is Plan 2b's job
(candidates), once it can be checked against a real clip's duration.
"""
import shutil
from pathlib import Path

import pyarrow as pa
import pyarrow.csv as pacsv
import pyarrow.parquet as pq

from editz.config import SdkConfig
from editz.fsutil import write_json
from editz.proc import run_capture
from editz.project import Project, Source
from editz.runtime import build_run_cmd
from editz.sdkrun import SHIM_TIMEOUT, CaptureRunner, explain_exit, last_result, layout_for

SCHEMAS: dict[str, pa.Schema] = {
    "gyro": pa.schema([("timestamp", pa.int64())] + [(c, pa.float64()) for c in ("ax", "ay", "az", "gx", "gy", "gz")]),
    "gps": pa.schema([
        ("timestamp", pa.int64()), ("latitude", pa.float64()), ("north_south", pa.string()),
        ("longitude", pa.float64()), ("east_west", pa.string()), ("altitude", pa.float64()),
    ]),
    "exposure": pa.schema([("timestamp", pa.int64()), ("shutter_speed_s", pa.float64())]),
    "timelapse": pa.schema([("timestamp", pa.int64())]),
}


class TelemetryError(Exception):
    pass


def csv_to_parquet(csv_path: Path, parquet_path: Path, schema: pa.Schema) -> int:
    """Convert one shim CSV with a fixed schema (header-only CSVs give empty, typed tables). Returns rows."""
    table = pacsv.read_csv(
        csv_path,
        convert_options=pacsv.ConvertOptions(
            column_types={f.name: f.type for f in schema},
            strings_can_be_null=False,
            quoted_strings_can_be_null=False,
        ),
    ).select(schema.names)
    pq.write_table(table.cast(schema), parquet_path)
    return table.num_rows


def summary_path(project: Project, source_id: str) -> Path:
    return project.telemetry_dir / source_id / "summary.json"


def extract_one(project: Project, source: Source, cfg: SdkConfig, capture: CaptureRunner = run_capture) -> dict:
    out_dir = project.telemetry_dir / source.id
    raw = out_dir / "raw"
    shutil.rmtree(out_dir, ignore_errors=True)
    raw.mkdir(parents=True)
    layout = layout_for(project, [source])
    # Metadata lives in the first stream (_00_) of a recording.
    args = ["ins-telemetry", layout.guest(project.host_path(source.files[0])), layout.project_guest(project, raw)]
    code, out, err = capture(build_run_cmd(cfg, args, layout.mounts), SHIM_TIMEOUT)
    result = last_result(out)
    if result is None:
        raise TelemetryError(f"{source.id}: ins-telemetry gave no result ({explain_exit(code)}): {err.strip()[-400:]}")
    if not result["ok"]:
        raise TelemetryError(f"{source.id}: {result.get('error')}: {result.get('message')}")
    rows = {}
    for stream, schema in SCHEMAS.items():
        rows[stream] = csv_to_parquet(raw / result["files"][stream], out_dir / f"{stream}.parquet", schema)
    shutil.rmtree(raw)
    summary = {
        "source": source.id,
        "camera_type": result["camera_type"],
        "firmware": result["firmware"],
        "serial": result["serial"],
        "first_timestamp": result["first_timestamp"],
        "counts": rows,
        "files": {stream: f"{stream}.parquet" for stream in SCHEMAS},
    }
    write_json(summary_path(project, source.id), summary)
    return summary


def run_telemetry(
    project: Project, cfg: SdkConfig, force: bool = False, capture: CaptureRunner = run_capture
) -> list[dict]:
    """Extract telemetry for every source without a summary.json (all with force)."""
    done = []
    for source in project.manifest.sources:
        if not force and summary_path(project, source.id).exists():
            continue
        done.append(extract_one(project, source, cfg, capture))
    return done
```

- [ ] **Step 6: Run the module tests**

Run: `uv run pytest tests/test_telemetry.py -q`
Expected: PASS (`5 passed`)

- [ ] **Step 7: Write the failing CLI test**

Append to the end of `tests/test_cli_stages.py`:

```python


def test_telemetry_prints_counts(tmp_path: Path, monkeypatch):
    _new(tmp_path)
    summary = {"source": SID, "camera_type": "Insta360 X5", "firmware": "v1", "counts": {"gyro": 5, "gps": 0,
               "exposure": 1, "timelapse": 0}}
    monkeypatch.setattr(cli, "run_telemetry", lambda project, cfg, force: [summary])
    result = runner.invoke(app, ["telemetry", "trip"])
    assert result.exit_code == 0, result.output
    assert f"{SID}: Insta360 X5 fw v1: gyro 5, gps 0, exposure 1" in result.output
```

- [ ] **Step 8: Run it to verify it fails**

Run: `uv run pytest tests/test_cli_stages.py -q`
Expected: FAIL with `AttributeError: <module 'editz.cli'> has no attribute 'run_telemetry'`

- [ ] **Step 9: Wire the command: import**

In `editz/cli.py`, replace:

```python
from editz.status import stage
```

with:

```python
from editz.status import stage
from editz.telemetry import TelemetryError, run_telemetry
```

- [ ] **Step 10: Wire the command: `telemetry`**

Append to the end of `editz/cli.py`:

```python


@app.command()
def telemetry(project_name: ProjectArg, force: ForceOpt = False) -> None:
    """Extract gyro/GPS/exposure per source -> telemetry/<id>/*.parquet."""
    cfg, project = _project(project_name)
    try:
        with stage(project.root, "telemetry") as run:
            done = run_telemetry(project, cfg.sdk, force=force)
            if not done:
                run.skip("telemetry exists for every source")
    except (TelemetryError, ProjectError) as e:
        raise _fail(str(e)) from e
    for s in done:
        c = s["counts"]
        typer.echo(f"{s['source']}: {s['camera_type']} fw {s['firmware']}: gyro {c['gyro']}, gps {c['gps']}, "
                   f"exposure {c['exposure']}")
    if not done:
        typer.echo("telemetry up to date")
```

- [ ] **Step 11: Run the suite**

Run: `uv run pytest -q`
Expected: PASS (`139 passed`)

- [ ] **Step 12: Commit**

```bash
git add pyproject.toml uv.lock editz/telemetry.py editz/cli.py tests/test_telemetry.py tests/test_cli_stages.py
git commit -m "feat: editz telemetry to parquet"
```

---

### Task 15: Stitch job model: frame ranges, cache key, shim job

**Files:**
- Create: `editz/stitch.py`
- Test: `tests/test_stitch_model.py`

- [ ] **Step 1: Decisions**

- `frame_range(in_s, out_s, fps, frame_count)` = `[round(in·fps), round(out·fps))`, clamped to the clip; empty → error.
- Cache key = first 16 hex chars of sha256 over `{v, inputs: [[file name, size]…], frames: [start, end], params
  minus cpu}`. Hashing the frame range (not raw seconds) makes 1.0 s and 1.0001 s share a cache entry when they hit
  the same frames. Hashing names and sizes, not absolute paths, keeps the key valid when footage moves drives. The CPU
  flags never change the image, so they are not in the key.
- Defaults follow the spec's pipeline setting: DYNAMICSTITCH + FlowState + denoise, 3840×1920 JPG, CPU-only flags.
- `StitchParams` requires 2:1 output and `direction_lock ⇒ flowstate` (SDK docs: direction lock depends on FlowState).

- [ ] **Step 2: Write the failing tests**

Create `tests/test_stitch_model.py`:

```python
import pytest
from pydantic import ValidationError

from editz.stitch import (
    ColorParams, StitchError, StitchJob, StitchParams, build_shim_job, cache_key, frame_range, parse_jobs,
)


def test_frame_range_rounds_to_nearest_frame():
    assert frame_range(1.0, 3.0, 29.97, 300) == (30, 90)
    assert frame_range(0.0, 0.5, 30.0, 300) == (0, 15)


def test_frame_range_clamps_to_clip():
    assert frame_range(9.0, 20.0, 30.0, 300) == (270, 300)


def test_frame_range_empty_raises():
    with pytest.raises(StitchError, match="selects no frames"):
        frame_range(12.0, 13.0, 30.0, 300)


def test_job_validation():
    with pytest.raises(ValidationError, match="out_s must be greater"):
        StitchJob(source="a", in_s=2.0, out_s=1.0)
    with pytest.raises(ValidationError, match="2:1"):
        StitchParams(output_width=1920, output_height=1080)
    with pytest.raises(ValidationError, match="direction_lock needs flowstate"):
        StitchParams(flowstate=False, direction_lock=True)
    with pytest.raises(ValidationError):
        ColorParams(exposure=101)
    with pytest.raises(ValidationError):
        ColorParams(definition=-1)
    with pytest.raises(ValidationError):
        StitchParams(stitch_type="fast")


def test_defaults_match_spec_pipeline_setting():
    p = StitchParams()
    assert (p.stitch_type, p.flowstate, p.denoise, p.image_type) == ("dynamicstitch", True, True, "jpg")
    assert (p.cpu.disable_cuda, p.cpu.soft_decode, p.cpu.accel) == (True, True, "cpu")


def test_parse_jobs_single_or_list():
    one = '{"source": "VID_1", "in_s": 1, "out_s": 2}'
    assert [j.source for j in parse_jobs(one)] == ["VID_1"]
    assert len(parse_jobs(f"[{one}, {one}]")) == 2
    with pytest.raises(ValidationError):
        parse_jobs('{"source": "VID_1", "in_s": 1, "out_s": 2, "extra": 1}')


def test_cache_key_stable_and_sensitive():
    inputs = [("VID_00.insv", 1000)]
    base = cache_key(inputs, (30, 90), StitchParams())
    assert base == cache_key(inputs, (30, 90), StitchParams())
    assert len(base) == 16
    assert base != cache_key(inputs, (30, 91), StitchParams())
    assert base != cache_key([("VID_00.insv", 1001)], (30, 90), StitchParams())
    assert base != cache_key(inputs, (30, 90), StitchParams(color=ColorParams(warmth=5)))
    assert base != cache_key(inputs, (30, 90), StitchParams(stitch_type="template"))


def test_cache_key_ignores_cpu_flags():
    inputs = [("VID_00.insv", 1000)]
    cpu = StitchParams.model_validate({"cpu": {"accel": "auto", "disable_cuda": False}})
    assert cache_key(inputs, (0, 10), StitchParams()) == cache_key(inputs, (0, 10), cpu)


def test_build_shim_job_shape():
    params = StitchParams(stitch_type="template", output_width=1920, output_height=960, color=ColorParams(tint=-3))
    job = build_shim_job(params, ["/src/0/a.insv"], "/project/stitched/k/frames", (30, 90))
    data = job.model_dump(mode="json")
    assert data["inputs"] == ["/src/0/a.insv"]
    assert data["frame_ranges"] == [[30, 90]]
    assert data["output_size"] == [1920, 960]
    assert data["stitch_type"] == "template"
    assert data["color"]["tint"] == -3
    assert data["model_root_dir"] == "/opt/MediaSDK-3.1.5-linux/bin/models/"
    assert set(data) == {
        "inputs", "output_dir", "frame_ranges", "image_type", "output_size", "stitch_type", "flowstate",
        "direction_lock", "denoise", "deflicker", "defringe", "colorplus", "colorplus_strength", "cooling_shell",
        "stitch_fusion", "accessory", "color", "cpu", "model_root_dir",
    }
```

- [ ] **Step 3: Run them to verify they fail**

Run: `uv run pytest tests/test_stitch_model.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.stitch'`

- [ ] **Step 4: Implement the model half of `editz/stitch.py`**

Create `editz/stitch.py`:

```python
"""Stitch jobs: in/out seconds -> frame ranges -> ins-stitch-frames -> stitched/<key>/ cache."""
import hashlib
import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from editz.sdkrun import MODELS_DIR

CACHE_VERSION = 1

StitchType = Literal["template", "optflow", "dynamicstitch", "aistitch"]
Accessory = Literal[
    "auto", "normal", "invisible_dive_case_air", "invisible_dive_case_water",
    "lens_guard_a", "lens_guard_s", "nd16", "nd32", "nd64",
]
Pm100 = Annotated[int, Field(ge=-100, le=100)]


class ColorParams(BaseModel):
    """MediaSDK base colour, baked in at stitch time (Colorist pass 1)."""

    model_config = ConfigDict(extra="forbid")

    exposure: Pm100 = 0
    highlights: Pm100 = 0
    shadows: Pm100 = 0
    contrast: Pm100 = 0
    brightness: Pm100 = 0
    blackpoint: Pm100 = 0
    saturation: Pm100 = 0
    vibrance: Pm100 = 0
    warmth: Pm100 = 0
    tint: Pm100 = 0
    definition: Annotated[int, Field(ge=0, le=100)] = 0


class CpuFlags(BaseModel):
    """No NVIDIA GPU here: these never change the image, so they are not part of the cache key."""

    model_config = ConfigDict(extra="forbid")

    disable_cuda: bool = True
    soft_encode: bool = True
    soft_decode: bool = True
    accel: Literal["auto", "cpu"] = "cpu"


class StitchParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stitch_type: StitchType = "dynamicstitch"
    image_type: Literal["jpg", "png"] = "jpg"
    output_width: int = Field(3840, gt=0)
    output_height: int = Field(1920, gt=0)
    flowstate: bool = True
    direction_lock: bool = False
    denoise: bool = True
    deflicker: bool = False
    defringe: bool = False
    colorplus: bool = False
    colorplus_strength: float = Field(1.0, ge=0.0, le=1.0)
    cooling_shell: bool = False
    stitch_fusion: bool = False
    accessory: Accessory = "normal"
    color: ColorParams = ColorParams()
    cpu: CpuFlags = CpuFlags()

    @model_validator(mode="after")
    def _check(self) -> "StitchParams":
        if self.output_width != 2 * self.output_height:
            raise ValueError("output must be equirectangular 2:1 (output_width == 2 * output_height)")
        if self.direction_lock and not self.flowstate:
            raise ValueError("direction_lock needs flowstate")
        return self


class StitchJob(BaseModel):
    """One clip range to stitch. Plan 3 builds these from plan.json clips."""

    model_config = ConfigDict(extra="forbid")

    source: str
    in_s: float = Field(ge=0)
    out_s: float = Field(gt=0)
    params: StitchParams = StitchParams()

    @model_validator(mode="after")
    def _check(self) -> "StitchJob":
        if self.out_s <= self.in_s:
            raise ValueError("out_s must be greater than in_s")
        return self


JobsAdapter = TypeAdapter(StitchJob | list[StitchJob])


def parse_jobs(text: str) -> list[StitchJob]:
    jobs = JobsAdapter.validate_json(text)
    return jobs if isinstance(jobs, list) else [jobs]


class ShimJob(BaseModel):
    """The JSON ins-stitch-frames reads (container/shims/ins_stitch_frames.cc parse_job)."""

    model_config = ConfigDict(extra="forbid")

    inputs: list[str]
    output_dir: str
    frame_ranges: list[tuple[int, int]]
    image_type: Literal["jpg", "png"]
    output_size: tuple[int, int]
    stitch_type: StitchType
    flowstate: bool
    direction_lock: bool
    denoise: bool
    deflicker: bool
    defringe: bool
    colorplus: bool
    colorplus_strength: float
    cooling_shell: bool
    stitch_fusion: bool
    accessory: Accessory
    color: ColorParams
    cpu: CpuFlags
    model_root_dir: str = MODELS_DIR


class StitchError(Exception):
    pass


def frame_range(in_s: float, out_s: float, fps: float, frame_count: int) -> tuple[int, int]:
    """[start, end) frame indices for in/out seconds, clamped to the clip."""
    start = max(0, round(in_s * fps))
    end = min(frame_count, round(out_s * fps))
    if end <= start:
        raise StitchError(f"{in_s}-{out_s}s selects no frames (clip has {frame_count} at {fps} fps)")
    return start, end


def cache_key(inputs: list[tuple[str, int]], frames: tuple[int, int], params: StitchParams) -> str:
    """hash(source, in, out, stitch + base colour params). Source = file names + sizes, so the key
    survives moving the footage; in/out = the frame range they map to."""
    payload = {
        "v": CACHE_VERSION,
        "inputs": [list(i) for i in inputs],
        "frames": list(frames),
        "params": params.model_dump(mode="json", exclude={"cpu"}),
    }
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def build_shim_job(params: StitchParams, guest_inputs: list[str], guest_out: str, frames: tuple[int, int]) -> ShimJob:
    return ShimJob(
        inputs=guest_inputs,
        output_dir=guest_out,
        frame_ranges=[frames],
        image_type=params.image_type,
        output_size=(params.output_width, params.output_height),
        **params.model_dump(include={
            "stitch_type", "flowstate", "direction_lock", "denoise", "deflicker", "defringe", "colorplus",
            "colorplus_strength", "cooling_shell", "stitch_fusion", "accessory", "color", "cpu",
        }),
    )
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_stitch_model.py -q`
Expected: PASS (`9 passed`)

- [ ] **Step 6: Commit**

```bash
git add editz/stitch.py tests/test_stitch_model.py
git commit -m "feat: stitch job model, frame ranges and cache key"
```

---

### Task 16: `editz stitch-frames` → `stitched/<key>/`

**Files:**
- Modify: `editz/stitch.py`
- Modify: `editz/cli.py`
- Test: `tests/test_stitch_run.py`
- Test: `tests/test_cli_stages.py`

- [ ] **Step 1: Cache layout**

```
stitched/<key>/
  job.json        # the StitchJob + resolved frame range + key
  shim-job.json   # exactly what ins-stitch-frames read (guest paths)
  frames/         # SDK output; editz counts files with the image extension (it does not predict names)
  result.json     # written last; {"ok": true, ...} marks a usable cache entry
```
A missing or not-ok `result.json` means "stitch again" (the folder is wiped first). Exit 137 is reported as out of
memory with the `[sdk] memory` hint. Ctrl-C is forwarded as SIGINT to the runtime CLI, and the shim cancels.
- [ ] **Step 2: Write the failing runner tests**

Create `tests/test_stitch_run.py`:

```python
import json
from pathlib import Path

import pytest

from editz.config import SdkConfig
from editz.fsutil import read_json, write_json
from editz.probe import ProbeFile, SourceProbe
from editz.project import create_project
from editz.stitch import StitchError, StitchJob, StitchParams, run_stitch_jobs

VIDEO = "VID_20261012_101500_00_007.insv"
SID = "VID_20261012_101500_007"


def _project(tmp_path: Path, probed: bool = True):
    (tmp_path / "card").mkdir()
    (tmp_path / "card" / VIDEO).write_bytes(b"0123456789")
    project, _ = create_project(tmp_path / "projects", "trip", [tmp_path / "card"])
    if probed:
        probe = ProbeFile(sources={SID: SourceProbe(id=SID, kind="video", ok=True, width=7680, height=3840,
                                                    fps=30.0, duration_ms=10000, frame_count=300)})
        write_json(project.probe_path, probe.model_dump(mode="json"))
    return project


class FakeStream:
    """Pretends to be ins-stitch-frames: reads the shim job via the host path, writes N frames."""

    def __init__(self, project, frames_written=None, code=0, final=None):
        self.project, self.frames_written, self.code, self.final = project, frames_written, code, final
        self.cmds: list[list[str]] = []

    def __call__(self, cmd, on_line):
        self.cmds.append(cmd)
        host = lambda g: self.project.root / Path(g).relative_to("/project")  # noqa: E731
        shim_job = read_json(host(cmd[-1]))
        out = host(shim_job["output_dir"])
        start, end = shim_job["frame_ranges"][0]
        n = self.frames_written if self.frames_written is not None else end - start
        for i in range(n):
            (out / f"{start + i}.jpg").write_bytes(b"jpg")
        on_line("[1/6] Fetching image")
        on_line(json.dumps({"progress": 50}))
        on_line(json.dumps(self.final or {"ok": True, "frames": n, "features": {"flowstate": "on"}, "seconds": 1.5}))
        return self.code


def test_stitch_writes_cache_and_result(tmp_path: Path):
    project = _project(tmp_path)
    fake = FakeStream(project)
    progress = []
    (result,) = run_stitch_jobs(project, SdkConfig(), [StitchJob(source=SID, in_s=1.0, out_s=2.0)], stream=fake,
                                on_progress=lambda k, p: progress.append(p))
    key = result["key"]
    assert (result["ok"], result["frames"], result["frame_range"]) == (True, 30, [30, 60])
    assert result["features"] == {"flowstate": "on"}
    assert progress == [50]
    cache = project.stitched_dir / key
    assert sorted(p.name for p in cache.iterdir()) == ["frames", "job.json", "result.json", "shim-job.json"]
    shim_job = read_json(cache / "shim-job.json")
    assert shim_job["inputs"] == [f"/src/0/{VIDEO}"]
    assert shim_job["output_dir"] == f"/project/stitched/{key}/frames"
    cmd = fake.cmds[0]
    assert cmd[-3:] == ["ins-stitch-frames", "--job", f"/project/stitched/{key}/shim-job.json"]


def test_stitch_cache_hit_skips_container(tmp_path: Path):
    project = _project(tmp_path)
    job = StitchJob(source=SID, in_s=1.0, out_s=2.0)
    run_stitch_jobs(project, SdkConfig(), [job], stream=FakeStream(project))
    fake = FakeStream(project)
    (result,) = run_stitch_jobs(project, SdkConfig(), [job], stream=fake)
    assert result["cached"] is True and fake.cmds == []
    run_stitch_jobs(project, SdkConfig(), [job], force=True, stream=fake)
    assert len(fake.cmds) == 1


def test_stitch_different_params_different_cache(tmp_path: Path):
    project = _project(tmp_path)
    a = run_stitch_jobs(project, SdkConfig(), [StitchJob(source=SID, in_s=1, out_s=2)], stream=FakeStream(project))
    b = run_stitch_jobs(project, SdkConfig(), [StitchJob(source=SID, in_s=1, out_s=2,
                        params=StitchParams(stitch_type="template"))], stream=FakeStream(project))
    assert a[0]["key"] != b[0]["key"]


def test_stitch_requires_probe(tmp_path: Path):
    project = _project(tmp_path, probed=False)
    with pytest.raises(StitchError, match="editz probe"):
        run_stitch_jobs(project, SdkConfig(), [StitchJob(source=SID, in_s=1, out_s=2)], stream=FakeStream(project))


def test_stitch_shim_error_is_reported_and_not_cached(tmp_path: Path):
    project = _project(tmp_path)
    fake = FakeStream(project, frames_written=0, code=1,
                      final={"ok": False, "error": "E_CREATE_OFFSCREEN", "message": "no GL"})
    with pytest.raises(StitchError, match="E_CREATE_OFFSCREEN: no GL"):
        run_stitch_jobs(project, SdkConfig(), [StitchJob(source=SID, in_s=1, out_s=2)], stream=fake)
    assert not list(project.stitched_dir.glob("*/result.json"))


def test_stitch_oom_hint(tmp_path: Path):
    project = _project(tmp_path)

    def killed(cmd, on_line):
        return 137

    with pytest.raises(StitchError, match="memory"):
        run_stitch_jobs(project, SdkConfig(), [StitchJob(source=SID, in_s=1, out_s=2)], stream=killed)


def test_stitch_frame_count_mismatch_fails(tmp_path: Path):
    project = _project(tmp_path)
    with pytest.raises(StitchError, match="expected 30 frames, found 29"):
        run_stitch_jobs(project, SdkConfig(), [StitchJob(source=SID, in_s=1, out_s=2)],
                        stream=FakeStream(project, frames_written=29))
```

- [ ] **Step 3: Run them to verify they fail**

Run: `uv run pytest tests/test_stitch_run.py -q`
Expected: FAIL with `ImportError: cannot import name 'run_stitch_jobs' from 'editz.stitch'`

- [ ] **Step 4: Extend the imports of `editz/stitch.py`**

In `editz/stitch.py`, replace:

```python
"""Stitch jobs: in/out seconds -> frame ranges -> ins-stitch-frames -> stitched/<key>/ cache."""
import hashlib
import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from editz.sdkrun import MODELS_DIR

```

with:

```python
"""Stitch jobs: in/out seconds -> frame ranges -> ins-stitch-frames -> stitched/<key>/ cache."""
import hashlib
import json
import shutil
from collections.abc import Callable
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from editz.config import SdkConfig
from editz.fsutil import read_json, write_json
from editz.probe import ProbeFile, SourceProbe, load_probe
from editz.proc import run_streaming
from editz.project import Project, Source
from editz.runtime import build_run_cmd
from editz.sdkrun import MODELS_DIR, explain_exit, json_lines, layout_for

```

- [ ] **Step 5: Add the runner**

Append to the end of `editz/stitch.py`:

```python


def job_frames(job: StitchJob, probe: SourceProbe) -> tuple[int, int]:
    if probe.kind == "photo":
        return 0, 1
    return frame_range(job.in_s, job.out_s, probe.fps, probe.frame_count)


def require_probe(probe: ProbeFile, source: Source) -> SourceProbe:
    p = probe.sources.get(source.id)
    if p is None or not p.ok:
        raise StitchError(f"{source.id} has no usable probe; run `editz probe` first")
    return p


def resolve_job(project: Project, probe: ProbeFile, job: StitchJob) -> tuple[Source, tuple[int, int], str]:
    """(source, frame range, cache key) for a job."""
    source = project.source(job.source)
    frames = job_frames(job, require_probe(probe, source))
    inputs = [(name, project.host_path(name).stat().st_size) for name in source.files]
    return source, frames, cache_key(inputs, frames, job.params)


def cached_result(project: Project, key: str) -> dict | None:
    path = project.stitched_dir / key / "result.json"
    if not path.exists():
        return None
    result = read_json(path)
    return result if result.get("ok") else None


Streamer = Callable[[list[str], Callable[[str], None]], int]


def stitch_one(
    project: Project,
    cfg: SdkConfig,
    job: StitchJob,
    probe: ProbeFile,
    force: bool = False,
    stream: Streamer = run_streaming,
    on_progress: Callable[[str, int], None] = lambda key, pct: None,
) -> dict:
    """Stitch one job into stitched/<key>/frames/ unless a good result is cached. Returns result.json."""
    source, frames, key = resolve_job(project, probe, job)
    if not force and (hit := cached_result(project, key)) is not None:
        return {**hit, "cached": True}
    cache_dir = project.stitched_dir / key
    shutil.rmtree(cache_dir, ignore_errors=True)
    frames_dir = cache_dir / "frames"
    frames_dir.mkdir(parents=True)
    layout = layout_for(project, [source])
    shim_job = build_shim_job(
        job.params,
        [layout.guest(project.host_path(n)) for n in source.files],
        layout.project_guest(project, frames_dir),
        frames,
    )
    write_json(cache_dir / "job.json", {"job": job.model_dump(mode="json"), "frames": list(frames), "key": key})
    write_json(cache_dir / "shim-job.json", shim_job.model_dump(mode="json"))

    final: dict = {}

    def on_line(line: str) -> None:
        for obj in json_lines(line):
            if "progress" in obj:
                on_progress(key, int(obj["progress"]))
            if "ok" in obj:
                final.clear()
                final.update(obj)

    args = ["ins-stitch-frames", "--job", layout.project_guest(project, cache_dir / "shim-job.json")]
    code = stream(build_run_cmd(cfg, args, layout.mounts), on_line)
    if code != 0 or not final.get("ok"):
        detail = f"{final.get('error')}: {final.get('message')}" if final else explain_exit(code)
        raise StitchError(f"stitch {key} ({job.source} {job.in_s}-{job.out_s}s) failed: {detail}")
    files = sorted(p.name for p in frames_dir.iterdir() if p.suffix.lower() == f".{job.params.image_type}")
    expected = frames[1] - frames[0]
    if len(files) != expected:
        raise StitchError(f"stitch {key}: expected {expected} frames, found {len(files)} in {frames_dir}")
    result = {
        "ok": True,
        "key": key,
        "source": job.source,
        "frame_range": list(frames),
        "frames": expected,
        "first": files[0],
        "last": files[-1],
        "features": final.get("features", {}),
        "seconds": final.get("seconds"),
    }
    write_json(cache_dir / "result.json", result)
    return result


def run_stitch_jobs(
    project: Project,
    cfg: SdkConfig,
    jobs: list[StitchJob],
    force: bool = False,
    stream: Streamer = run_streaming,
    on_progress: Callable[[str, int], None] = lambda key, pct: None,
) -> list[dict]:
    probe = load_probe(project)
    return [stitch_one(project, cfg, j, probe, force, stream, on_progress) for j in jobs]
```

- [ ] **Step 6: Run the runner tests**

Run: `uv run pytest tests/test_stitch_run.py tests/test_stitch_model.py -q`
Expected: PASS (`16 passed`)

- [ ] **Step 7: Write the failing CLI tests**

Append to the end of `tests/test_cli_stages.py`:

```python


def test_stitch_frames_reads_job_file(tmp_path: Path, monkeypatch):
    _new(tmp_path)
    job = tmp_path / "job.json"
    job.write_text(json.dumps({"source": SID, "in_s": 1, "out_s": 2}))
    seen = {}

    def fake(project, cfg, jobs, force, on_progress):
        seen["jobs"] = jobs
        on_progress("k1", 100)
        return [{"key": "k1", "frames": 30, "source": SID, "features": {"denoise": "failed"}}]

    monkeypatch.setattr(cli, "run_stitch_jobs", fake)
    result = runner.invoke(app, ["stitch-frames", "trip", "--job", str(job)])
    assert result.exit_code == 0, result.output
    assert seen["jobs"][0].in_s == 1
    assert f"k1: stitched 30 frame(s) of {SID}  (features failed: denoise)" in result.output


def test_stitch_frames_bad_job_file(tmp_path: Path):
    _new(tmp_path)
    job = tmp_path / "job.json"
    job.write_text('{"source": "x", "in_s": 2, "out_s": 1}')
    result = runner.invoke(app, ["stitch-frames", "trip", "--job", str(job)])
    assert result.exit_code == 1
    assert "invalid job file" in result.output
```

- [ ] **Step 8: Run them to verify they fail**

Run: `uv run pytest tests/test_cli_stages.py -q`
Expected: FAIL with `AttributeError: <module 'editz.cli'> has no attribute 'run_stitch_jobs'`

- [ ] **Step 9: Wire the command: import**

In `editz/cli.py`, replace:

```python
from editz.status import stage
```

with:

```python
from editz.status import stage
from editz.stitch import StitchError, StitchJob, parse_jobs, run_stitch_jobs
```

- [ ] **Step 10: Wire the command: `stitch-frames`**

Append to the end of `editz/cli.py`:

```python


def _read_jobs(path: Path) -> list[StitchJob]:
    try:
        return parse_jobs(path.read_text())
    except OSError as e:
        raise _fail(f"cannot read {path}: {e}") from e
    except ValueError as e:  # pydantic ValidationError is a ValueError
        raise _fail(f"invalid job file {path}: {e}") from e


@app.command("stitch-frames")
def stitch_frames(
    project_name: ProjectArg,
    job: Annotated[Path, typer.Option("--job", help="JSON file: one StitchJob or a list of them.")],
    force: ForceOpt = False,
) -> None:
    """Stitch selected frame ranges in the container -> stitched/<key>/frames/."""
    cfg, project = _project(project_name)
    jobs = _read_jobs(job)

    def progress(key: str, pct: int) -> None:
        typer.echo(f"\rstitch {key}: {pct:3d}%", nl=pct >= 100, err=True)

    try:
        with stage(project.root, "stitch-frames"):
            results = run_stitch_jobs(project, cfg.sdk, jobs, force=force, on_progress=progress)
    except (StitchError, ProjectError) as e:
        raise _fail(str(e)) from e
    for r in results:
        state = "cached" if r.get("cached") else "stitched"
        failed = [k for k, v in r.get("features", {}).items() if v == "failed"]
        warn = f"  (features failed: {', '.join(failed)})" if failed else ""
        typer.echo(f"{r['key']}: {state} {r['frames']} frame(s) of {r['source']}{warn}")
```

- [ ] **Step 11: Run the suite**

Run: `uv run pytest -q`
Expected: PASS (`157 passed`)

- [ ] **Step 12: Commit**

```bash
git add editz/stitch.py editz/cli.py tests/test_stitch_run.py tests/test_cli_stages.py
git commit -m "feat: editz stitch-frames with stitched/ cache"
```

---

### Task 17: `editz import-stitched` (manual-export fallback)

**Files:**
- Create: `editz/import_stitched.py`
- Modify: `editz/cli.py`
- Test: `tests/test_import_stitched.py`
- Test: `tests/test_cli_stages.py`

- [ ] **Step 1: Behaviour**

`editz import-stitched <project> <mp4>... [--job jobs.json] [--force]`. Each file must be `.mp4`/`.mov` and
2:1 per ffprobe (Insta360 Studio's 360 export). With `--job`, the videos map one-to-one, in order, onto the jobs and
fill `stitched/<key>/clip.mp4` + `result.json` (`"imported": true`), the same key `stitch-frames` would use, so Plan
3 finds them in the same place. Without `--job` they go to `stitched/imported/<name>.mp4` + `<name>.json`. Files are
copied; the originals stay where they are.
- [ ] **Step 2: Write the failing module tests**

Create `tests/test_import_stitched.py`:

```python
from pathlib import Path

import pytest

from editz.ffprobe import VideoInfo
from editz.fsutil import read_json, write_json
from editz.import_stitched import import_stitched
from editz.probe import ProbeFile, SourceProbe
from editz.project import create_project
from editz.stitch import StitchError, StitchJob, resolve_job

VIDEO = "VID_20261012_101500_00_007.insv"
SID = "VID_20261012_101500_007"
EQUI = VideoInfo(codec="h264", width=3840, height=1920, fps=29.97, duration_s=2.0)


def _project(tmp_path: Path):
    (tmp_path / "card").mkdir()
    (tmp_path / "card" / VIDEO).write_bytes(b"0123456789")
    project, _ = create_project(tmp_path / "projects", "trip", [tmp_path / "card"])
    probe = ProbeFile(sources={SID: SourceProbe(id=SID, kind="video", ok=True, fps=30.0, duration_ms=10000,
                                                frame_count=300)})
    write_json(project.probe_path, probe.model_dump(mode="json"))
    return project


def _mp4(tmp_path: Path, name: str = "studio.mp4") -> Path:
    p = tmp_path / "exports" / name
    p.parent.mkdir(exist_ok=True)
    p.write_bytes(b"mp4")
    return p


def test_import_without_job_goes_to_imported(tmp_path: Path):
    project = _project(tmp_path)
    (r,) = import_stitched(project, [_mp4(tmp_path)], probe=lambda p: EQUI)
    dest = project.stitched_dir / "imported" / "studio.mp4"
    assert dest.read_bytes() == b"mp4"
    assert read_json(project.stitched_dir / "imported" / "studio.json")["video"]["width"] == 3840
    assert r["path"] == str(dest)


def test_import_with_job_fills_cache_entry(tmp_path: Path):
    project = _project(tmp_path)
    job = StitchJob(source=SID, in_s=1, out_s=3)
    (r,) = import_stitched(project, [_mp4(tmp_path)], jobs=[job], probe=lambda p: EQUI)
    _, frames, key = resolve_job(project, ProbeFile.model_validate(read_json(project.probe_path)), job)
    assert r["key"] == key and r["frame_range"] == [30, 90]
    assert (project.stitched_dir / key / "clip.mp4").is_file()
    meta = read_json(project.stitched_dir / key / "result.json")
    assert meta["ok"] is True and meta["imported"] is True


def test_import_rejects_non_equirect(tmp_path: Path):
    project = _project(tmp_path)
    flat = VideoInfo(codec="h264", width=1080, height=1920)
    with pytest.raises(StitchError, match="not equirectangular"):
        import_stitched(project, [_mp4(tmp_path)], probe=lambda p: flat)


def test_import_job_count_must_match(tmp_path: Path):
    project = _project(tmp_path)
    with pytest.raises(StitchError, match="one video per job"):
        import_stitched(project, [_mp4(tmp_path)], jobs=[], probe=lambda p: EQUI)


def test_import_refuses_overwrite_without_force(tmp_path: Path):
    project = _project(tmp_path)
    mp4 = _mp4(tmp_path)
    import_stitched(project, [mp4], probe=lambda p: EQUI)
    with pytest.raises(StitchError, match="--force"):
        import_stitched(project, [mp4], probe=lambda p: EQUI)
    import_stitched(project, [mp4], force=True, probe=lambda p: EQUI)


def test_import_rejects_wrong_extension(tmp_path: Path):
    project = _project(tmp_path)
    with pytest.raises(StitchError, match="mp4"):
        import_stitched(project, [_mp4(tmp_path, "x.avi")], probe=lambda p: EQUI)
```

- [ ] **Step 3: Run them to verify they fail**

Run: `uv run pytest tests/test_import_stitched.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.import_stitched'`

- [ ] **Step 4: Implement `editz/import_stitched.py`**

Create `editz/import_stitched.py`:

```python
"""Fallback when local stitching is unusable: import equirectangular MP4s exported from Insta360 Studio.

With jobs, each MP4 fills that job's cache entry (stitched/<key>/clip.mp4 + result.json with
"imported": true), so later stages find it exactly where a stitch would have put it. Without jobs,
MP4s land in stitched/imported/<name>.mp4 with a <name>.json sidecar.
"""
import shutil
from collections.abc import Callable
from pathlib import Path

from editz.ffprobe import VideoInfo, probe_file
from editz.fsutil import write_json
from editz.probe import load_probe
from editz.project import Project, check_mountable
from editz.stitch import StitchError, StitchJob, resolve_job

VIDEO_EXTS = (".mp4", ".mov")


def check_equirect(path: Path, info: VideoInfo) -> None:
    if info.width != 2 * info.height:
        raise StitchError(f"{path.name} is {info.width}x{info.height}, not equirectangular 2:1; export 360 video")


def import_stitched(
    project: Project,
    videos: list[Path],
    jobs: list[StitchJob] | None = None,
    force: bool = False,
    probe: Callable[[Path], VideoInfo] = probe_file,
    copy: Callable[[Path, Path], object] = shutil.copy2,
) -> list[dict]:
    if jobs is not None and len(jobs) != len(videos):
        raise StitchError(f"{len(videos)} video(s) but {len(jobs)} job(s); give one video per job, in order")
    for v in videos:
        if not v.is_file():
            raise StitchError(f"not found: {v}")
        if v.suffix.lower() not in VIDEO_EXTS:
            raise StitchError(f"not an .mp4/.mov: {v}")
        check_mountable(v.resolve())
    infos = [probe(v) for v in videos]
    for v, info in zip(videos, infos):
        check_equirect(v, info)

    results = []
    probe_file_data = load_probe(project) if jobs is not None else None
    for i, (v, info) in enumerate(zip(videos, infos)):
        if jobs is not None:
            job = jobs[i]
            _, frames, key = resolve_job(project, probe_file_data, job)
            dest_dir = project.stitched_dir / key
            dest, meta_path = dest_dir / f"clip{v.suffix.lower()}", dest_dir / "result.json"
            meta = {"ok": True, "imported": True, "key": key, "source": job.source, "frame_range": list(frames),
                    "file": dest.name, "video": info.model_dump(mode="json"), "from": str(v.resolve())}
        else:
            dest_dir = project.stitched_dir / "imported"
            dest, meta_path = dest_dir / v.name, dest_dir / f"{v.stem}.json"
            meta = {"ok": True, "imported": True, "file": dest.name, "video": info.model_dump(mode="json"),
                    "from": str(v.resolve())}
        if dest.exists() and not force:
            raise StitchError(f"{dest} already exists (use --force to replace)")
        if force and jobs is not None:
            shutil.rmtree(dest_dir, ignore_errors=True)
        dest_dir.mkdir(parents=True, exist_ok=True)
        copy(v, dest)
        write_json(meta_path, meta)
        results.append({**meta, "path": str(dest)})
    return results
```

- [ ] **Step 5: Run the module tests**

Run: `uv run pytest tests/test_import_stitched.py -q`
Expected: PASS (`6 passed`)

- [ ] **Step 6: Write the failing CLI test**

Append to the end of `tests/test_cli_stages.py`:

```python


def test_import_stitched_cli(tmp_path: Path, monkeypatch):
    import functools

    from editz.ffprobe import VideoInfo
    from editz.import_stitched import import_stitched

    root = _new(tmp_path)
    mp4 = tmp_path / "s.mp4"
    mp4.write_bytes(b"mp4")
    fake_probe = lambda p: VideoInfo(codec="h264", width=3840, height=1920)  # noqa: E731
    monkeypatch.setattr(cli, "import_stitched", functools.partial(import_stitched, probe=fake_probe))
    result = runner.invoke(app, ["import-stitched", "trip", str(mp4)])
    assert result.exit_code == 0, result.output
    assert (root / "stitched" / "imported" / "s.mp4").is_file()
    assert "3840x1920, h264" in result.output
```

- [ ] **Step 7: Run it to verify it fails**

Run: `uv run pytest tests/test_cli_stages.py -q`
Expected: FAIL with `AttributeError: <module 'editz.cli'> has no attribute 'import_stitched'`

- [ ] **Step 8: Wire the command: import**

In `editz/cli.py`, replace:

```python
from editz.doctor import run_checks
```

with:

```python
from editz.doctor import run_checks
from editz.import_stitched import import_stitched
```

- [ ] **Step 9: Wire the command: `import-stitched`**

Append to the end of `editz/cli.py`:

```python


@app.command("import-stitched")
def import_stitched_cmd(
    project_name: ProjectArg,
    videos: Annotated[list[Path], typer.Argument(help="Equirectangular MP4s exported from Insta360 Studio.")],
    job: Annotated[Path | None, typer.Option("--job", help="Jobs these videos stand in for, in order.")] = None,
    force: ForceOpt = False,
) -> None:
    """Fallback: import Studio-exported 360 MP4s into stitched/."""
    _, project = _project(project_name)
    jobs = _read_jobs(job) if job else None
    try:
        results = import_stitched(project, videos, jobs=jobs, force=force)
    except (StitchError, ProjectError, ValueError) as e:
        raise _fail(str(e)) from e
    for r in results:
        v = r["video"]
        typer.echo(f"imported {r['path']} ({v['width']}x{v['height']}, {v['codec']})")
```

- [ ] **Step 10: Run the suite**

Run: `uv run pytest -q`
Expected: PASS (`164 passed`)

- [ ] **Step 11: Commit**

```bash
git add editz/import_stitched.py editz/cli.py tests/test_import_stitched.py tests/test_cli_stages.py
git commit -m "feat: editz import-stitched fallback"
```

---

### Task 18: `editz doctor` checks the shims

**Files:**
- Modify: `editz/doctor.py`
- Test: `tests/test_doctor.py`

- [ ] **Step 1: Write the failing tests**

In `tests/test_doctor.py`, replace:

```python
from editz.config import SdkConfig
from editz.doctor import run_checks
```

with:

```python
from editz.config import SdkConfig
from editz.doctor import SHIM_VERSION_SCRIPT, run_checks

SHIMS_OK = (0, '{"name":"ins-probe","version":"0.1.0","sdk":"3.1.5"}\n'
               '{"name":"ins-telemetry","version":"0.1.0"}\n'
               '{"name":"ins-stitch-frames","version":"0.1.0","sdk":"3.1.5"}\n')
```

Then replace:

```python
def test_all_green():
    run = make_runner({"MediaSDKTest": (0, "usage ... -inputs ..."), "glxinfo": (0, "OpenGL renderer string: llvmpipe")})
    checks = run_checks(SdkConfig(), which=which_all, run=run)
    names = [c.name for c in checks]
    assert names == ["container CLI", "Rosetta", "container system", "SDK image", "ffmpeg", "MediaSDK runs", "software GL (xvfb)"]
    assert all(c.ok for c in checks), checks
```

with:

```python
def test_all_green():
    run = make_runner({"MediaSDKTest": (0, "usage ... -inputs ..."), "glxinfo": (0, "OpenGL renderer string: llvmpipe"),
                       SHIM_VERSION_SCRIPT: SHIMS_OK})
    checks = run_checks(SdkConfig(), which=which_all, run=run)
    names = [c.name for c in checks]
    assert names == ["container CLI", "Rosetta", "container system", "SDK image", "ffmpeg", "MediaSDK runs",
                     "software GL (xvfb)", "shim ins-probe", "shim ins-telemetry", "shim ins-stitch-frames"]
    assert all(c.ok for c in checks), checks
    assert next(c for c in checks if c.name == "shim ins-probe").detail == "v0.1.0"


def test_missing_shim_reported():
    run = make_runner({"MediaSDKTest": (0, "-inputs"), SHIM_VERSION_SCRIPT: (
        127, '{"name":"ins-probe","version":"0.1.0"}\nsh: 1: ins-telemetry: not found\n')})
    checks = run_checks(SdkConfig(gl="egl"), which=which_all, run=run)
    by_name = {c.name: c for c in checks}
    assert by_name["shim ins-probe"].ok is True
    assert by_name["shim ins-telemetry"].ok is False
    assert "editz build-image" in by_name["shim ins-stitch-frames"].detail
```

Then replace:

```python
    assert max(run.timeouts) == 600
    assert run.timeouts.count(600) == 2
```

with:

```python
    assert max(run.timeouts) == 600
    assert run.timeouts.count(600) == 3
```

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest tests/test_doctor.py -q`
Expected: FAIL with `ImportError: cannot import name 'SHIM_VERSION_SCRIPT' from 'editz.doctor'`

- [ ] **Step 3: Add the shim check (one container run for all three)**

In `editz/doctor.py`, replace:

```python
from editz.config import SdkConfig
from editz.runtime import build_run_cmd
```

with:

```python
from editz.config import SdkConfig
from editz.runtime import build_run_cmd
from editz.sdkrun import json_lines
```

Then replace:

```python
PROBE_TIMEOUT = 15
CONTAINER_TIMEOUT = 600
```

with:

```python
PROBE_TIMEOUT = 15
CONTAINER_TIMEOUT = 600
SHIMS = ("ins-probe", "ins-telemetry", "ins-stitch-frames")
# One container run for all three (each run boots a VM): every shim prints {"name": ..., "version": ...}.
SHIM_VERSION_SCRIPT = "; ".join(f"{s} --version" for s in SHIMS)
```

Then replace:

```python
        checks.append(Check("software GL (xvfb)", ok, "" if ok else f"exit {code}: {out[-400:]}"))

    return checks
```

with:

```python
        checks.append(Check("software GL (xvfb)", ok, "" if ok else f"exit {code}: {out[-400:]}"))

    code, out = run(build_run_cmd(cfg, ["sh", "-c", SHIM_VERSION_SCRIPT]), CONTAINER_TIMEOUT)
    versions = {o.get("name"): o.get("version") for o in json_lines(out)}
    for shim in SHIMS:
        ok = shim in versions
        detail = f"v{versions[shim]}" if ok else "missing: rebuild with `editz build-image`"
        checks.append(Check(f"shim {shim}", ok, detail))

    return checks
```

- [ ] **Step 4: Run the suite**

Run: `uv run pytest -q`
Expected: PASS (`165 passed`)

- [ ] **Step 5: Run doctor for real**

Run: `uv run editz doctor`
Expected: all `[ok  ]`, ending with `shim ins-probe  v0.1.0`, `shim ins-telemetry  v0.1.0`, `shim ins-stitch-frames  v0.1.0`.

- [ ] **Step 6: Commit**

```bash
git add editz/doctor.py tests/test_doctor.py
git commit -m "feat: doctor checks the shims"
```

---

### Task 19: Container smoke tests (photo now, video when a clip exists)

**Files:**
- Modify: `pyproject.toml`
- Create: `tests/test_container_smoke.py`

- [ ] **Step 1: What runs where**

These tests drive the real CLI against the real image. They are skipped unless `EDITZ_CONTAINER_TESTS=1`, so
`uv run pytest` stays fast and offline. The photo tests cover probe (with the ffprobe fallback), telemetry (photo
gyro rows, JSON shape, parquet), and a TEMPLATE stitch through `ins-stitch-frames`, plus the cache hit on a re-run.
The `needs_video` test also needs `EDITZ_SAMPLE_INSV=/path/to/clip.insv`; it is the only test that exercises
`VideoStitcher`, frame export and the SDK's frame file naming, and every video-specific Python path is already
covered by the fake-runner unit tests above.
- [ ] **Step 2: Register the markers**

In `pyproject.toml`, replace:

```toml
[tool.pytest.ini_options]
testpaths = ["tests"]
```

with:

```toml
[tool.pytest.ini_options]
testpaths = ["tests"]
markers = [
    "container: runs the real SDK image (set EDITZ_CONTAINER_TESTS=1; needs `editz build-image`)",
    "needs_video: needs a real X5 .insv clip in EDITZ_SAMPLE_INSV",
]
```

- [ ] **Step 3: Write the smoke tests**

Create `tests/test_container_smoke.py`:

```python
"""Real-container smoke tests. Off by default: EDITZ_CONTAINER_TESTS=1 uv run pytest -m container -v

Photo tests use EDITZ_SAMPLE_INSP (default ~/Movies/editz/samples/IMG_20250709_164528_00_005.insp).
Video tests also need EDITZ_SAMPLE_INSV=/path/to/clip.insv.
"""
import json
import os
from pathlib import Path

import pyarrow.parquet as pq
import pytest
from typer.testing import CliRunner

import editz.config as config_mod
from editz.cli import app
from editz.fsutil import read_json

runner = CliRunner()
DEFAULT_INSP = Path("~/Movies/editz/samples/IMG_20250709_164528_00_005.insp").expanduser()
INSP = Path(os.environ.get("EDITZ_SAMPLE_INSP", DEFAULT_INSP)).expanduser()
INSV = os.environ.get("EDITZ_SAMPLE_INSV")

pytestmark = [
    pytest.mark.container,
    pytest.mark.skipif(os.environ.get("EDITZ_CONTAINER_TESTS") != "1", reason="set EDITZ_CONTAINER_TESTS=1"),
]


def _invoke(*args: str):
    result = runner.invoke(app, list(args))
    assert result.exit_code == 0, result.output
    return result


def _project_root(name: str) -> Path:
    return config_mod.REPO_ROOT / "projects" / name


@pytest.fixture
def photo_project(tmp_path: Path) -> Path:
    if not INSP.is_file():
        pytest.skip(f"sample photo missing: {INSP}")
    _invoke("new", "photo", str(INSP))
    return _project_root("photo")


def test_photo_probe(photo_project: Path):
    _invoke("probe", "photo")
    (p,) = read_json(photo_project / "probe.json")["sources"].values()
    assert (p["ok"], p["kind"], p["width"], p["height"], p["frame_count"]) == (True, "photo", 11904, 5952, 1)


def test_photo_telemetry(photo_project: Path):
    _invoke("telemetry", "photo")
    (sdir,) = (photo_project / "telemetry").iterdir()
    summary = read_json(sdir / "summary.json")
    assert summary["camera_type"].startswith("Insta360")
    assert set(summary["counts"]) == {"gyro", "gps", "exposure", "timelapse"}
    assert pq.read_table(sdir / "gyro.parquet").num_rows == summary["counts"]["gyro"]
    assert not (sdir / "raw").exists()


def test_photo_template_stitch(photo_project: Path, tmp_path: Path):
    _invoke("probe", "photo")
    (sid,) = read_json(photo_project / "probe.json")["sources"]
    job = tmp_path / "job.json"
    job.write_text(json.dumps({"source": sid, "in_s": 0, "out_s": 1, "params": {
        "stitch_type": "template", "output_width": 1920, "output_height": 960,
        "flowstate": False, "denoise": False, "color": {"warmth": 10}}}))
    _invoke("stitch-frames", "photo", "--job", str(job))
    (result,) = [read_json(p) for p in (photo_project / "stitched").glob("*/result.json")]
    assert result["ok"] is True and result["frames"] == 1
    frame = photo_project / "stitched" / result["key"] / "frames" / result["first"]
    assert frame.stat().st_size > 10_000
    _invoke("stitch-frames", "photo", "--job", str(job))  # second run is a cache hit
    assert read_json(photo_project / "status" / "stitch-frames.status.json")["status"] == "ok"


@pytest.mark.needs_video
@pytest.mark.skipif(not INSV, reason="set EDITZ_SAMPLE_INSV to an X5 .insv clip")
def test_video_probe_telemetry_stitch(tmp_path: Path):
    _invoke("new", "video", str(Path(INSV).expanduser()))
    root = _project_root("video")
    _invoke("probe", "video")
    (p,) = read_json(root / "probe.json")["sources"].values()
    assert p["kind"] == "video" and p["fps"] > 0 and p["frame_count"] > 0 and p["via"] == "sdk"
    _invoke("telemetry", "video")
    (sdir,) = (root / "telemetry").iterdir()
    assert read_json(sdir / "summary.json")["counts"]["gyro"] > 0
    job = tmp_path / "job.json"
    job.write_text(json.dumps({"source": p["id"], "in_s": 0, "out_s": 0.5, "params": {
        "stitch_type": "template", "output_width": 1920, "output_height": 960, "flowstate": False,
        "denoise": False}}))
    _invoke("stitch-frames", "video", "--job", str(job))
    (result,) = [read_json(r) for r in (root / "stitched").glob("*/result.json")]
    assert result["ok"] is True
    assert result["frames"] == result["frame_range"][1] - result["frame_range"][0] > 0
```

- [ ] **Step 4: Check they skip by default**

Run: `uv run pytest -q`
Expected: PASS (`165 passed, 4 skipped`)

- [ ] **Step 5: Final image build (this time the builder is cleaned up)**

Run: `uv run editz build-image`
Expected: the build exits 0, then `container builder stop`, `container builder delete --force`, `container image prune` are echoed and run; `df -h /` shows the space back.

- [ ] **Step 6: Run the photo smoke tests**

Run: `EDITZ_CONTAINER_TESTS=1 uv run pytest -m container -v -rs`
Expected: `test_photo_probe PASSED`, `test_photo_telemetry PASSED`, `test_photo_template_stitch PASSED`, and `test_video_probe_telemetry_stitch SKIPPED (set EDITZ_SAMPLE_INSV to an X5 .insv clip)`. About 10 s total (each container run boots a VM in ~1–4 s).

- [ ] **Step 7: When an X5 clip is available**

Run: `EDITZ_CONTAINER_TESTS=1 EDITZ_SAMPLE_INSV=~/Movies/editz/samples/<clip>.insv uv run pytest -m needs_video -v`
Expected: PASS. If it fails on the frame count, look at `projects/video/stitched/*/frames/`: the SDK's image-sequence file naming is unverified (see Assumptions), and the check only counts files with the image extension.

- [ ] **Step 8: Commit**

```bash
git add pyproject.toml tests/test_container_smoke.py
git commit -m "test: container smoke tests for probe, telemetry and stitch"
```

---

### Task 20: End-to-end check and wrap-up

**Files:**
- Modify: `docs/spike/2026-10-18-results.md`

- [ ] **Step 1: Full unit suite**

Run: `uv run pytest -q`
Expected: PASS (`165 passed, 4 skipped`)

- [ ] **Step 2: Walk the photo through the CLI by hand**

Run:

```bash
uv run editz new demo ~/Movies/editz/samples/IMG_20250709_164528_00_005.insp
uv run editz probe demo
uv run editz telemetry demo
printf '{"source":"IMG_20250709_164528_005","in_s":0,"out_s":1,"params":{"stitch_type":"template","output_width":1920,"output_height":960,"flowstate":false,"denoise":false}}' > /tmp/editz-job.json
uv run editz stitch-frames demo --job /tmp/editz-job.json
uv run editz stitch-frames demo --job /tmp/editz-job.json
ls projects/demo projects/demo/status projects/demo/stitched/*
rm -rf projects/demo /tmp/editz-job.json
```

Expected: `probe` prints `* IMG_20250709_164528_005: photo 11904x5952 0 fps 0 s (1 frames)`; `telemetry` prints `IMG_20250709_164528_005: Insta360 X5 fw v1.1.22_build1: gyro 6240, gps 0, exposure 0`; the first `stitch-frames` prints `<key>: stitched 1 frame(s) of IMG_20250709_164528_005`, the second `<key>: cached 1 frame(s) …`; `status/` holds `probe`, `telemetry` and `stitch-frames` status files.

- [ ] **Step 3: Record what Plan 2a learned in the spike results**

Append to the end of `docs/spike/2026-10-18-results.md`:

```markdown

## Plan 2a findings (shims)

- `GetMediaFileInfo` on an X5 `.insp` returns `true` with every field zero (`media_type` 0 = VIDEO_NORMAL).
  `editz probe` flags this as `"empty"` and takes photo dimensions from host ffprobe (mjpeg 11904×5952).
- InsMetaDataSDK parses `.insp` too: camera `Insta360 X5`, firmware `v1.1.22_build1`, 6,240 gyro samples
  (timestamps step by 1000), no GPS or exposure.
- `ImageStitcher` TEMPLATE at 1920×960 on the photo takes ~2 s in the container, CPU only.
- The SDKs print to stdout; the shims move fd 1 to stderr and keep a private stdout for JSON.
```

- [ ] **Step 4: Commit**

```bash
git add docs/spike/2026-10-18-results.md
git commit -m "docs: plan 2a shim findings"
```

---

## Self-Review

**Spec coverage (Plan 2a scope):**

| Requirement | Task |
| --- | --- |
| `editz new <name> <src>...` / `editz add`, `projects/<name>/`, configurable `[paths] projects_dir` | 1, 3, 4, 5 |
| `sources/` symlinks, LRV↔INSV pairing, dual-stream grouping, `project.json` with ids and `added_at` | 3, 4 |
| Reject paths `Mount` would reject (`,` `=`) | 3 (`check_mountable`, also on the project folder in 4) |
| "only the new clips are analysed" after `add` | 13 (probe skips probed ids), 14 (telemetry skips existing summaries) |
| `status/<stage>.status.json` (`ok|failed|skipped`, error, duration, started_at), context manager, skip-if-exists | 2; used in 13, 14, 16 |
| Shim build stage, link against both SDK lib dirs, binaries in `/usr/local/bin`, reuse `unpack`, lean layers | 10 |
| `ins-probe` JSON: media_type name+int, width, height, fps, bitrate, duration_ms | 10 |
| `ins-telemetry`: gyro/gps/exposure (+timelapse) CSV + summary JSON (counts, camera, serial, firmware) | 11 |
| `ins-stitch-frames`: JSON job file or stdin, frame ranges, image type, size, stitch type incl. TEMPLATE, all cleanup and colour params, CPU flags, `{"progress":N}`, final JSON with features, SIGTERM → `CancelStitch` | 12 |
| SDKErrorCode → names; no `SDK_LOG`; non-zero exit on failure | 10–12 (`mediasdk_names.h`) |
| `editz probe` / `editz telemetry` (parquet) / `editz stitch-frames --job` (`StitchJob`, frame math, cache key) / `editz import-stitched` | 13, 14, 15–16, 17 |
| OOM exit hint (`--memory`) | 8 (`explain_exit`), used in 13, 14, 16 |
| build-image: start the builder with cpus/memory; afterwards stop + delete it and prune unless `--keep-builder` | 6 |
| doctor: shim checks | 18 |
| Unit tests with fake runners; container smoke on the `.insp`; `needs_video` test skipped without `EDITZ_SAMPLE_INSV` | every task; 19 |

**Placeholder scan:** none. Every code step has full content, and the only `<…>` left are user-supplied paths in commands (`<clip>.insv`, `<key>` printed by the tool).

**Type/name consistency (checked by the replay):** `ShimJob` fields equal the C++ `parse_job` allow-list. The accessory names in `stitch.Accessory` equal `accessory_from_name`. Stitch type names equal `stitch_type_from_name`. `SourceProbe.frame_count` feeds `job_frames`. `resolve_job` is shared by `stitch_one` and `import_stitched`, so imported clips land on the same key.

**Spec gaps / questions found while planning:**
1. The spec's `stitch-frames` row says "for each `plan.json` clip". `plan.json` doesn't exist until Plan 3, so this plan takes a job file. Plan 3 should turn plan clips into `StitchJob`s and call `run_stitch_jobs`.
2. Status paths: the spec lists both `status/<stage>.status.json` and per-reel `status/<n>/<stage>.status.json`. `status.py` supports both (`reel=`). This plan records project-level stages; `stitch-frames` is project-level here because the cache is shared across reels.
3. `telemetry/*.parquet` is flat in the spec. Here it is per source (`telemetry/<id>/<stream>.parquet`), because a project has many clips and each has four streams.
4. The spec says the X5 is the only camera, yet the SDK supports `_00_`/`_10_` dual-file recordings. This plan supports them anyway (cheap), but they are untested against real files.
5. Telemetry timestamp units are inconsistent in the SDK header. Plan 2b (candidate scoring) has to normalise them against a real clip's duration before computing per-second energy.
6. The spec's container smoke test is "a TEMPLATE stitch of the sample at small size". With no `.insv`, this plan does that on the `.insp` (ImageStitcher), and the video variant waits for `EDITZ_SAMPLE_INSV`. The spec's golden 10 s Git LFS clip still doesn't exist.
7. Image size: the spike's finding 4 (strip unused CUDA/cuDNN/NPP libs, ~8 GB) isn't in this plan. It needs an `ldd` audit of `libMediaSDK.so`'s dlopen paths, and the spike saw CUDA libraries load-fail harmlessly, so they may be dlopen'd. It is worth its own small task once video stitching is confirmed.
