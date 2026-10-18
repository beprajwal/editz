# Plan 2b: Analysis (proxy, candidates, beats, music, track) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give every project the analysis stages the agents work from: `editz proxy` (1920×960 equirect proxies), `editz preview-view` (a flat still at any yaw/pitch/fov), `editz candidates` (the top 40 scored 2–8 s windows across all sources, with 4–6 keyframes each), the music library (`editz music scan|fetch|add`, `editz beats`) and `editz track` (YOLO + ByteTrack subject yaw/pitch over time).

**Architecture:** Everything here runs on the Mac and builds on Plan 2a's project folder, manifest, status files, telemetry parquet and shims. ffmpeg does all pixel work (`v360` for every projection, `scdet` + `signalstats` for frame statistics); a pure-numpy scoring module turns telemetry and frame statistics into per-second scores and windows; librosa analyses audio; ultralytics YOLO + ByteTrack (an optional `vision` extra) tracks subjects on four flat views of the proxy. Every subprocess and network call goes through an injected runner, and synthetic footage made with ffmpeg (`tests/media.py`) stands in for X5 clips, so the whole suite runs without real footage, a container or the network.

**Tech Stack:** Python 3.12, typer, pydantic v2, numpy 2.x, pyarrow, librosa 1.0.0 (numba 0.68 / llvmlite 0.50), ffmpeg 9.0.1 (Homebrew), ultralytics 8.4.182 + torch 2.14.1 + lap 0.5.13 (optional `vision` extra, CPU), Jamendo API v3.0, pytest.

---

**Facts this plan relies on (checked on this Mac on 2026-10-18):**
- **ffmpeg `v360` conventions** (ffmpeg 9.0.1): in `v360=e:flat`, yaw 0 is the centre column of the equirect, **+yaw looks right** (towards larger x) and **+pitch looks up**. A 4 px dot drawn at a known yaw/pitch lands within 0.5° of where the rectilinear maths in Task 3 predicts, including across the ±180° seam. `h_fov`/`v_fov` are independent, so `views.py` derives `v_fov` from the output aspect.
- **Dual fisheye.** `v360=e:dfisheye:h_fov=193:v_fov=193` followed by `v360=dfisheye:e:ih_fov=193:iv_fov=193` reproduces the horizon band of a test pattern (mean absolute luma difference 1.2/255). ffmpeg's `dfisheye` output fills the corners outside the circles (`alpha_mask` doesn't blank them), so the synthetic "LRV" masks them black with `geq`, as a real fisheye sensor would.
- **Frame statistics.** `scdet=t=0,signalstats,metadata=print:file=-` prints per frame `lavfi.scd.score` (0–100; 32 at a hard cut in the fixture, 0 on a static shot) and `lavfi.signalstats.YAVG/YLOW/YHIGH/SATAVG/UAVG/VAVG`, after a `frame:N pts:P pts_time:T` line. `-loglevel error` doesn't hide it.
- **`drawbox` can't move over time** (`t` in its expressions is the thickness); a moving fixture box uses `overlay=x='…t…'`.
- **librosa 1.0.0** is the current release and installs on Python 3.12. On a 120 BPM click track `beat_track` puts beats 0.49–0.51 s apart, but its tempo estimate is 117.45 (tempogram bins), and beat times are quantised to the 512-sample hop (23 ms), so single intervals give 117.5 or 123. A median over 8-beat spans gives 120.2.
- **ultralytics 8.4.182** (torch 2.14.1, CPU on arm64) defaults to `yolo26n.pt` (5.3 MB, fetched from GitHub into whatever path `YOLO()` is given). `ultralytics.trackers.byte_tracker.BYTETracker(args).update(results)` accepts any object with `xywh`, `conf`, `cls` arrays and boolean indexing and returns `(N, 8)` rows `[x1, y1, x2, y2, track_id, score, cls, idx]` (`idx` = row of the input), or shape `(0,)` when empty. Importing the trackers needs `lap`. ultralytics writes `~/Library/Application Support/Ultralytics/settings.json` on first import unless `YOLO_CONFIG_DIR` is set before the import. ultralytics is AGPL-3.0.
- **Jamendo** `GET https://api.jamendo.com/v3.0/tracks/` takes `client_id`, `format`, `limit` (≤ 200), `order` (e.g. `popularity_total`), `fuzzytags` (OR match), `tags` (AND), `speed` (`verylow|low|medium|high|veryhigh`), `include` (`musicinfo`, `licenses`, …), `audiodlformat` (`mp31|mp32|ogg|flac`), `vocalinstrumental`, `durationbetween`, `ccsa/ccnd/ccnc`. Results carry `id`, `name`, `duration`, `artist_name`, `audiodownload` (empty when `audiodownload_allowed` is false), `license_ccurl`, `musicinfo.tags.{genres,vartags}`; the envelope is `{"headers": {"status", "error_message", …}, "results": […]}` (developer.jamendo.com). There is no BPM filter.
- **Sun elevation.** The almanac formulas in Task 6 match `astral` 3.2 (`elevation(..., with_refraction=False)`) to 0.01° at four places and times; astral is only used to get the reference numbers, not as a dependency.
- **Plan 2a facts used here:** `ins-stitch-frames` writes only image sequences (no video output) with unknown file names; `ShimJob.frame_ranges` takes any list of `[start, end)` ranges; telemetry is stored per source as `telemetry/<id>/{gyro,gps,exposure,timelapse}.parquet` + `summary.json` with raw SDK timestamps and no GPS speed column; X5 gyro timestamps step by 1000 (µs at 1 kHz).

**How this plan was checked:** on a copy of the repo with Plan 2a applied exactly as its plan specifies (its 165 tests passing), every task below was replayed in order: each "verify it fails" step failed as shown, each "verify it passes" step passed, and the counts are the real ones (279 passed, 5 skipped at the end). The opt-in real YOLO + ByteTrack test (Task 16) passed with the `vision` extra installed, and Task 18's end-to-end CLI run on synthetic footage printed what it shows. Nothing was run against a real X5 clip or LRV, since there is none on this machine.

**Assumptions (flagged; change them here if wrong):**
1. **LRV layout.** No X5 LRV was available. The default `[proxy] lrv_layout = "auto"` decides from ffprobe: two equal video streams → `two_streams` (one fisheye each, stacked side by side); one 2:1 stream with black corners → `dfisheye` (two circles side by side, the most likely X5 layout); one 2:1 stream without black corners → `equirect` (already stitched); one 1:2 stream → `dfisheye_tb` (circles stacked). Anything else asks for the config key. Per-lens FOV is assumed to be **193°** (`fisheye_fov`), the left circle is assumed to be the front lens (`lrv_yaw = 0`), and `lrv_v360_extra` passes extra `v360` options (`in_trans=1`, `ih_flip=1`, …) for rotated or mirrored circles. Check with `editz preview-view` at yaw ±90 (the seams) on the first real LRV.
2. **Telemetry time base.** For each stream, the unit (µs, ms or s) is the one that makes the stream's span closest to the clip's duration; t = 0 is `summary.json`'s `first_timestamp` when it falls inside the stream, else the first sample. GPS timestamps that read as Unix epoch time (ms or s) also give UTC. Gyro is assumed rad/s; a 99th-percentile angular speed above 35 (2000 °/s in rad/s, the sensor's limit) means deg/s and is converted.
3. **Proxy time = source time.** The LRV covers the same time span as the `.insv`; SDK proxies keep every n-th frame at `fps / n`.
4. **Proxy orientation is the camera's.** Neither LRV proxies nor SDK proxies (TEMPLATE, FlowState off) are stabilised, so yaw/pitch measured on a proxy is in the camera frame. Plan 2a stitches final frames with FlowState on by default. See spec gap 1.
5. **Golden hour** is a sun elevation of −4° to +6° when GPS gives a position and UTC time. Without that, it is warm light (mean V−U ≥ 0.03) at moderate exposure (mean luma 15–65%) over the window. The telemetry exposure stream (shutter speed) is not used.

**Out of scope (later plans):** looks, LUTs, fonts and text (2c); reframe, grade, compose and export (2d); Scout/Director/Colorist/Cameraman/QA agents and `editz run` (3). Not here either: camera.json, plan.json, beat snapping of cuts (the Director's job, using `editz beats`).

---

## File Structure

```
editz/
  config.py       # MODIFY: [paths] music_dir/models_dir, [proxy], [candidates] (+ travel/action weights), [music], [track]
  cli.py          # MODIFY: proxy, preview-view, candidates, music scan|fetch|add, beats, track; doctor gains analysis checks
  doctor.py       # MODIFY: analysis_checks() (librosa, vision extra, YOLO weights)
  ff.py           # NEW: ffmpeg argv/runner helpers, binary-stdout runner, ffprobe video streams, grey frames, raw frame streaming
  views.py        # NEW: View (yaw/pitch/fov/size) -> v360 filter; exact flat <-> sphere <-> equirect maths
  proxy.py        # NEW: LRV layout detection + v360 re-projection, or SDK TEMPLATE frames -> proxy/<id>.mp4 + .json
  preview.py      # NEW: preview-view: one flat view of a proxy at time t -> previews/*.png
  timebase.py     # NEW: telemetry timestamp unit inference, video-relative seconds, epoch detection
  sun.py          # NEW: solar elevation from lat/lon/UTC
  signals.py      # NEW: per-second gyro energy, GPS speed peak (telemetry); scene change, look appeal, warmth, luma (proxy)
  scoring.py      # NEW: content type, weight renormalisation, smoothing, peak-picked windows (pure numpy)
  candidates.py   # NEW: CandidatesFile model, golden hour, active yaw, keyframes, run_candidates -> candidates.json
  beats.py        # NEW: ffmpeg decode + librosa: bpm, beats, downbeats, phrases, drops, energy; cache by sha256
  music.py        # NEW: music/music.json catalog: scan, add, mood heuristic, track lookup
  jamendo.py      # NEW: Jamendo v3.0 search + download + BPM filter into music/jamendo/
  track.py        # NEW: 4 flat views per frame -> detections -> yaw/pitch -> tracker -> tracks/<id>_<from>-<to>.json
  vision.py       # NEW: YoloDetector + ByteTracker adapters over ultralytics (optional `vision` extra)
tests/
  media.py        # NEW: synthetic equirect/dual-fisheye/moving-box clips, click track, telemetry/probe files, project helpers
  fakes.py        # NEW: fake beat analyser for music tests
  test_ff.py test_views.py test_proxy.py test_preview.py test_cli_proxy.py test_timebase_sun.py test_signals.py
  test_scoring.py test_candidates.py test_cli_candidates.py test_beats.py test_music.py test_jamendo.py
  test_cli_music.py test_track.py test_cli_track.py           # NEW
  test_vision.py  # NEW (opt-in: EDITZ_VISION_TESTS=1, real YOLO + ByteTrack)
  test_config.py test_doctor.py                               # MODIFY
pyproject.toml    # MODIFY: numpy, librosa; optional extra `vision` (ultralytics, lap); pytest marker `vision`
config.toml       # MODIFY: commented [paths]/[proxy]/[candidates]/[music]/[track] keys
.gitignore        # MODIFY: models/
docs/spike/2026-10-18-results.md  # MODIFY: what to verify on the first real clip
```

Boundaries: `views.py` is the only place that knows projection maths, and every module renders through `View.v360()`, so Plan 2d's reframe can reuse the same yaw/pitch/fov meaning. `scoring.py` is pure numpy (no files, no ffmpeg). `signals.py` reads files and runs one ffmpeg pass. `candidates.py`, `proxy.py`, `track.py`, `music.py` and `jamendo.py` take injected runners (`run`, `stream`, `frames`, `reader`, `get`, `fetch_file`, `analyse`, `detector`, `tracker`) and return data; `cli.py` only wires and prints. ultralytics is imported only inside `vision.py`, and only when `editz track` runs without injected fakes.

**Project layout added by this plan:**

```
projects/<name>/
  proxy/<id>.mp4 + <id>.json     # 2:1 equirect proxy; {"source","via":"lrv|sdk","layout","width","height","fps","duration_s","stride"}
  proxy/.work/<id>/              # SDK proxies only, while stitching (removed after encoding)
  analysis/<id>.frames.json      # cached per-frame scdet/signalstats of the proxy (keyed by proxy size+mtime+fps)
  analysis/<id>.signals.json     # per-second signals, score and smoothed score (for tuning)
  candidates.json                # {"version":1,"sources":[...],"candidates":[{id, rank, source, in_s, out_s, peak_s, score,
                                 #   content_type, signals, golden_hour, golden_basis, sun_elevation, active_yaw, keyframes}]}
  keyframes/<candidate id>/k1..k6.jpg
  previews/<id>_t<t>_y<yaw>_p<pitch>_f<fov>_<W>x<H>.png
  tracks/<id>_<from>-<to>.json   # {"version":1,"source","from_s","to_s","fps","model","views","tracks":[...],"primary"}
  status/{proxy,candidates}.status.json
music/
  music.json                     # {"version":1,"tracks":[{id, path, title, artist, tags, mood, genre, source, ...}]}
  trending/  jamendo/  .cache/beats/<sha256[:16]>.json
models/yolo26n.pt  models/ultralytics/   # YOLO weights and ultralytics' settings (gitignored)
```

**Commands to know:** `uv run pytest -q` (everything that needs no container, network or YOLO), `EDITZ_VISION_TESTS=1 uv run --extra vision pytest -m vision -v` (real YOLO + ByteTrack), `uv sync --extra vision` (install torch/ultralytics for `editz track`).

---

## Tasks

### Task 1: Analysis dependencies and config sections

**Files:**
- Modify: `pyproject.toml` (via `uv add`)
- Modify: `editz/config.py`
- Modify: `config.toml`
- Test: `tests/test_config.py`

- [ ] **Step 1: Add the core dependencies**

Run: `uv add 'numpy>=2' 'librosa>=1.0,<1.1'`
Expected: `pyproject.toml` dependencies gain `"numpy>=2"` and `"librosa>=1.0,<1.1"`, and `uv.lock` resolves `librosa==1.0.0`, `numba==0.68.0`, `llvmlite==0.50.0`, `scipy`, `scikit-learn`, `soundfile` and friends (about 25 packages, ~45 s on first download).

- [ ] **Step 2: Write the failing config tests**

Append to the end of `tests/test_config.py`:

```python


def test_analysis_sections_defaults():
    cfg = Config()
    assert (cfg.proxy.width, cfg.proxy.lrv_layout, cfg.proxy.fisheye_fov, cfg.proxy.sdk_fps) == (1920, "auto", 193.0, 10.0)
    assert (cfg.candidates.top_n, cfg.candidates.min_len_s, cfg.candidates.max_len_s) == (40, 2.0, 8.0)
    assert (cfg.candidates.travel.look, cfg.candidates.action.gyro) == (0.40, 0.35)
    assert (cfg.music.jamendo_client_id, cfg.track.model, cfg.track.fps) == ("", "yolo26n.pt", 5.0)


def test_analysis_sections_override(tmp_path: Path):
    p = tmp_path / "config.toml"
    p.write_text('[proxy]\nlrv_layout = "dfisheye"\n[candidates.travel]\ngyro = 0.1\nspeed = 0.1\nscene = 0.4\n'
                 'look = 0.4\n[music]\njamendo_client_id = "abc"\n')
    cfg = load_config(p)
    assert cfg.proxy.lrv_layout == "dfisheye" and cfg.music.jamendo_client_id == "abc"
    assert cfg.candidates.travel.scene == 0.4 and cfg.candidates.action.gyro == 0.35


@pytest.mark.parametrize("body", [
    '[proxy]\nwidth = 1921\n',
    '[proxy]\nlrv_layout = "cube"\n',
    '[candidates]\nmin_len_s = 9\n',
    '[candidates.travel]\ngyro = -1\nspeed = 0\nscene = 0\nlook = 1\n',
    '[candidates.travel]\nscene = 1\n',  # the four weights go together
    '[track]\nconf = 2\n',
])
def test_analysis_sections_rejected(tmp_path: Path, body: str):
    p = tmp_path / "config.toml"
    p.write_text(body)
    with pytest.raises(ValidationError):
        load_config(p)


def test_music_and_models_roots(isolated):
    cwd, repo = isolated
    assert config_mod.music_root(Config()) == repo / "music"
    assert config_mod.models_root(Config()) == repo / "models"
    (repo / "config.toml").write_text('[paths]\nmusic_dir = "lib/music"\nmodels_dir = "/opt/models"\n')
    cfg = load_config()
    assert config_mod.music_root(cfg) == repo / "lib" / "music"
    assert config_mod.models_root(cfg) == Path("/opt/models")
```

- [ ] **Step 3: Run them to verify they fail**

Run: `uv run pytest tests/test_config.py -q`
Expected: FAIL (`3 failed, 24 passed`): `AttributeError: 'Config' object has no attribute 'proxy'`, a `ValidationError` (`proxy: Extra inputs are not permitted`) for the override test, and `AttributeError: module 'editz.config' has no attribute 'music_root'`. The six rejection cases already pass because `extra="forbid"` rejects the unknown sections today; after Step 4 they pass for the right reason.

- [ ] **Step 4: Add the sections to `editz/config.py`**

In `editz/config.py`, replace:

```python
from pydantic import BaseModel, ConfigDict, PositiveInt, StringConstraints
```

with:

```python
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, StringConstraints, model_validator
```

Then replace:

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

with:

```python
class PathsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Defaults: <repo root>/projects, /music, /models; relative paths are relative to the repo root.
    projects_dir: Path | None = None
    music_dir: Path | None = None
    models_dir: Path | None = None


class ProxyConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    width: int = Field(1920, ge=64, multiple_of=2)  # proxy is width x width/2 equirect
    lrv_layout: Literal["auto", "dfisheye", "dfisheye_tb", "two_streams", "equirect"] = "auto"
    fisheye_fov: float = Field(193.0, gt=90, le=360)  # per-lens FOV for v360 ih_fov/iv_fov (assumed; tune on a real LRV)
    lrv_yaw: float = Field(0.0, ge=-180, le=180)  # yaw offset so LRV and SDK proxies face the same way
    lrv_v360_extra: str = ""  # extra v360 options for odd LRV layouts, e.g. "in_trans=1:ih_flip=1"
    sdk_fps: float = Field(10.0, gt=0)  # frames/s sampled when a proxy is stitched by the SDK (no LRV)
    crf: int = Field(23, ge=0, le=51)
    preset: str = "veryfast"


class Weights(BaseModel):
    model_config = ConfigDict(extra="forbid")

    gyro: float = Field(ge=0)
    speed: float = Field(ge=0)
    scene: float = Field(ge=0)
    look: float = Field(ge=0)


class CandidatesConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    travel: Weights = Weights(gyro=0.15, speed=0.15, scene=0.30, look=0.40)
    action: Weights = Weights(gyro=0.35, speed=0.25, scene=0.20, look=0.20)
    content_type: Literal["auto", "travel", "action"] = "auto"
    action_speed_mps: float = Field(3.0, gt=0)  # median GPS speed at or above this -> action
    action_gyro_var: float = Field(0.5, gt=0)  # variance of |gyro| (rad/s)^2 at or above this -> action
    top_n: int = Field(40, ge=1)
    min_len_s: float = Field(2.0, gt=0)
    max_len_s: float = Field(8.0, gt=0)
    smooth_s: int = Field(3, ge=1)
    window_frac: float = Field(0.7, gt=0, lt=1)
    analysis_fps: float = Field(5.0, gt=0)
    scene_full: float = Field(25.0, gt=0)  # scdet score (0-100) that counts as a full-strength scene change
    speed_full_mps: float = Field(20.0, gt=0)
    gyro_floor: float = Field(1.0, gt=0)  # rad/s; gyro is scaled by max(p95 over the project, this)
    golden_sun_min: float = -4.0
    golden_sun_max: float = 6.0
    golden_warmth: float = 0.03
    keyframe_fov: float = Field(100.0, gt=0, lt=180)
    keyframe_width: int = Field(640, ge=16)
    keyframe_height: int = Field(360, ge=16)

    @model_validator(mode="after")
    def _check(self) -> "CandidatesConfig":
        if self.max_len_s < self.min_len_s:
            raise ValueError("max_len_s must be >= min_len_s")
        return self


class MusicConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    jamendo_client_id: str = ""  # free at https://devportal.jamendo.com


class TrackConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str = "yolo26n.pt"  # file name under [paths] models_dir; downloaded by ultralytics on first use
    fps: float = Field(5.0, gt=0)
    conf: float = Field(0.35, gt=0, lt=1)
    view_fov: float = Field(100.0, gt=90, lt=180)  # 4 square views at yaw 0/90/180/-90 cover the horizon
    view_size: int = Field(640, ge=64)
    classes: list[str] = [
        "person", "bicycle", "car", "motorcycle", "bus", "truck", "boat", "bird", "dog", "horse",
        "skis", "snowboard", "sports ball", "kite", "skateboard", "surfboard",
    ]


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sdk: SdkConfig = SdkConfig()
    paths: PathsConfig = PathsConfig()
    proxy: ProxyConfig = ProxyConfig()
    candidates: CandidatesConfig = CandidatesConfig()
    music: MusicConfig = MusicConfig()
    track: TrackConfig = TrackConfig()


def _repo_path(p: Path | None, default: str) -> Path:
    """Read REPO_ROOT at call time so tests can patch it."""
    if p is None:
        return REPO_ROOT / default
    p = p.expanduser()
    return p if p.is_absolute() else REPO_ROOT / p


def projects_root(cfg: Config) -> Path:
    """Where `editz new` creates projects."""
    return _repo_path(cfg.paths.projects_dir, "projects")


def music_root(cfg: Config) -> Path:
    """The music library (music.json + tracks)."""
    return _repo_path(cfg.paths.music_dir, "music")


def models_root(cfg: Config) -> Path:
    """Downloaded model weights (YOLO)."""
    return _repo_path(cfg.paths.models_dir, "models")
```

- [ ] **Step 5: Run the config tests**

Run: `uv run pytest tests/test_config.py -q`
Expected: PASS (`27 passed`)

- [ ] **Step 6: Document the keys in `config.toml`**

In `config.toml`, replace:

```toml
[paths]
# projects_dir = "projects"  # default: <repo>/projects; relative paths are relative to the repo root
```

with:

```toml
[paths]
# projects_dir = "projects"  # default: <repo>/projects; relative paths are relative to the repo root
# music_dir = "music"        # default: <repo>/music (tracks + music.json)
# models_dir = "models"      # default: <repo>/models (YOLO weights for `editz track`)

[proxy]
# width = 1920               # proxies are width x width/2 equirect
# lrv_layout = "auto"        # auto | dfisheye | dfisheye_tb | two_streams | equirect
# fisheye_fov = 193.0        # per-lens FOV of the LRV fisheyes; tune on a real clip until the seams line up
# lrv_yaw = 0.0              # turn LRV proxies so yaw 0 matches SDK-stitched frames
# lrv_v360_extra = ""        # extra v360 options for odd LRVs, e.g. "in_trans=1:ih_flip=1"
# sdk_fps = 10.0             # no LRV: frames per second the SDK stitches for the proxy

[candidates]
# top_n = 40                 # windows handed to Scout, across all sources
# content_type = "auto"      # auto | travel | action (auto: GPS speed / gyro variance thresholds below)
# action_speed_mps = 3.0
# action_gyro_var = 0.5
# min_len_s = 2.0
# max_len_s = 8.0
# smooth_s = 3

# Scoring weights (spec defaults). Uncomment a whole table: its four weights go together.
# [candidates.travel]
# gyro = 0.15
# speed = 0.15
# scene = 0.30
# look = 0.40
# [candidates.action]
# gyro = 0.35
# speed = 0.25
# scene = 0.20
# look = 0.20

[music]
# jamendo_client_id = ""     # free at https://devportal.jamendo.com; needed by `editz music fetch`

[track]
# model = "yolo26n.pt"       # under [paths] models_dir; ultralytics downloads it on first use
# fps = 5.0
# conf = 0.35
```

The weight tables stay commented as a whole because `Weights` has no per-field defaults: a `[candidates.travel]` table must give all four weights (this is tested above).

- [ ] **Step 7: Run the whole suite**

Run: `uv run pytest -q`
Expected: PASS (`174 passed, 4 skipped`)

- [ ] **Step 8: Commit**

```bash
git add pyproject.toml uv.lock editz/config.py config.toml tests/test_config.py
git commit -m "feat: analysis config sections and librosa/numpy deps"
```

---

### Task 2: ffmpeg helpers and synthetic test media

**Files:**
- Create: `tests/media.py`
- Create: `editz/ff.py`
- Test: `tests/test_ff.py`

- [ ] **Step 1: Why synthetic media**

There is no X5 `.insv` or LRV on this machine, and the spec's 10 s Git LFS sample doesn't exist yet. `tests/media.py` makes small clips with ffmpeg whose content is known exactly, so tests can assert where the interesting part is (4–8 s), where a box is (yaw −30 → +30), and what the BPM is (120). Each generator takes well under a second. `write_telemetry` / `write_probe` write the files Plan 2a's stages would have produced, using 2a's own `SCHEMAS` and `SourceProbe`. `new_project` and `cli_new` build `projects/trip` with placeholder `.insv` files (Plan 2a's grouping only looks at names).

- [ ] **Step 2: Create `tests/media.py`**

Create `tests/media.py`:

```python
"""Synthetic test media, made with ffmpeg and pyarrow, so golden tests run without real X5 footage.

- equirect_clip: 12 s 2:1 "proxy" with three shots and hard cuts at 4 s and 8 s:
  dark static grey (0-4 s), colourful moving testsrc2 (4-8 s), mid grey static (8-12 s).
- moving_box_clip: a white box gliding along the horizon from yaw -30 to +30 degrees.
- dual_fisheye: re-projects an equirect clip into a side-by-side dual-fisheye "LRV" (black outside the circles).
- click_track: clicks at a known BPM with an accent every 4th beat over a tone bed, and a quiet-to-loud
  jump (a "drop").
- write_telemetry / write_probe: the files Plan 2a's probe/telemetry stages would have written.
- new_project: a project with placeholder .insv files.
- cli_new: the same project made through `editz new` (lands under the tests' patched REPO_ROOT).
"""
import math
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from typer.testing import CliRunner

import editz.config as config_mod
from editz.cli import app
from editz.fsutil import write_json
from editz.probe import SourceProbe, load_probe
from editz.project import Project, create_project
from editz.telemetry import SCHEMAS

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not on PATH")

VIDEO = "VID_20261012_101500_00_007.insv"
LRV = "LRV_20261012_101500_01_007.lrv"
SID = "VID_20261012_101500_007"


def new_project(tmp_path: Path, *names: str, lrv: Path | None = None) -> Project:
    """projects/trip with placeholder .insv files (default: one VIDEO) and optionally a real LRV clip."""
    card = tmp_path / "card"
    card.mkdir(exist_ok=True)
    for name in names or (VIDEO,):
        (card / name).write_bytes(b"x")
    if lrv is not None:
        lrv.rename(card / LRV)
    project, _ = create_project(tmp_path / "projects", "trip", [card])
    return project


def cli_new(tmp_path: Path) -> Path:
    card = tmp_path / "card"
    card.mkdir()
    (card / VIDEO).write_bytes(b"x")
    result = CliRunner().invoke(app, ["new", "trip", str(card)])
    assert result.exit_code == 0, result.output
    return config_mod.REPO_ROOT / "projects" / "trip"


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y", *args], check=True)


def _x264(path: Path, fps: int) -> list[str]:
    return ["-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast", "-g", str(fps), "-f", "mp4", str(path)]


def equirect_clip(path: Path, width: int = 480, fps: int = 10) -> Path:
    h = width // 2
    _ffmpeg(
        "-f", "lavfi", "-i", f"color=c=0x202020:s={width}x{h}:r={fps}:d=4",
        "-f", "lavfi", "-i", f"testsrc2=s={width}x{h}:r={fps}:d=4",
        "-f", "lavfi", "-i", f"color=c=0x808080:s={width}x{h}:r={fps}:d=4",
        "-filter_complex", "[0][1][2]concat=n=3:v=1:a=0", *_x264(path, fps),
    )
    return path


def moving_box_clip(path: Path, width: int = 960, fps: int = 10, seconds: int = 4,
                    yaw_from: float = -30.0, yaw_to: float = 30.0) -> Path:
    h = width // 2
    box = width // 24
    x0 = (yaw_from / 360 + 0.5) * width - box / 2
    x1 = (yaw_to / 360 + 0.5) * width - box / 2
    x = f"{x0:.2f}+({x1 - x0:.2f})*t/{seconds}"
    _ffmpeg(
        "-f", "lavfi", "-i", f"color=c=0x101010:s={width}x{h}:r={fps}:d={seconds}",
        "-f", "lavfi", "-i", f"color=c=white:s={box}x{box}:r={fps}:d={seconds}",
        "-filter_complex", f"[0][1]overlay=x='{x}':y={h // 2 - box // 2}:eval=frame", *_x264(path, fps),
    )
    return path


def dual_fisheye(src: Path, dst: Path, fov: float = 193.0, fps: int = 10) -> Path:
    inside = "lte(hypot(mod(X,W/2)-W/4,Y-H/2),H/2)"
    _ffmpeg(
        "-i", str(src),
        "-vf", f"v360=e:dfisheye:h_fov={fov:g}:v_fov={fov:g},format=gbrp,"
               f"geq=r='r(X,Y)*{inside}':g='g(X,Y)*{inside}':b='b(X,Y)*{inside}'",
        *_x264(dst, fps),
    )
    return dst


def click_track(path: Path, bpm: float = 120.0, seconds: float = 16.0, drop_at: float = 8.0) -> Path:
    beat = 60.0 / bpm
    gain = f"if(lt(t,{drop_at:g}),0.25,0.9)*if(eq(mod(floor(t/{beat:g}),4),0),1,0.45)"
    bed = f"if(lt(t,{drop_at:g}),0.03,0.3)*sin(2*PI*220*t)"  # a sustained tone, so loudness is continuous
    click = f"{gain}*sin(2*PI*1000*t)*exp(-60*mod(t,{beat:g}))+{bed}"
    _ffmpeg("-f", "lavfi", "-i", f"aevalsrc='{click}':s=44100:d={seconds:g}", "-c:a", "libmp3lame", "-b:a", "128k",
            str(path))
    return path


def write_probe(project: Project, sid: str = SID, fps: float = 10.0, duration_s: float = 12.0) -> None:
    probe = load_probe(project)
    probe.sources[sid] = SourceProbe(id=sid, kind="video", ok=True, width=7680, height=3840, fps=fps,
                                     duration_ms=round(duration_s * 1000), frame_count=round(fps * duration_s))
    write_json(project.probe_path, probe.model_dump(mode="json"))


def write_telemetry(
    project: Project,
    sid: str = SID,
    duration_s: float = 12.0,
    gyro_hz: int = 200,
    burst: tuple[float, float] | None = (9.0, 10.0),
    burst_rad_s: float = 6.0,
    speed_mps: float | None = 1.5,
    gps_epoch_ms: int | None = None,
    latlon: tuple[float, float] = (27.7172, 85.3240),
    origin_us: int = 5_000_000,
) -> Path:
    """Gyro at gyro_hz in rad/s (quiet noise + an optional burst), GPS at 10 Hz heading north at speed_mps.

    Timestamps follow Plan 2a's raw SDK values: gyro/exposure in microseconds from an arbitrary origin
    (summary.first_timestamp), GPS in epoch milliseconds when gps_epoch_ms is given, else on the gyro clock.
    """
    out = project.telemetry_dir / sid
    out.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(7)
    t = np.arange(0, duration_s, 1 / gyro_hz)
    g = rng.normal(0, 0.05, size=(len(t), 3))
    if burst:
        on = (t >= burst[0]) & (t < burst[1])
        g[on] += burst_rad_s * np.sin(2 * math.pi * 3 * t[on])[:, None]
    a = rng.normal(0, 0.02, size=(len(t), 3)) + np.array([0, 0, 1.0])
    ts = (origin_us + t * 1e6).astype(np.int64)
    gyro = pa.table({"timestamp": ts, "ax": a[:, 0], "ay": a[:, 1], "az": a[:, 2],
                     "gx": g[:, 0], "gy": g[:, 1], "gz": g[:, 2]}, schema=SCHEMAS["gyro"])
    pq.write_table(gyro, out / "gyro.parquet")
    n_gps = 0
    if speed_mps is None:
        gps = SCHEMAS["gps"].empty_table()
    else:
        tg = np.arange(0, duration_s, 0.1)
        n_gps = len(tg)
        lat = latlon[0] + speed_mps * tg / 111_320.0
        gts = (gps_epoch_ms + tg * 1000).astype(np.int64) if gps_epoch_ms else (origin_us + tg * 1e6).astype(np.int64)
        gps = pa.table({"timestamp": gts, "latitude": lat, "north_south": ["N"] * n_gps,
                        "longitude": np.full(n_gps, latlon[1]), "east_west": ["E"] * n_gps,
                        "altitude": np.full(n_gps, 1400.0)}, schema=SCHEMAS["gps"])
    pq.write_table(gps, out / "gps.parquet")
    te = np.arange(0, duration_s, 1.0)
    exposure = pa.table({"timestamp": (origin_us + te * 1e6).astype(np.int64),
                         "shutter_speed_s": np.full(len(te), 1 / 500)}, schema=SCHEMAS["exposure"])
    pq.write_table(exposure, out / "exposure.parquet")
    pq.write_table(SCHEMAS["timelapse"].empty_table(), out / "timelapse.parquet")
    write_json(out / "summary.json", {
        "source": sid, "camera_type": "Insta360 X5", "firmware": "test", "serial": "TEST",
        "first_timestamp": origin_us, "counts": {"gyro": len(t), "gps": n_gps, "exposure": len(te), "timelapse": 0},
        "files": {s: f"{s}.parquet" for s in SCHEMAS},
    })
    return out
```

- [ ] **Step 3: Write the failing helper tests**

Create `tests/test_ff.py`:

```python
from pathlib import Path

import pytest
from media import click_track, dual_fisheye, equirect_clip, moving_box_clip, needs_ffmpeg

from editz.ff import FFmpegError, ffmpeg, gray_frame, iter_raw_frames, run_ffmpeg, video_streams
from editz.ffprobe import probe_file


def test_ffmpeg_argv_is_quiet_and_non_interactive():
    assert ffmpeg("-i", "a.mp4", "b.png") == [
        "ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y", "-i", "a.mp4", "b.png"]


def test_run_ffmpeg_reports_stderr():
    assert run_ffmpeg(["ffmpeg"], run=lambda cmd, t: (0, "out", "")) == "out"
    with pytest.raises(FFmpegError, match="exit 1.*Invalid data"):
        run_ffmpeg(["ffmpeg"], run=lambda cmd, t: (1, "", "Invalid data found"))


def test_gray_frame_error():
    with pytest.raises(FFmpegError, match="no frame"):
        gray_frame(Path("x.mp4"), 1.0, 8, 4, run=lambda cmd, t: (0, b"", ""))


@needs_ffmpeg
def test_fixture_media(tmp_path: Path):
    eq = equirect_clip(tmp_path / "eq.mp4")
    info = probe_file(eq)
    assert (info.width, info.height, info.fps, info.nb_frames) == (480, 240, 10.0, 120)
    assert gray_frame(eq, 1.0, 64, 32).mean() < 50 < gray_frame(eq, 6.0, 64, 32).mean()
    (s,) = video_streams(eq)
    assert (s["width"], s["height"]) == (480, 240)
    df = gray_frame(dual_fisheye(eq, tmp_path / "lrv.mp4"), 6.0, 64, 32)
    assert df[0:3, 0:4].mean() < 10 < df[12:20, 12:20].mean()  # black outside the fisheye circles
    assert probe_file(moving_box_clip(tmp_path / "box.mp4")).duration_s == pytest.approx(4.0, abs=0.05)
    assert click_track(tmp_path / "c.mp3", seconds=4).stat().st_size > 10_000


@needs_ffmpeg
def test_iter_raw_frames(tmp_path: Path):
    eq = equirect_clip(tmp_path / "eq.mp4")
    cmd = ffmpeg("-i", str(eq), "-frames:v", "3", "-vf", "scale=8:4,format=gray", "-f", "rawvideo", "-")
    assert [len(c) for c in iter_raw_frames(cmd, 32)] == [32, 32, 32]
    with pytest.raises(FFmpegError):
        list(iter_raw_frames(ffmpeg("-i", str(tmp_path / "missing.mp4"), "-f", "rawvideo", "-"), 32))
```

- [ ] **Step 4: Run them to verify they fail**

Run: `uv run pytest tests/test_ff.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.ff'`

- [ ] **Step 5: Implement `editz/ff.py`**

Create `editz/ff.py`:

```python
"""Small ffmpeg/ffprobe helpers shared by the analysis stages (host side, never in the container)."""
import json
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path

import numpy as np

from editz.ffprobe import ffprobe_cmd
from editz.proc import run_capture
from editz.sdkrun import CaptureRunner

FFMPEG_TIMEOUT = 3600
BytesRunner = Callable[[list[str], int], tuple[int, bytes, str]]


class FFmpegError(Exception):
    pass


def ffmpeg(*args: str) -> list[str]:
    """An ffmpeg argv: quiet, never interactive, overwrite outputs."""
    return ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y", *args]


def run_ffmpeg(cmd: list[str], run: CaptureRunner = run_capture, timeout: int = FFMPEG_TIMEOUT) -> str:
    """Run an ffmpeg argv to completion; return stdout or raise FFmpegError with the stderr tail."""
    code, out, err = run(cmd, timeout)
    if code != 0:
        raise FFmpegError(f"ffmpeg failed (exit {code}): {err.strip()[-600:]}")
    return out


def run_bytes(cmd: list[str], timeout: int = FFMPEG_TIMEOUT) -> tuple[int, bytes, str]:
    """Like proc.run_capture, but stdout stays binary (raw frames, PCM)."""
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout)
    except FileNotFoundError:
        return 127, b"", f"`{cmd[0]}` not found on PATH — run `editz doctor`"
    except subprocess.TimeoutExpired:
        return 124, b"", f"timed out after {timeout}s: {' '.join(cmd)}"
    return p.returncode, p.stdout, p.stderr.decode(errors="replace")


def video_streams(path: Path, run: CaptureRunner = run_capture) -> list[dict]:
    """ffprobe's video streams (cover art excluded), in file order."""
    code, out, err = run(ffprobe_cmd(path), 60)
    if code != 0:
        raise FFmpegError(f"ffprobe failed on {path}: {err.strip() or f'exit {code}'}")
    streams = json.loads(out).get("streams", [])
    return [s for s in streams
            if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")]


def gray_frame(path: Path, t: float, width: int, height: int, run: BytesRunner = run_bytes) -> np.ndarray:
    """One frame at time t, scaled to width x height, as a float32 luma array in 0..255."""
    cmd = ffmpeg("-ss", f"{t:.3f}", "-i", str(path), "-frames:v", "1",
                 "-vf", f"scale={width}:{height}:flags=area,format=gray", "-f", "rawvideo", "-")
    code, out, err = run(cmd, 120)
    if code != 0 or len(out) < width * height:
        raise FFmpegError(f"cannot decode a frame at {t:.2f}s of {path}: {err.strip()[-300:] or 'no frame'}")
    return np.frombuffer(out[: width * height], dtype=np.uint8).reshape(height, width).astype(np.float32)


def iter_raw_frames(cmd: list[str], frame_bytes: int) -> Iterator[bytes]:
    """Stream fixed-size raw frames from an ffmpeg argv that writes rawvideo to stdout."""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        while True:
            chunk = proc.stdout.read(frame_bytes)
            if len(chunk) < frame_bytes:
                break
            yield chunk
    finally:
        proc.stdout.close()
        err = proc.stderr.read().decode(errors="replace")
        code = proc.wait()
    if code != 0:
        raise FFmpegError(f"ffmpeg failed (exit {code}): {err.strip()[-600:]}")
```

- [ ] **Step 6: Run the tests**

Run: `uv run pytest tests/test_ff.py -q`
Expected: PASS (`5 passed`)

- [ ] **Step 7: Commit**

```bash
git add editz/ff.py tests/media.py tests/test_ff.py
git commit -m "feat: ffmpeg helpers and synthetic test media"
```

---

### Task 3: Flat-view geometry

**Files:**
- Create: `editz/views.py`
- Test: `tests/test_views.py`

- [ ] **Step 1: Decisions**

- One `View(yaw, pitch, fov, width, height)` type for every flat render (keyframes, previews, tracking; later reframe). `fov` is the **horizontal** field of view; `v_fov = 2·atan(tan(fov/2)·h/w)`, so a 1080×1920 view at fov 90 is 121° tall.
- `flat_to_angles` / `angles_to_flat` are the exact inverse pair of what `v360=e:flat` renders (rotate the camera ray by pitch about x, then by yaw about y). The ffmpeg-backed test draws a dot at a known yaw/pitch and checks the round trip to 0.5°.
- Yaw is wrapped to (−180, 180]; 180 stays 180 (ffmpeg accepts both ends).

- [ ] **Step 2: Write the failing tests**

Create `tests/test_views.py`:

```python
import subprocess

import numpy as np
import pytest
from media import needs_ffmpeg

from editz.views import (
    View, angles_to_equirect, angles_to_flat, equirect_to_angles, flat_to_angles, parse_size, wrap_yaw,
)


def test_wrap_yaw():
    assert [wrap_yaw(y) for y in (0, 180, -180, 190, -190, 540, 359.5)] == [0, 180, 180, -170, 170, 180, -0.5]


def test_v_fov_follows_aspect():
    assert View(0, 0, 90, 100, 100).v_fov == pytest.approx(90)
    assert View(0, 0, 90, 1080, 1920).v_fov == pytest.approx(121.28, abs=0.01)
    assert View(10, -5, 90, 640, 360).v360() == "v360=e:flat:yaw=10:pitch=-5:h_fov=90:v_fov=58.7155:w=640:h=360"


def test_equirect_angles_roundtrip():
    assert equirect_to_angles(1440, 240, 1920, 960) == (90.0, 45.0)
    assert angles_to_equirect(-90, -45, 1920, 960) == (480.0, 720.0)


@pytest.mark.parametrize("view", [View(30, -20, 90, 640, 360), View(-170, 35, 100, 640, 640), View(0, 0, 60, 1080, 1920)])
def test_flat_angles_roundtrip(view: View):
    for du, dv in [(0.5, 0.5), (0.1, 0.9), (0.95, 0.2)]:
        u, v = du * view.width, dv * view.height
        yaw, pitch = flat_to_angles(view, u, v)
        assert angles_to_flat(view, yaw, pitch) == pytest.approx((u, v), abs=1e-6)


def test_view_centre_and_behind():
    view = View(30, -20, 90, 640, 360)
    assert flat_to_angles(view, 320, 180) == pytest.approx((30, -20))
    assert angles_to_flat(view, -150, 20) is None


def test_parse_size():
    assert parse_size("1080x1920") == (1080, 1920)
    with pytest.raises(ValueError):
        parse_size("big")


@needs_ffmpeg
@pytest.mark.parametrize(("yaw", "pitch", "vy", "vp"), [(50, 20, 30, 10), (-120, -30, -100, -15), (170, 5, -170, 0)])
def test_projection_matches_ffmpeg(yaw, pitch, vy, vp):
    """A 4 px dot drawn at (yaw, pitch) lands where angles_to_flat predicts in ffmpeg's flat view."""
    w, h = 1440, 720
    x, y = angles_to_equirect(yaw, pitch, w, h)
    src = f"color=c=black:s={w}x{h}:d=1,drawbox=x={int(x) - 2}:y={int(y) - 2}:w=4:h=4:c=white:t=fill"
    view = View(vy, vp, 90, 640, 360)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", src, "-frames:v", "1",
                          "-vf", view.v360() + ",format=gray", "-f", "rawvideo", "-"], capture_output=True, check=True)
    img = np.frombuffer(raw.stdout, np.uint8).reshape(360, 640).astype(float)
    ys, xs = np.nonzero(img > 60)
    wts = img[ys, xs]
    centre = ((xs * wts).sum() / wts.sum() + 0.5, (ys * wts).sum() / wts.sum() + 0.5)
    assert flat_to_angles(view, *centre) == pytest.approx((yaw, pitch), abs=0.5)
```

- [ ] **Step 3: Run them to verify they fail**

Run: `uv run pytest tests/test_views.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.views'`

- [ ] **Step 4: Implement `editz/views.py`**

Create `editz/views.py`:

```python
"""Flat (rectilinear) views of an equirectangular frame, in ffmpeg v360's conventions.

Checked against ffmpeg 9.0.1 `v360=e:flat`: yaw 0 is the centre column of the equirect and +yaw
looks right (towards larger x); pitch 0 is the horizon and +pitch looks up. `fov` is always the
HORIZONTAL field of view in degrees; the vertical one follows from the output aspect ratio.
"""
import math
from dataclasses import dataclass
from pathlib import Path

from editz.ff import ffmpeg


def wrap_yaw(yaw: float) -> float:
    """Wrap to (-180, 180]."""
    w = (yaw + 180.0) % 360.0 - 180.0
    return 180.0 if w == -180.0 else w


@dataclass(frozen=True)
class View:
    yaw: float
    pitch: float
    fov: float
    width: int
    height: int

    @property
    def v_fov(self) -> float:
        half = math.tan(math.radians(self.fov) / 2) * self.height / self.width
        return math.degrees(2 * math.atan(half))

    def v360(self) -> str:
        return (f"v360=e:flat:yaw={self.yaw:g}:pitch={self.pitch:g}:h_fov={self.fov:g}:"
                f"v_fov={self.v_fov:.4f}:w={self.width}:h={self.height}")


def equirect_to_angles(x: float, y: float, width: int, height: int) -> tuple[float, float]:
    """Pixel position (x right, y down) in a width x height equirect -> (yaw, pitch) degrees."""
    return wrap_yaw((x / width - 0.5) * 360.0), (0.5 - y / height) * 180.0


def angles_to_equirect(yaw: float, pitch: float, width: int, height: int) -> tuple[float, float]:
    return (wrap_yaw(yaw) / 360.0 + 0.5) * width, (0.5 - pitch / 180.0) * height


def flat_to_angles(view: View, u: float, v: float) -> tuple[float, float]:
    """Pixel position (u right, v down) inside a rendered view -> (yaw, pitch) degrees on the sphere."""
    x = (2 * u / view.width - 1) * math.tan(math.radians(view.fov) / 2)
    y = (1 - 2 * v / view.height) * math.tan(math.radians(view.v_fov) / 2)
    z = 1.0
    p, w = math.radians(view.pitch), math.radians(view.yaw)
    y, z = y * math.cos(p) + z * math.sin(p), -y * math.sin(p) + z * math.cos(p)
    x, z = x * math.cos(w) + z * math.sin(w), -x * math.sin(w) + z * math.cos(w)
    return wrap_yaw(math.degrees(math.atan2(x, z))), math.degrees(math.atan2(y, math.hypot(x, z)))


def angles_to_flat(view: View, yaw: float, pitch: float) -> tuple[float, float] | None:
    """(yaw, pitch) -> pixel position inside the view, or None when the point is behind the camera."""
    a, b = math.radians(yaw), math.radians(pitch)
    x, y, z = math.cos(b) * math.sin(a), math.sin(b), math.cos(b) * math.cos(a)
    p, w = math.radians(view.pitch), math.radians(view.yaw)
    x, z = x * math.cos(w) - z * math.sin(w), x * math.sin(w) + z * math.cos(w)
    y, z = y * math.cos(p) - z * math.sin(p), y * math.sin(p) + z * math.cos(p)
    if z <= 1e-9:
        return None
    u = (x / z / math.tan(math.radians(view.fov) / 2) + 1) * view.width / 2
    v = (1 - y / z / math.tan(math.radians(view.v_fov) / 2)) * view.height / 2
    return u, v


def parse_size(text: str) -> tuple[int, int]:
    """'1080x1920' -> (1080, 1920)."""
    try:
        w, h = (int(p) for p in text.lower().split("x"))
    except ValueError as e:
        raise ValueError(f"size must look like 1080x1920, got {text!r}") from e
    if w < 16 or h < 16:
        raise ValueError(f"size too small: {text!r}")
    return w, h


def view_cmd(proxy: Path, t: float, view: View, out: Path) -> list[str]:
    """ffmpeg argv rendering one flat view of the proxy at time t to an image file."""
    return ffmpeg("-ss", f"{t:.3f}", "-i", str(proxy), "-frames:v", "1", "-vf", view.v360(), str(out))
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_views.py -q`
Expected: PASS (`11 passed`)

- [ ] **Step 6: Commit**

```bash
git add editz/views.py tests/test_views.py
git commit -m "feat: flat-view geometry matching ffmpeg v360"
```

---

### Task 4: Proxy stage

**Files:**
- Create: `editz/proxy.py`
- Test: `tests/test_proxy.py`

- [ ] **Step 1: Decisions**

- **LRV present:** one ffmpeg pass, `v360=input=dfisheye:output=e:ih_fov=F:iv_fov=F:yaw=Y:w=1920:h=960` (layouts as in Assumption 1), libx264 `veryfast` CRF 23, a keyframe every second (`-g fps`) so `-ss` seeks are cheap for `preview-view` and keyframes, no audio, `+faststart`. Progress comes from `-progress pipe:1` (`out_time_us=`). Output is written to `<id>.part.mp4` and renamed, so a killed run never leaves a proxy that looks finished.
- **No LRV:** Plan 2a's `ins-stitch-frames` can only write image sequences. Two ways to get a video: (a) extend the shim with an `output_video` job field (`VideoStitcher::SetOutputPath(*.mp4)` instead of `SetExportFrameSequence`), or (b) stitch frames and encode them on the Mac. This plan takes **(b)**: no C++ change, no image rebuild, it reuses 2a's validated job schema and progress/error handling, and it is fully testable here with a fake shim. Its cost is temporary disk (≈ 0.3 MB per 1920×960 JPG), which `[proxy] sdk_fps = 10` bounds by stitching every n-th frame (n = round(fps / 10), 3 for 29.97 fps): ≈ 0.9 GB for 5 minutes, deleted after encoding. The stitch is TEMPLATE (the cheapest), FlowState and denoise off. SDK frame names are unknown (2a Assumption 2), so frames are naturally sorted (`f9` < `f10`) and renamed to `seq%06d.jpg` before encoding at `fps / n`. (a) stays a later optimisation if this turns out slow on real clips.
- Photos (`.insp`) get no proxy; they are reported and skipped. Existing proxies are skipped unless `--force`.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_proxy.py`:

```python
import json
import subprocess
from pathlib import Path

import numpy as np
import pytest
from media import SID, dual_fisheye, equirect_clip, needs_ffmpeg, new_project, write_probe

from editz.config import Config, ProxyConfig
from editz.ff import gray_frame
from editz.ffprobe import probe_file
from editz.fsutil import read_json
from editz.proxy import (
    ProxyError, detect_layout, load_meta, lrv_filter, natural_key, proxy_path, run_proxy, sdk_ranges,
)

CFG = Config(proxy=ProxyConfig(width=480))


def _streams(*sizes):
    return [{"codec_type": "video", "width": w, "height": h} for w, h in sizes]


def no_corners():
    raise AssertionError("corner test not expected")


def test_detect_layout():
    assert detect_layout(_streams((1440, 1440), (1440, 1440)), no_corners) == "two_streams"
    assert detect_layout(_streams((736, 1472)), no_corners) == "dfisheye_tb"
    assert detect_layout(_streams((1472, 736)), lambda: (3.0, 120.0)) == "dfisheye"
    assert detect_layout(_streams((1472, 736)), lambda: (90.0, 120.0)) == "equirect"
    assert detect_layout(_streams((1472, 736)), lambda: (3.0, 5.0)) == "equirect"  # all dark: not fisheye
    with pytest.raises(ProxyError, match="lrv_layout"):
        detect_layout(_streams((1440, 1440)), no_corners)


def test_lrv_filter():
    cfg = ProxyConfig(width=1920, fisheye_fov=200, lrv_yaw=90, lrv_v360_extra="ih_flip=1")
    assert lrv_filter("dfisheye", cfg) == (
        "[0:v:0]v360=input=dfisheye:output=e:ih_fov=200:iv_fov=200:yaw=90:w=1920:h=960:ih_flip=1,format=yuv420p[out]")
    assert lrv_filter("equirect", cfg) == "[0:v:0]scale=1920:960,format=yuv420p[out]"
    assert lrv_filter("two_streams", cfg).startswith("[0:v:0][0:v:1]hstack,v360=input=dfisheye")
    assert "vstack" not in lrv_filter("dfisheye_tb", cfg) and "[t][u]hstack" in lrv_filter("dfisheye_tb", cfg)


def test_sdk_ranges_and_natural_sort():
    assert sdk_ranges(10, 1) == [(0, 10)]
    assert sdk_ranges(7, 3) == [(0, 1), (3, 4), (6, 7)]
    assert sorted(["f10.jpg", "f9.jpg", "f100.jpg"], key=natural_key) == ["f9.jpg", "f10.jpg", "f100.jpg"]


def _band_diff(a: Path, b: Path, t: float) -> float:
    """Mean absolute luma difference over the horizon band (pitch +-45), where fisheye seams matter least."""
    fa, fb = gray_frame(a, t, 240, 120), gray_frame(b, t, 240, 120)
    return float(np.abs(fa[30:90] - fb[30:90]).mean())


@needs_ffmpeg
def test_lrv_dual_fisheye_proxy_matches_source(tmp_path: Path):
    src = equirect_clip(tmp_path / "eq.mp4")
    project = new_project(tmp_path, lrv=dual_fisheye(src, tmp_path / "lrv.mp4"))
    progress = []
    made, photos = run_proxy(project, CFG, on_progress=lambda sid, pct: progress.append(pct))
    (meta,) = made
    assert (meta.via, meta.layout, meta.width, meta.height, meta.fps) == ("lrv", "dfisheye", 480, 240, 10.0)
    assert meta.duration_s == pytest.approx(12.0, abs=0.05)
    info = probe_file(proxy_path(project, SID))
    assert (info.width, info.height, info.nb_frames) == (480, 240, 120)
    assert progress and progress[-1] >= 90
    assert _band_diff(src, proxy_path(project, SID), 6.0) < 5.0
    assert load_meta(project, SID) == meta
    assert photos == []


@needs_ffmpeg
def test_lrv_already_equirect_is_detected(tmp_path: Path):
    project = new_project(tmp_path, lrv=equirect_clip(tmp_path / "eq.mp4"))
    (meta,), _ = run_proxy(project, CFG)
    assert meta.layout == "equirect"


@needs_ffmpeg
def test_lrv_layout_override(tmp_path: Path):
    project = new_project(tmp_path, lrv=equirect_clip(tmp_path / "eq.mp4"))
    cfg = Config(proxy=ProxyConfig(width=480, lrv_layout="dfisheye"))
    (meta,), _ = run_proxy(project, cfg)
    assert meta.layout == "dfisheye"


@needs_ffmpeg
def test_existing_proxy_skipped_unless_forced(tmp_path: Path):
    project = new_project(tmp_path, lrv=equirect_clip(tmp_path / "eq.mp4"))
    run_proxy(project, CFG)
    assert run_proxy(project, CFG)[0] == []
    assert len(run_proxy(project, CFG, force=True)[0]) == 1


class FakeSdk:
    """Pretends to be ins-stitch-frames: writes one JPG per selected frame, named f<idx>.jpg (unpadded)."""

    def __init__(self, project, src: Path, ok: bool = True):
        self.project, self.src, self.ok = project, src, ok
        self.jobs: list[dict] = []

    def __call__(self, cmd, on_line):
        host = lambda g: self.project.root / Path(g).relative_to("/project")  # noqa: E731
        job = read_json(host(cmd[-1]))
        self.jobs.append(job)
        if not self.ok:
            on_line(json.dumps({"ok": False, "error": "E_CREATE_OFFSCREEN", "message": "no GL"}))
            return 1
        out = host(job["output_dir"])
        frames = [i for start, end in job["frame_ranges"] for i in range(start, end)]
        expr = "+".join(f"eq(n,{i})" for i in frames)
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(self.src), "-vf", f"select='{expr}'", "-fps_mode", "passthrough",
                        "-start_number", "0", str(out / "tmp%d.jpg")], check=True)
        for k, i in enumerate(frames):
            (out / f"tmp{k}.jpg").rename(out / f"f{i}.jpg")
        on_line('[1/6] chatter')
        on_line(json.dumps({"progress": 100}))
        on_line(json.dumps({"ok": True, "frames": len(frames), "features": {}, "seconds": 1.0}))
        return 0


@needs_ffmpeg
def test_sdk_proxy_without_lrv(tmp_path: Path):
    src = equirect_clip(tmp_path / "eq.mp4")
    project = new_project(tmp_path)
    write_probe(project, fps=10.0, duration_s=12.0)
    fake = FakeSdk(project, src)
    cfg = Config(proxy=ProxyConfig(width=480, sdk_fps=5.0))
    (meta,), _ = run_proxy(project, cfg, stream=fake)
    (job,) = fake.jobs
    assert job["stitch_type"] == "template" and job["output_size"] == [480, 240]
    assert job["flowstate"] is False and job["frame_ranges"][:2] == [[0, 1], [2, 3]] and len(job["frame_ranges"]) == 60
    assert (meta.via, meta.stride, meta.fps, meta.duration_s) == ("sdk", 2, 5.0, 12.0)
    info = probe_file(proxy_path(project, SID))
    assert (info.nb_frames, info.width) == (60, 480)
    assert info.duration_s == pytest.approx(12.0, abs=0.05)
    assert _band_diff(src, proxy_path(project, SID), 6.0) < 3.0
    assert not (project.root / "proxy" / ".work" / SID).exists()


def test_sdk_proxy_needs_probe(tmp_path: Path):
    project = new_project(tmp_path)
    with pytest.raises(ProxyError, match="editz probe"):
        run_proxy(project, CFG, stream=lambda c, f: 0)


def test_sdk_failure_reported(tmp_path: Path):
    project = new_project(tmp_path)
    write_probe(project)
    with pytest.raises(ProxyError, match="E_CREATE_OFFSCREEN: no GL"):
        run_proxy(project, CFG, stream=FakeSdk(project, tmp_path / "unused.mp4", ok=False))
    assert not proxy_path(project, SID).exists()


def test_photos_are_skipped(tmp_path: Path):
    project = new_project(tmp_path, "IMG_20250709_164528_00_005.insp")
    assert run_proxy(project, CFG) == ([], ["IMG_20250709_164528_005"])


def test_load_meta_missing(tmp_path: Path):
    project = new_project(tmp_path)
    with pytest.raises(ProxyError, match="editz proxy trip"):
        load_meta(project, SID)
```

- [ ] **Step 3: Run them to verify they fail**

Run: `uv run pytest tests/test_proxy.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.proxy'`

- [ ] **Step 4: Implement `editz/proxy.py`**

Create `editz/proxy.py`:

```python
"""editz proxy: one 2:1 equirect proxy per video source -> proxy/<id>.mp4 + proxy/<id>.json.

With an LRV, ffmpeg re-projects it (v360 dual-fisheye -> equirect) on the Mac. Without one, the SDK
stitches the whole clip at proxy size with TEMPLATE (the cheapest stitch) through ins-stitch-frames,
sampling every n-th frame, and ffmpeg encodes the frames. Either way proxy time t == source time t.
"""
import os
import re
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from editz.config import Config, ProxyConfig
from editz.ff import BytesRunner, FFmpegError, ffmpeg, gray_frame, run_bytes, run_ffmpeg, video_streams
from editz.ffprobe import probe_file
from editz.fsutil import read_json, write_json
from editz.probe import SourceProbe, load_probe
from editz.proc import run_capture, run_streaming
from editz.project import Project, Source
from editz.runtime import build_run_cmd
from editz.sdkrun import CaptureRunner, explain_exit, json_lines, layout_for
from editz.stitch import StitchError, StitchParams, build_shim_job, require_probe

Layout = Literal["dfisheye", "dfisheye_tb", "two_streams", "equirect"]
Streamer = Callable[[list[str], Callable[[str], None]], int]
Progress = Callable[[str, int], None]

BLACK = 24.0  # mean luma (0-255) below which a corner counts as outside the fisheye circles


class ProxyError(Exception):
    pass


class ProxyMeta(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str
    via: Literal["lrv", "sdk"]
    layout: Layout | None = None  # LRV layout used (None for SDK proxies)
    width: int
    height: int
    fps: float
    duration_s: float
    stride: int = 1  # SDK proxies: every stride-th source frame


def proxy_path(project: Project, source_id: str) -> Path:
    return project.root / "proxy" / f"{source_id}.mp4"


def meta_path(project: Project, source_id: str) -> Path:
    return project.root / "proxy" / f"{source_id}.json"


def load_meta(project: Project, source_id: str) -> ProxyMeta:
    path = meta_path(project, source_id)
    if not path.exists() or not proxy_path(project, source_id).exists():
        raise ProxyError(f"no proxy for {source_id}; run `editz proxy {project.name}` first")
    return ProxyMeta.model_validate(read_json(path))


def corner_stats(path: Path, t: float, run: BytesRunner = run_bytes) -> tuple[float, float]:
    """(brightest corner patch, mean of the two circle centres) of a 64x32 grey frame."""
    g = gray_frame(path, t, 64, 32, run)
    patches = [g[0:3, 0:4], g[0:3, 60:64], g[29:32, 0:4], g[29:32, 60:64], g[0:3, 30:34], g[29:32, 30:34]]
    inner = (g[12:20, 12:20].mean() + g[12:20, 44:52].mean()) / 2
    return max(float(p.mean()) for p in patches), float(inner)


def detect_layout(streams: list[dict], corners: Callable[[], tuple[float, float]]) -> Layout:
    """Guess the LRV layout from stream count, aspect ratio and (for 2:1) black fisheye corners."""
    if not streams:
        raise ProxyError("LRV has no video stream")
    w, h = int(streams[0]["width"]), int(streams[0]["height"])
    if len(streams) >= 2 and (int(streams[1]["width"]), int(streams[1]["height"])) == (w, h):
        return "two_streams"
    ratio = w / h
    if abs(ratio - 2.0) < 0.05:
        corner, inner = corners()
        return "dfisheye" if corner < BLACK and inner > corner + 8 else "equirect"
    if abs(ratio - 0.5) < 0.05:
        return "dfisheye_tb"
    raise ProxyError(f"cannot tell the LRV layout ({w}x{h}, {len(streams)} video stream(s)); "
                     "set [proxy] lrv_layout in config.toml")


def lrv_filter(layout: Layout, cfg: ProxyConfig) -> str:
    w, h = cfg.width, cfg.width // 2
    v360 = (f"v360=input=dfisheye:output=e:ih_fov={cfg.fisheye_fov:g}:iv_fov={cfg.fisheye_fov:g}:"
            f"yaw={cfg.lrv_yaw:g}:w={w}:h={h}")
    if cfg.lrv_v360_extra:
        v360 += ":" + cfg.lrv_v360_extra
    chains = {
        "equirect": f"[0:v:0]scale={w}:{h}",
        "dfisheye": f"[0:v:0]{v360}",
        "dfisheye_tb": f"[0:v:0]split[a][b];[a]crop=iw:ih/2:0:0[t];[b]crop=iw:ih/2:0:ih/2[u];[t][u]hstack,{v360}",
        "two_streams": f"[0:v:0][0:v:1]hstack,{v360}",
    }
    return chains[layout] + ",format=yuv420p[out]"


def _encode_args(cfg: ProxyConfig, fps: float, out: Path) -> list[str]:
    return ["-an", "-c:v", "libx264", "-preset", cfg.preset, "-crf", str(cfg.crf), "-g", str(max(1, round(fps))),
            "-movflags", "+faststart", "-f", "mp4", str(out)]


def lrv_proxy_cmd(lrv: Path, out: Path, layout: Layout, cfg: ProxyConfig, fps: float) -> list[str]:
    return ffmpeg("-i", str(lrv), "-filter_complex", lrv_filter(layout, cfg), "-map", "[out]",
                  "-progress", "pipe:1", "-nostats", *_encode_args(cfg, fps, out))


def progress_seconds(line: str) -> float | None:
    """Seconds encoded so far from an ffmpeg `-progress` line (out_time_us=...)."""
    if line.startswith("out_time_us="):
        try:
            return int(line.split("=", 1)[1]) / 1e6
        except ValueError:
            return None
    return None


def make_lrv_proxy(
    project: Project, source: Source, cfg: ProxyConfig,
    stream: Streamer = run_streaming, capture: CaptureRunner = run_capture, frames: BytesRunner = run_bytes,
    on_progress: Progress = lambda sid, pct: None,
) -> ProxyMeta:
    lrv = project.host_path(source.lrv)
    try:
        info = probe_file(lrv, capture)
        streams = video_streams(lrv, capture)
    except (ValueError, FFmpegError) as e:
        raise ProxyError(f"{source.id}: cannot read {source.lrv}: {e}") from e
    if not info.fps or not info.duration_s:
        raise ProxyError(f"{source.id}: {source.lrv} reports no frame rate or duration")
    fps, duration = info.fps, info.duration_s
    layout: Layout = cfg.lrv_layout if cfg.lrv_layout != "auto" else detect_layout(
        streams, lambda: corner_stats(lrv, min(1.0, duration / 2), frames))
    out = proxy_path(project, source.id)
    part = out.with_suffix(".part.mp4")
    out.parent.mkdir(parents=True, exist_ok=True)

    def on_line(line: str) -> None:
        done = progress_seconds(line)
        if done is not None and duration > 0:
            on_progress(source.id, min(100, int(100 * done / duration)))

    code = stream(lrv_proxy_cmd(lrv, part, layout, cfg, fps), on_line)
    if code != 0:
        part.unlink(missing_ok=True)
        raise ProxyError(f"{source.id}: ffmpeg failed on {source.lrv} ({explain_exit(code)})")
    os.replace(part, out)
    on_progress(source.id, 100)
    return ProxyMeta(source=source.id, via="lrv", layout=layout, width=cfg.width, height=cfg.width // 2,
                     fps=fps, duration_s=duration)


def sdk_ranges(frame_count: int, stride: int) -> list[tuple[int, int]]:
    """Frame ranges selecting every stride-th frame (one range when stride is 1)."""
    if stride == 1:
        return [(0, frame_count)]
    return [(i, i + 1) for i in range(0, frame_count, stride)]


def natural_key(name: str) -> list:
    """'f10.jpg' sorts after 'f9.jpg' (the SDK's sequence names are not known in advance)."""
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", name)]


def make_sdk_proxy(
    project: Project, source: Source, cfg: Config, probe: SourceProbe,
    stream: Streamer = run_streaming, capture: CaptureRunner = run_capture,
    on_progress: Progress = lambda sid, pct: None,
) -> ProxyMeta:
    stride = max(1, round(probe.fps / cfg.proxy.sdk_fps))
    ranges = sdk_ranges(probe.frame_count, stride)
    expected = sum(end - start for start, end in ranges)
    work = project.root / "proxy" / ".work" / source.id
    shutil.rmtree(work, ignore_errors=True)
    frames_dir = work / "frames"
    frames_dir.mkdir(parents=True)
    layout = layout_for(project, [source])
    params = StitchParams(stitch_type="template", output_width=cfg.proxy.width, output_height=cfg.proxy.width // 2,
                          flowstate=False, denoise=False)
    shim_job = build_shim_job(params, [layout.guest(project.host_path(n)) for n in source.files],
                              layout.project_guest(project, frames_dir), ranges[0])
    shim_job = shim_job.model_copy(update={"frame_ranges": ranges})
    write_json(work / "shim-job.json", shim_job.model_dump(mode="json"))
    final: dict = {}

    def on_line(line: str) -> None:
        for obj in json_lines(line):
            if "progress" in obj:
                on_progress(source.id, int(obj["progress"]))
            if "ok" in obj:
                final.clear()
                final.update(obj)

    args = ["ins-stitch-frames", "--job", layout.project_guest(project, work / "shim-job.json")]
    code = stream(build_run_cmd(cfg.sdk, args, layout.mounts), on_line)
    if code != 0 or not final.get("ok"):
        detail = f"{final.get('error')}: {final.get('message')}" if final else explain_exit(code)
        raise ProxyError(f"{source.id}: SDK proxy stitch failed: {detail}")
    names = sorted((p.name for p in frames_dir.iterdir() if p.suffix.lower() == ".jpg"), key=natural_key)
    if len(names) != expected:
        raise ProxyError(f"{source.id}: expected {expected} frames from the SDK, found {len(names)}")
    for i, name in enumerate(names):
        os.replace(frames_dir / name, frames_dir / f"seq{i:06d}.jpg")
    fps = probe.fps / stride
    out = proxy_path(project, source.id)
    part = out.with_suffix(".part.mp4")
    try:
        run_ffmpeg(ffmpeg("-framerate", f"{fps:.6f}", "-i", str(frames_dir / "seq%06d.jpg"),
                          "-vf", "format=yuv420p", *_encode_args(cfg.proxy, fps, part)), capture)
    except FFmpegError as e:
        part.unlink(missing_ok=True)
        raise ProxyError(f"{source.id}: encoding the SDK frames failed: {e}") from e
    os.replace(part, out)
    shutil.rmtree(work)
    on_progress(source.id, 100)
    return ProxyMeta(source=source.id, via="sdk", width=cfg.proxy.width, height=cfg.proxy.width // 2,
                     fps=round(fps, 6), duration_s=round(len(names) / fps, 6), stride=stride)


def run_proxy(
    project: Project, cfg: Config, force: bool = False,
    stream: Streamer = run_streaming, capture: CaptureRunner = run_capture, frames: BytesRunner = run_bytes,
    on_progress: Progress = lambda sid, pct: None,
) -> tuple[list[ProxyMeta], list[str]]:
    """Make missing proxies (all with force). Returns (proxies made now, source ids skipped as photos)."""
    made: list[ProxyMeta] = []
    photos: list[str] = []
    probe = None
    for source in project.manifest.sources:
        if source.kind == "photo":
            photos.append(source.id)
            continue
        if not force and meta_path(project, source.id).exists() and proxy_path(project, source.id).exists():
            continue
        if source.lrv:
            meta = make_lrv_proxy(project, source, cfg.proxy, stream, capture, frames, on_progress)
        else:
            probe = probe or load_probe(project)
            try:
                sp = require_probe(probe, source)
            except StitchError as e:
                raise ProxyError(str(e)) from e
            meta = make_sdk_proxy(project, source, cfg, sp, stream, capture, on_progress)
        write_json(meta_path(project, source.id), meta.model_dump(mode="json"))
        made.append(meta)
    return made, photos
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_proxy.py -q`
Expected: PASS (`12 passed`)

- [ ] **Step 6: Commit**

```bash
git add editz/proxy.py tests/test_proxy.py
git commit -m "feat: equirect proxies from LRV (v360) or SDK TEMPLATE frames"
```

---

### Task 5: `editz proxy` and `editz preview-view`

**Files:**
- Create: `editz/preview.py`
- Modify: `tests/media.py`
- Modify: `editz/cli.py`
- Test: `tests/test_preview.py`
- Test: `tests/test_cli_proxy.py`

- [ ] **Step 1: Give the test media a way to install a proxy**

In `tests/media.py`, replace:

```python
- new_project: a project with placeholder .insv files.
```

with:

```python
- new_project / install_proxy: a project with placeholder .insv files, and a clip installed as a proxy.
```

Then replace:

```python
from editz.cli import app
from editz.fsutil import write_json
from editz.probe import SourceProbe, load_probe
from editz.project import Project, create_project
from editz.telemetry import SCHEMAS
```

with:

```python
from editz.cli import app
from editz.ffprobe import probe_file
from editz.fsutil import write_json
from editz.probe import SourceProbe, load_probe
from editz.project import Project, create_project
from editz.proxy import ProxyMeta, meta_path, proxy_path
from editz.telemetry import SCHEMAS
```

Append to the end of `tests/media.py`:

```python


def install_proxy(project: Project, sid: str, clip: Path) -> None:
    """Use an equirect clip as the source's proxy, as if `editz proxy` had made it from an LRV."""
    info = probe_file(clip)
    proxy_path(project, sid).parent.mkdir(parents=True, exist_ok=True)
    proxy_path(project, sid).write_bytes(clip.read_bytes())
    write_json(meta_path(project, sid), ProxyMeta(source=sid, via="lrv", layout="equirect", width=info.width,
                                                  height=info.height, fps=info.fps,
                                                  duration_s=round(info.duration_s, 3)).model_dump(mode="json"))
```

- [ ] **Step 2: Write the failing preview tests**

Create `tests/test_preview.py`:

```python
from pathlib import Path

import pytest
from media import SID, install_proxy, moving_box_clip, needs_ffmpeg, new_project

from editz.ff import gray_frame
from editz.preview import PreviewError, render_preview
from editz.views import View


def _boxed_project(tmp_path: Path):
    project = new_project(tmp_path)
    install_proxy(project, SID, moving_box_clip(tmp_path / "box.mp4"))
    return project


@needs_ffmpeg
def test_render_preview_seeks_and_turns(tmp_path: Path):
    project = _boxed_project(tmp_path)
    at_start = render_preview(project, SID, 0.0, View(-30, 0, 40, 160, 90))
    assert at_start == project.root / "previews" / f"{SID}_t0.00_y-30_p0_f40_160x90.png"
    assert gray_frame(at_start, 0, 160, 90)[45, 80] > 200  # box at yaw -30 at t=0
    mid = render_preview(project, SID, 2.0, View(0, 0, 40, 160, 90), out=tmp_path / "mid.png")
    assert gray_frame(mid, 0, 160, 90)[45, 80] > 200  # box reaches yaw 0 at t=2
    behind = render_preview(project, SID, 2.0, View(180, 0, 40, 160, 90), out=tmp_path / "behind.png")
    assert gray_frame(behind, 0, 160, 90).max() < 40


@needs_ffmpeg
def test_render_preview_rejects_time_outside_clip(tmp_path: Path):
    project = _boxed_project(tmp_path)
    with pytest.raises(PreviewError, match="outside"):
        render_preview(project, SID, 4.5, View(0, 0, 90, 64, 64))
```

- [ ] **Step 3: Run them to verify they fail**

Run: `uv run pytest tests/test_preview.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.preview'`

- [ ] **Step 4: Implement `editz/preview.py`**

Create `editz/preview.py`:

```python
"""editz preview-view: one flat view of a source's proxy at time t -> PNG (an agent tool)."""
from pathlib import Path

from editz.ff import run_ffmpeg
from editz.proc import run_capture
from editz.project import Project
from editz.proxy import load_meta, proxy_path
from editz.sdkrun import CaptureRunner
from editz.views import View, view_cmd


class PreviewError(Exception):
    pass


def default_out(project: Project, source_id: str, t: float, view: View) -> Path:
    name = f"{source_id}_t{t:.2f}_y{view.yaw:g}_p{view.pitch:g}_f{view.fov:g}_{view.width}x{view.height}.png"
    return project.root / "previews" / name


def render_preview(
    project: Project, source_id: str, t: float, view: View, out: Path | None = None, run: CaptureRunner = run_capture
) -> Path:
    meta = load_meta(project, source_id)
    if not 0 <= t < meta.duration_s:
        raise PreviewError(f"t={t:g}s is outside {source_id} (0-{meta.duration_s:g}s)")
    out = out or default_out(project, source_id, t, view)
    out.parent.mkdir(parents=True, exist_ok=True)
    run_ffmpeg(view_cmd(proxy_path(project, source_id), t, view, out), run)
    return out
```

- [ ] **Step 5: Run the preview tests**

Run: `uv run pytest tests/test_preview.py -q`
Expected: PASS (`2 passed`)

- [ ] **Step 6: Write the failing CLI tests**

Create `tests/test_cli_proxy.py`:

```python
from pathlib import Path

from media import SID, cli_new
from typer.testing import CliRunner

import editz.cli as cli
from editz.cli import app
from editz.proxy import ProxyError, ProxyMeta
from editz.status import read_status

runner = CliRunner()


def test_proxy_prints_and_records_ok(tmp_path: Path, monkeypatch):
    root = cli_new(tmp_path)
    meta = ProxyMeta(source=SID, via="lrv", layout="dfisheye", width=1920, height=960, fps=29.97, duration_s=12.5)
    monkeypatch.setattr(cli, "run_proxy", lambda project, cfg, force, on_progress: ([meta], []))
    result = runner.invoke(app, ["proxy", "trip"])
    assert result.exit_code == 0, result.output
    assert f"{SID}: 1920x960 29.97 fps 12.5 s (LRV dfisheye)" in result.output
    assert read_status(root, "proxy").status == "ok"


def test_proxy_up_to_date_is_skipped(tmp_path: Path, monkeypatch):
    root = cli_new(tmp_path)
    monkeypatch.setattr(cli, "run_proxy", lambda project, cfg, force, on_progress: ([], []))
    result = runner.invoke(app, ["proxy", "trip"])
    assert result.exit_code == 0 and "proxies up to date" in result.output
    assert read_status(root, "proxy").status == "skipped"


def test_proxy_failure_exits_1(tmp_path: Path, monkeypatch):
    root = cli_new(tmp_path)

    def boom(project, cfg, force, on_progress):
        raise ProxyError("no GL")

    monkeypatch.setattr(cli, "run_proxy", boom)
    result = runner.invoke(app, ["proxy", "trip"])
    assert result.exit_code == 1 and "no GL" in result.output
    assert read_status(root, "proxy").status == "failed"


def test_preview_view_builds_view(tmp_path: Path, monkeypatch):
    cli_new(tmp_path)
    seen = {}

    def fake(project, sid, t, view, out):
        seen.update(sid=sid, t=t, view=view, out=out)
        return tmp_path / "x.png"

    monkeypatch.setattr(cli, "render_preview", fake)
    result = runner.invoke(app, ["preview-view", "trip", SID, "--t", "3.5", "--yaw", "190", "--pitch", "-10",
                                 "--fov", "80", "--size", "1080x1920"])
    assert result.exit_code == 0, result.output
    assert result.output.strip() == str(tmp_path / "x.png")
    v = seen["view"]
    assert (seen["sid"], seen["t"], v.yaw, v.pitch, v.fov, v.width, v.height) == (SID, 3.5, -170, -10, 80, 1080, 1920)


def test_preview_view_rejects_bad_size_and_source(tmp_path: Path):
    cli_new(tmp_path)
    assert "size must look like" in runner.invoke(app, ["preview-view", "trip", SID, "-t", "1", "--size", "big"]).output
    result = runner.invoke(app, ["preview-view", "trip", "nope", "-t", "1"])
    assert result.exit_code == 1 and "no source 'nope'" in result.output
```

- [ ] **Step 7: Run them to verify they fail**

Run: `uv run pytest tests/test_cli_proxy.py -q`
Expected: FAIL with `AttributeError: <module 'editz.cli' …> has no attribute 'run_proxy'`

- [ ] **Step 8: Wire the commands: imports**

In `editz/cli.py`, replace:

```python
import tomllib
from pathlib import Path
```

with:

```python
import tomllib
from collections.abc import Callable
from pathlib import Path
```

Then replace:

```python
from editz.doctor import run_checks
```

with:

```python
from editz.doctor import run_checks
from editz.ff import FFmpegError
```

Then replace:

```python
from editz.import_stitched import import_stitched
```

with:

```python
from editz.import_stitched import import_stitched
from editz.preview import PreviewError, render_preview
```

Then replace:

```python
from editz.project import AddReport, Project, ProjectError, add_sources, create_project, load_project
```

with:

```python
from editz.project import AddReport, Project, ProjectError, add_sources, create_project, load_project
from editz.proxy import ProxyError, run_proxy
```

Then replace:

```python
from editz.telemetry import TelemetryError, run_telemetry
```

with:

```python
from editz.telemetry import TelemetryError, run_telemetry
from editz.views import View, parse_size, wrap_yaw
```

- [ ] **Step 9: Wire the commands: `proxy` and `preview-view`**

Append to the end of `editz/cli.py`:

```python


def _progress(label: str) -> Callable[[str, int], None]:
    def show(item: str, pct: int) -> None:
        typer.echo(f"\r{label} {item}: {pct:3d}%", nl=pct >= 100, err=True)

    return show


@app.command()
def proxy(project_name: ProjectArg, force: ForceOpt = False) -> None:
    """Make a 2:1 equirect proxy per video source (LRV via ffmpeg, else an SDK stitch) -> proxy/<id>.mp4."""
    cfg, project = _project(project_name)
    try:
        with stage(project.root, "proxy") as run:
            made, photos = run_proxy(project, cfg, force=force, on_progress=_progress("proxy"))
            if not made:
                run.skip("every video source has a proxy")
    except (ProxyError, ProjectError, FFmpegError) as e:
        raise _fail(str(e)) from e
    for m in made:
        how = f"LRV {m.layout}" if m.via == "lrv" else f"SDK, every {m.stride} frame(s)"
        typer.echo(f"{m.source}: {m.width}x{m.height} {m.fps:g} fps {m.duration_s:g} s ({how})")
    for sid in photos:
        typer.echo(f"{sid}: photo, no proxy")
    if not made:
        typer.echo("proxies up to date")


@app.command("preview-view")
def preview_view(
    project_name: ProjectArg,
    source_id: Annotated[str, typer.Argument(help="Source id, as in project.json.")],
    t: Annotated[float, typer.Option("--t", "-t", min=0, help="Time in seconds.")],
    yaw: Annotated[float, typer.Option(help="Degrees; + looks right.")] = 0.0,
    pitch: Annotated[float, typer.Option(min=-90, max=90, help="Degrees; + looks up.")] = 0.0,
    fov: Annotated[float, typer.Option(min=1, max=179, help="Horizontal field of view, degrees.")] = 90.0,
    size: Annotated[str, typer.Option(help="WIDTHxHEIGHT of the PNG.")] = "1080x1920",
    out: Annotated[Path | None, typer.Option(help="Output PNG (default: previews/<id>_t.._y.._p.._f.._WxH.png).")] = None,
) -> None:
    """Render a flat view of a source's proxy at time t to a PNG and print its path (agent tool)."""
    _, project = _project(project_name)
    try:
        w, h = parse_size(size)
        project.source(source_id)
        path = render_preview(project, source_id, t, View(wrap_yaw(yaw), pitch, fov, w, h), out)
    except (ValueError, PreviewError, ProxyError, FFmpegError, ProjectError) as e:
        raise _fail(str(e)) from e
    typer.echo(str(path))
```

- [ ] **Step 10: Run the suite**

Run: `uv run pytest -q`
Expected: PASS (`209 passed, 4 skipped`)

- [ ] **Step 11: Commit**

```bash
git add editz/preview.py editz/cli.py tests/media.py tests/test_preview.py tests/test_cli_proxy.py
git commit -m "feat: editz proxy and editz preview-view"
```

---

### Task 6: Telemetry time base and sun elevation

**Files:**
- Create: `editz/timebase.py`
- Create: `editz/sun.py`
- Test: `tests/test_timebase_sun.py`

- [ ] **Step 1: Decisions**

- Plan 2a kept timestamps exactly as InsMetaDataSDK reports them, and the SDK header documents mixed units. `detect_unit` picks µs, ms or s by which makes the stream's span closest to the clip's duration (they are 1000× apart, so a pre-roll or a missing tail doesn't confuse it). See Assumption 2.
- `epoch_unit` recognises Unix epoch timestamps (2001–2096) in ms, s or µs; only then does GPS give a UTC time for the sun.
- `sun_elevation` uses the Astronomical Almanac's low-precision formulas (≈ 0.01°, no refraction), which is plenty for a golden-hour flag and avoids a dependency.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_timebase_sun.py`:

```python
from datetime import UTC, datetime

import numpy as np
import pytest

from editz.sun import sun_elevation
from editz.timebase import detect_unit, epoch_unit, to_seconds


def test_detect_unit_matches_duration():
    assert detect_unit(np.array([5_000_000, 5_000_000 + 12_000_000]), 12.0) == 1e-6  # microseconds
    assert detect_unit(np.array([100, 12_100]), 12.0) == 1e-3  # milliseconds
    assert detect_unit(np.array([3, 15]), 12.0) == 1.0  # seconds
    assert detect_unit(np.array([7]), 12.0) == 1e-6  # too few samples: default


def test_to_seconds_uses_origin_inside_stream():
    ts = np.array([4_000_000, 5_000_000, 17_000_000])
    assert to_seconds(ts, 12.0, origin=5_000_000).tolist() == [-1.0, 0.0, 12.0]
    assert to_seconds(ts, 12.0, origin=99).tolist() == [0.0, 1.0, 13.0]  # origin outside: first sample
    assert len(to_seconds(np.array([]), 12.0)) == 0


def test_epoch_unit():
    assert epoch_unit(np.array([1_792_000_000_000])) == 1e-3
    assert epoch_unit(np.array([1_792_000_000])) == 1.0
    assert epoch_unit(np.array([5_000_000])) is None


@pytest.mark.parametrize(("lat", "lon", "when", "expected"), [
    (27.7172, 85.3240, datetime(2026, 10, 12, 11, 45, tzinfo=UTC), 0.94),  # Kathmandu, sunset
    (27.7172, 85.3240, datetime(2026, 10, 12, 6, 15, tzinfo=UTC), 54.79),
    (51.5, -0.12, datetime(2026, 6, 21, 12, 0, tzinfo=UTC), 61.93),  # London, solstice noon
    (-33.87, 151.21, datetime(2026, 1, 5, 8, 30, tzinfo=UTC), 6.64),  # Sydney, evening
])
def test_sun_elevation_matches_astral(lat, lon, when, expected):
    assert sun_elevation(lat, lon, when) == pytest.approx(expected, abs=0.05)


def test_sun_elevation_needs_tz():
    with pytest.raises(ValueError):
        sun_elevation(0, 0, datetime(2026, 1, 1))
```

- [ ] **Step 3: Run them to verify they fail**

Run: `uv run pytest tests/test_timebase_sun.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.sun'`

- [ ] **Step 4: Implement `editz/timebase.py`**

Create `editz/timebase.py`:

```python
"""Telemetry timestamps -> seconds of video time.

Plan 2a stores InsMetaDataSDK timestamps exactly as reported, and the SDK documents mixed units. So
the unit of each stream is inferred: of microseconds, milliseconds and seconds, pick the one that
makes the stream's span closest to the clip's duration (they differ by 1000x, so this is robust).
Times are measured from summary.json's first_timestamp when it falls inside the stream, else from
the stream's first sample. GPS timestamps that look like Unix epoch time also give wall-clock UTC.
"""
import math

import numpy as np

UNITS = {"us": 1e-6, "ms": 1e-3, "s": 1.0}
EPOCH_RANGE = (1.0e9, 4.0e9)  # 2001-09-09 .. 2096-10-02 in seconds


def detect_unit(ts: np.ndarray, duration_s: float, default: str = "us") -> float:
    if len(ts) < 2 or duration_s <= 0:
        return UNITS[default]
    span = float(ts.max() - ts.min())
    if span <= 0:
        return UNITS[default]
    return min(UNITS.values(), key=lambda u: abs(math.log(span * u / duration_s)))


def to_seconds(ts: np.ndarray, duration_s: float, origin: int | None = None, default: str = "us") -> np.ndarray:
    ts = np.asarray(ts, dtype=np.float64)
    if len(ts) == 0:
        return ts
    unit = detect_unit(ts, duration_s, default)
    ref = origin if origin is not None and ts.min() <= origin <= ts.max() else ts.min()
    return (ts - ref) * unit


def epoch_unit(ts: np.ndarray) -> float | None:
    """The unit that turns these timestamps into plausible Unix epoch seconds, or None."""
    if len(ts) == 0:
        return None
    for unit in (1e-3, 1.0, 1e-6):
        if EPOCH_RANGE[0] <= float(ts[0]) * unit <= EPOCH_RANGE[1]:
            return unit
    return None
```

- [ ] **Step 5: Implement `editz/sun.py`**

Create `editz/sun.py`:

```python
"""Solar elevation (degrees above the horizon, no refraction) from latitude, longitude and UTC time.

The low-precision almanac formulas (Astronomical Almanac, about 0.01 degrees for 1950-2050): plenty
for a golden-hour flag. Checked against `astral` 3.2 at the values in tests/test_sun.py.
"""
import math
from datetime import UTC, datetime


def sun_elevation(lat: float, lon: float, when: datetime) -> float:
    if when.tzinfo is None:
        raise ValueError("when must be timezone-aware")
    jd = when.astimezone(UTC).timestamp() / 86400.0 + 2440587.5
    d = jd - 2451545.0
    g = math.radians((357.529 + 0.98560028 * d) % 360)
    q = (280.459 + 0.98564736 * d) % 360
    ecl_lon = math.radians(q + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g))
    eps = math.radians(23.439 - 0.00000036 * d)
    ra = math.atan2(math.cos(eps) * math.sin(ecl_lon), math.cos(ecl_lon))
    dec = math.asin(math.sin(eps) * math.sin(ecl_lon))
    gmst_deg = (280.46061837 + 360.98564736629 * d) % 360
    hour_angle = math.radians(gmst_deg + lon) - ra
    phi = math.radians(lat)
    sin_el = math.sin(phi) * math.sin(dec) + math.cos(phi) * math.cos(dec) * math.cos(hour_angle)
    return math.degrees(math.asin(max(-1.0, min(1.0, sin_el))))
```

- [ ] **Step 6: Run the tests**

Run: `uv run pytest tests/test_timebase_sun.py -q`
Expected: PASS (`8 passed`)

- [ ] **Step 7: Commit**

```bash
git add editz/timebase.py editz/sun.py tests/test_timebase_sun.py
git commit -m "feat: telemetry time base and sun elevation"
```

---

### Task 7: Per-second signals

**Files:**
- Create: `editz/signals.py`
- Test: `tests/test_signals.py`

- [ ] **Step 1: Decisions**

Every signal is one value per second of the clip (bins `[k, k+1)`):
- **gyro energy** = RMS of |ω| (rad/s) in the second. `gyro_var` = variance of |ω| over the clip, for the content type.
- **GPS speed peak** = the fastest speed between consecutive fixes in the second (haversine distance / Δt; fixes at 0,0 and jumps above 100 m/s are dropped). Hemisphere letters sign the coordinates (`S`, `W` negative). `median_speed` is for the content type.
- **scene change** = the peak `scdet` score in the second, divided by `[candidates] scene_full` (25) and capped at 1.
- **look appeal** (0..1) = 0.4·exposure (mean luma near 45%) + 0.3·contrast (`YHIGH − YLOW` over 60% of range) + 0.3·colour (`SATAVG` / 64), averaged over the second. **warmth** = mean (V − U)/255 (positive = orange light) and **luma** feed the golden-hour fallback.
- The frame statistics come from one ffmpeg pass at `[candidates] analysis_fps` (5) over the horizon band (`crop=iw:ih/2:0:ih/4`, pitch ±45°, where the sky and the selfie stick matter least), downscaled to 256×64. They are cached in `analysis/<id>.frames.json`, keyed by the proxy's size, mtime and the fps, so re-scoring with new weights doesn't decode the proxy again.
- Anything a source lacks stays `None` (no telemetry, no GPS fix); Task 8 drops those signals instead of scoring them as zero.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_signals.py`:

```python
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from media import SID, equirect_clip, needs_ffmpeg, new_project, write_telemetry

from editz.signals import (
    appeal, frame_series, frame_stats, haversine_m, load_telemetry, n_seconds, parse_metadata, per_second,
)
from editz.telemetry import SCHEMAS


def test_per_second_reductions():
    t = np.array([0.1, 0.5, 1.2, 2.9, 3.5, -0.2])
    v = np.array([3.0, 4.0, 2.0, 5.0, 9.0, 100.0])
    assert per_second(t, v, 3, "max").tolist() == [4.0, 2.0, 5.0]
    assert per_second(t, v, 3, "mean").tolist() == [3.5, 2.0, 5.0]
    assert per_second(t, v, 3, "rms")[0] == pytest.approx(np.sqrt(12.5))
    assert per_second(np.array([]), np.array([]), 2, "rms").tolist() == [0.0, 0.0]
    assert (n_seconds(12.0), n_seconds(12.2), n_seconds(0.3)) == (12, 13, 1)


def test_haversine_one_degree_latitude():
    assert haversine_m(0.0, 0.0, 1.0, 0.0) == pytest.approx(111_195, rel=1e-3)


def test_load_telemetry_gyro_and_gps(tmp_path: Path):
    project = new_project(tmp_path)
    write_telemetry(project, speed_mps=5.0, gps_epoch_ms=1_791_800_000_000)
    tel = load_telemetry(project.telemetry_dir / SID, 12.0)
    assert len(tel.gyro_rms) == 12
    assert tel.gyro_rms[9] > 3.0 > 0.2 > tel.gyro_rms[3]  # the burst is at 9-10 s
    assert tel.gyro_var > 0.5
    assert tel.median_speed == pytest.approx(5.0, rel=0.02)
    assert tel.speed[5] == pytest.approx(5.0, rel=0.05)
    assert tel.fix == pytest.approx((27.7172, 85.3240))
    assert tel.utc_start == 1_791_800_000.0


def test_load_telemetry_degrades_gracefully(tmp_path: Path):
    project = new_project(tmp_path)
    assert load_telemetry(project.telemetry_dir / SID, 12.0).gyro_rms is None  # no telemetry at all
    write_telemetry(project, speed_mps=None, burst=None)
    tel = load_telemetry(project.telemetry_dir / SID, 12.0)
    assert tel.speed is None and tel.fix is None and tel.utc_start is None
    assert tel.gyro_var < 0.1


def test_load_telemetry_converts_degrees_per_second(tmp_path: Path):
    project = new_project(tmp_path)
    write_telemetry(project, burst=(0.0, 12.0), burst_rad_s=200.0)  # "200" only makes sense in deg/s
    tel = load_telemetry(project.telemetry_dir / SID, 12.0)
    assert tel.gyro_rms.max() < 5.0


def test_southern_western_hemisphere_signs(tmp_path: Path):
    project = new_project(tmp_path)
    out = write_telemetry(project, latlon=(33.87, 151.21))
    t = pq.read_table(out / "gps.parquet").to_pydict()
    t["north_south"] = ["S"] * len(t["timestamp"])
    t["east_west"] = ["W"] * len(t["timestamp"])
    pq.write_table(pa.table(t, schema=SCHEMAS["gps"]), out / "gps.parquet")
    assert load_telemetry(out, 12.0).fix == pytest.approx((-33.87, -151.21))


def test_parse_metadata():
    text = ("frame:0    pts:0       pts_time:0\nlavfi.scd.score=0.000\nlavfi.signalstats.YAVG=43\n"
            "lavfi.signalstats.HUEAVG=180\nframe:1    pts:1024    pts_time:0.2\nlavfi.scd.score=32.2\n")
    assert parse_metadata(text) == [{"t": 0.0, "score": 0.0, "yavg": 43.0}, {"t": 0.2, "score": 32.2}]


def test_appeal_prefers_well_exposed_colourful_frames():
    assert appeal(115, 30, 200, 60) > 0.8
    assert appeal(43, 43, 43, 0) < 0.2  # flat dark grey
    assert 0.0 <= appeal(255, 255, 255, 0) <= 0.1


@needs_ffmpeg
def test_frame_stats_on_synthetic_clip(tmp_path: Path):
    clip = equirect_clip(tmp_path / "eq.mp4")
    cache = tmp_path / "stats.json"
    frames = frame_stats(clip, 5.0, cache)
    assert len(frames) == 60 and cache.exists()
    s = frame_series(frames, 12, scene_full=25.0)
    assert s.scene[4] == 1.0 and s.scene[8] > 0.5  # hard cuts at 4 s and 8 s
    assert s.scene[2] == 0.0 and s.scene[10] == 0.0
    assert s.look[5] > s.look[1] + 0.3 and s.look[5] > s.look[10] + 0.3  # the colourful middle shot looks best
    assert frame_stats(clip, 5.0, cache, run=lambda c, t: (1, "", "must not run")) == frames  # cached
```

- [ ] **Step 3: Run them to verify they fail**

Run: `uv run pytest tests/test_signals.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.signals'`

- [ ] **Step 4: Implement `editz/signals.py`**

Create `editz/signals.py`:

```python
"""Per-second signals for candidate scoring.

From telemetry (telemetry/<id>/*.parquet): gyro energy (RMS angular speed, rad/s) and GPS speed peak
(m/s, from consecutive fixes). From the proxy, one ffmpeg pass over the horizon band (pitch +-45, where
the sky and the selfie stick matter least): scdet scene-change score and signalstats exposure/colour,
turned into a 0..1 "look" appeal plus warmth and luma for the golden-hour fallback.
"""
import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq

from editz.ff import ffmpeg, run_ffmpeg
from editz.fsutil import read_json, write_json
from editz.proc import run_capture
from editz.sdkrun import CaptureRunner
from editz.timebase import epoch_unit, to_seconds

EARTH_RADIUS_M = 6_371_000.0
MAX_SPEED_MPS = 100.0  # faster than this between two fixes is a GPS glitch
DEG_PER_S_HINT = 35.0  # a p99 angular speed above this (2000 deg/s in rad/s) means the data is in deg/s
STAT_KEYS = {
    "lavfi.scd.score": "score",
    "lavfi.signalstats.YAVG": "yavg",
    "lavfi.signalstats.YLOW": "ylow",
    "lavfi.signalstats.YHIGH": "yhigh",
    "lavfi.signalstats.SATAVG": "sat",
    "lavfi.signalstats.UAVG": "u",
    "lavfi.signalstats.VAVG": "v",
}
STATS_VERSION = 1


def n_seconds(duration_s: float) -> int:
    return max(1, math.ceil(duration_s - 1e-6))


def per_second(t: np.ndarray, values: np.ndarray, n: int, how: str) -> np.ndarray:
    """Reduce samples into n one-second bins [k, k+1): 'rms', 'max' or 'mean'. Empty bins are 0."""
    t, values = np.asarray(t, dtype=np.float64), np.asarray(values, dtype=np.float64)
    bins = np.floor(t).astype(np.int64)
    keep = (bins >= 0) & (bins < n)
    bins, values = bins[keep], values[keep]
    counts = np.bincount(bins, minlength=n).astype(np.float64)
    out = np.zeros(n)
    if how == "max":
        np.maximum.at(out, bins, values)
        return out
    sums = np.bincount(bins, weights=values ** 2 if how == "rms" else values, minlength=n)
    with np.errstate(invalid="ignore", divide="ignore"):
        mean = np.where(counts > 0, sums / np.maximum(counts, 1), 0.0)
    return np.sqrt(mean) if how == "rms" else mean


@dataclass
class Telemetry:
    gyro_rms: np.ndarray | None = None  # per second, rad/s
    gyro_var: float | None = None  # variance of |angular speed| over the clip, (rad/s)^2
    speed: np.ndarray | None = None  # per-second peak, m/s
    median_speed: float | None = None
    fix: tuple[float, float] | None = None  # first valid (lat, lon), signed degrees
    utc_start: float | None = None  # Unix time of video t=0, when GPS carries epoch timestamps


def _signed(values: np.ndarray, hemi: list[str], negative: str) -> np.ndarray:
    sign = np.array([-1.0 if h == negative else 1.0 for h in hemi])
    named = np.array([h in ("N", "S", "E", "W") for h in hemi])
    return np.where(named, np.abs(values) * sign, values)


def haversine_m(lat1, lon1, lat2, lon2) -> np.ndarray:
    p1, p2 = np.radians(lat1), np.radians(lat2)
    dp, dl = p2 - p1, np.radians(np.asarray(lon2) - np.asarray(lon1))
    a = np.sin(dp / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_M * np.arcsin(np.sqrt(np.clip(a, 0, 1)))


def load_telemetry(tel_dir: Path, duration_s: float) -> Telemetry:
    """Read Plan 2a's telemetry/<id>/ folder; any missing part simply stays None."""
    out = Telemetry()
    summary_file = tel_dir / "summary.json"
    if not summary_file.exists():
        return out
    origin = read_json(summary_file).get("first_timestamp")
    n = n_seconds(duration_s)
    gyro = pq.read_table(tel_dir / "gyro.parquet").to_pydict() if (tel_dir / "gyro.parquet").exists() else None
    if gyro and len(gyro["timestamp"]) >= 2:
        t = to_seconds(np.array(gyro["timestamp"]), duration_s, origin)
        w = np.sqrt(np.array(gyro["gx"]) ** 2 + np.array(gyro["gy"]) ** 2 + np.array(gyro["gz"]) ** 2)
        if np.percentile(w, 99) > DEG_PER_S_HINT:
            w = np.radians(w)
        inside = (t >= 0) & (t < duration_s)
        out.gyro_rms = per_second(t, w, n, "rms")
        out.gyro_var = float(np.var(w[inside])) if inside.any() else 0.0
    gps = pq.read_table(tel_dir / "gps.parquet").to_pydict() if (tel_dir / "gps.parquet").exists() else None
    if gps and gps["timestamp"]:
        lat = _signed(np.array(gps["latitude"]), gps["north_south"], "S")
        lon = _signed(np.array(gps["longitude"]), gps["east_west"], "W")
        ts = np.array(gps["timestamp"], dtype=np.float64)
        valid = (lat != 0) | (lon != 0)
        lat, lon, ts = lat[valid], lon[valid], ts[valid]
        if len(ts):
            out.fix = (float(lat[0]), float(lon[0]))
            unit = epoch_unit(ts)
            if unit is not None:
                t = (ts - ts[0]) * unit
                out.utc_start = float(ts[0] * unit)
            else:
                t = to_seconds(ts, duration_s, origin)
            if len(ts) >= 2:
                dist = haversine_m(lat[:-1], lon[:-1], lat[1:], lon[1:])
                dt = np.diff(t)
                with np.errstate(divide="ignore", invalid="ignore"):
                    v = np.where(dt > 0, dist / np.where(dt > 0, dt, 1), np.nan)
                ok = np.isfinite(v) & (v < MAX_SPEED_MPS)
                if ok.any():
                    mid = (t[:-1] + t[1:]) / 2
                    out.speed = per_second(mid[ok], v[ok], n, "max")
                    out.median_speed = float(np.median(v[ok]))
    return out


def frame_stats_cmd(proxy: Path, fps: float) -> list[str]:
    vf = f"fps={fps:g},crop=iw:ih/2:0:ih/4,scale=256:64,scdet=t=0,signalstats,metadata=print:file=-"
    return ffmpeg("-i", str(proxy), "-vf", vf, "-an", "-f", "null", "-")


def parse_metadata(text: str) -> list[dict]:
    """Parse `metadata=print` output: a `frame:N pts:P pts_time:T` line, then key=value lines."""
    frames: list[dict] = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("frame:"):
            t = float(line.rsplit("pts_time:", 1)[1])
            frames.append({"t": t})
        elif "=" in line and frames:
            key, value = line.split("=", 1)
            if key in STAT_KEYS:
                frames[-1][STAT_KEYS[key]] = float(value)
    return frames


def frame_stats(proxy: Path, fps: float, cache: Path, run: CaptureRunner = run_capture) -> list[dict]:
    """Per-frame stats of the proxy, cached next to the analysis (keyed by proxy size, mtime and fps)."""
    st = proxy.stat()
    key = {"v": STATS_VERSION, "size": st.st_size, "mtime_ns": st.st_mtime_ns, "fps": fps}
    if cache.exists():
        cached = read_json(cache)
        if cached.get("key") == key:
            return cached["frames"]
    frames = parse_metadata(run_ffmpeg(frame_stats_cmd(proxy, fps), run))
    write_json(cache, {"key": key, "frames": frames})
    return frames


def appeal(yavg: float, ylow: float, yhigh: float, sat: float) -> float:
    """0..1: well exposed (mean luma near 45%), contrasty (10-90% spread) and colourful."""
    exposure = max(0.0, 1 - abs(yavg / 255 - 0.45) / 0.45)
    contrast = min(1.0, (yhigh - ylow) / 255 / 0.6)
    colour = min(1.0, sat / 64)
    return 0.4 * exposure + 0.3 * contrast + 0.3 * colour


@dataclass
class FrameSeries:
    scene: np.ndarray  # per-second peak scdet score / scene_full, clipped to 1
    look: np.ndarray  # per-second mean appeal, 0..1
    warmth: np.ndarray  # per-second mean (V - U) / 255; > 0 is warm (orange), < 0 cool (blue)
    luma: np.ndarray  # per-second mean luma, 0..1


def frame_series(frames: list[dict], n: int, scene_full: float) -> FrameSeries:
    t = np.array([f["t"] for f in frames])
    get = lambda k: np.array([f.get(k, 0.0) for f in frames])  # noqa: E731
    looks = np.array([appeal(f.get("yavg", 0), f.get("ylow", 0), f.get("yhigh", 0), f.get("sat", 0)) for f in frames])
    return FrameSeries(
        scene=np.minimum(1.0, per_second(t, get("score"), n, "max") / scene_full),
        look=per_second(t, looks, n, "mean"),
        warmth=per_second(t, (get("v") - get("u")) / 255, n, "mean"),
        luma=per_second(t, get("yavg") / 255, n, "mean"),
    )
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_signals.py -q`
Expected: PASS (`9 passed`)

- [ ] **Step 6: Commit**

```bash
git add editz/signals.py tests/test_signals.py
git commit -m "feat: per-second gyro, GPS speed, scene and look signals"
```

---

### Task 8: Scoring maths

**Files:**
- Create: `editz/scoring.py`
- Test: `tests/test_scoring.py`

- [ ] **Step 1: Decisions**

- The spec's formula, per second: `score = w_gyro·gyro + w_speed·speed + w_scene·scene + w_look·look`, with the spec's defaults (travel 0.15/0.15/0.30/0.40, action 0.35/0.25/0.20/0.20) from `[candidates.travel|action]`.
- **Content type** per source (spec: "sustained speed or gyro variance above a threshold means action"): median GPS speed ≥ `action_speed_mps` (3 m/s, faster than walking) or gyro variance ≥ `action_gyro_var` (0.5 (rad/s)², i.e. a 0.7 rad/s ≈ 40°/s spread). `content_type = "travel" | "action"` in config overrides.
- **Missing signals** are dropped and the remaining weights rescaled to sum to 1 (a clip without GPS isn't penalised against one with GPS). This is a deviation from a literal reading of the formula, recorded in the self-review.
- **Normalisation** to 0..1 happens in Task 9: gyro by the project-wide 95th percentile (unit-free, with a floor of `gyro_floor` = 1 rad/s so calm footage doesn't stretch noise to full scale), speed by `speed_full_mps` (20 m/s), scene by `scene_full`; look is already 0..1.
- **Smoothing:** centred moving average over `smooth_s` = 3 s (edges average what exists).
- **Peak-picking:** local maxima in descending score; each grows while `window_frac`·peak (0.7) ≤ score ≤ peak, so it never climbs into a higher neighbour, then is clamped to 2–8 s around the peak and kept inside the clip. A peak inside an accepted window, or a window overlapping one by more than half its length, is dropped.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_scoring.py`:

```python
import numpy as np
import pytest

from editz.config import CandidatesConfig, Weights
from editz.scoring import (
    Window, classify, combine, effective_weights, fit_window, local_maxima, pick_windows, robust_scale, smooth,
    window_means,
)
from editz.signals import Telemetry

CFG = CandidatesConfig()


def test_spec_default_weights():
    assert CFG.travel == Weights(gyro=0.15, speed=0.15, scene=0.30, look=0.40)
    assert CFG.action == Weights(gyro=0.35, speed=0.25, scene=0.20, look=0.20)


def test_classify():
    assert classify(Telemetry(median_speed=6.0, gyro_var=0.1), CFG)[0] == "action"
    assert classify(Telemetry(median_speed=1.0, gyro_var=0.9), CFG)[0] == "action"
    kind, reason = classify(Telemetry(), CFG)
    assert kind == "travel" and "n/a" in reason
    assert classify(Telemetry(median_speed=9.0), CandidatesConfig(content_type="travel"))[0] == "travel"


def test_effective_weights_drop_missing_signals():
    w = effective_weights(CFG.travel, {"scene", "look", "gyro", "speed"})
    assert w == pytest.approx({"gyro": 0.15, "speed": 0.15, "scene": 0.30, "look": 0.40})
    w = effective_weights(CFG.travel, {"scene", "look"})
    assert w == pytest.approx({"scene": 0.3 / 0.7, "look": 0.4 / 0.7})
    assert effective_weights(Weights(gyro=0, speed=0, scene=0, look=0), {"scene", "look"}) == {"scene": 0.5, "look": 0.5}


def test_robust_scale():
    assert robust_scale([np.arange(101.0), None]) == pytest.approx(95.0)
    assert robust_scale([]) == 1.0 and robust_scale([np.zeros(5)]) == 1.0


def test_smooth_keeps_level_and_spreads_spikes():
    assert smooth(np.ones(5), 3).tolist() == [1, 1, 1, 1, 1]
    assert smooth(np.array([0, 0, 3.0, 0, 0]), 3) == pytest.approx([0, 1, 1, 1, 0])
    assert smooth(np.array([1.0, 2.0]), 1).tolist() == [1, 2]
    assert len(smooth(np.zeros(4), 4)) == 4  # even windows become odd


def test_combine():
    out = combine({"scene": np.array([1.0, 0.0]), "look": np.array([0.5, 1.0])}, {"scene": 0.5, "look": 0.5})
    assert out.tolist() == [0.75, 0.5]


def test_local_maxima_and_fit():
    assert local_maxima(np.array([0, 1, 1, 0.5, 2, 0])) == [2, 4]
    assert fit_window(3, 20, 10.5, 30, 2, 8) == (6.5, 14.5)
    assert fit_window(5, 6, 5.5, 30, 2, 8) == (4.5, 6.5)
    assert fit_window(0, 1, 0.5, 30, 2, 8) == (0.0, 2.0)
    assert fit_window(11, 12, 11.5, 12, 2, 8) == (10.0, 12.0)
    assert fit_window(0, 1, 0.5, 1.5, 2, 8) == (0.0, 1.5)  # clip shorter than min_len


def test_pick_windows_two_peaks():
    s = np.zeros(30)
    s[5:8] = [0.6, 0.9, 0.6]  # peak at second 6
    s[20:23] = [0.5, 0.7, 0.5]  # peak at second 21; its neighbours stay above 0.7 * 0.7
    ws = pick_windows(s, 30.0, 2.0, 8.0, 0.7)
    assert ws == [Window(5.5, 7.5, 6.5, 0.9), Window(20.0, 23.0, 21.5, 0.7)]


def test_pick_windows_long_plateau_is_capped():
    s = np.full(20, 0.5)
    s[10] = 0.6
    ws = pick_windows(s, 20.0, 2.0, 8.0, 0.7)
    assert ws[0] == Window(6.5, 14.5, 10.5, 0.6)  # whole clip qualifies: capped to 8 s around the peak
    assert all(w.out_s - w.in_s <= 8.0 for w in ws)


def test_pick_windows_suppresses_overlaps():
    s = np.array([0, 0.8, 0.7, 0.75, 0, 0, 0, 0, 0, 0.0])
    ws = pick_windows(s, 10.0, 2.0, 8.0, 0.7)
    assert [w.peak_s for w in ws] == [1.5]


def test_window_means():
    sig = {"scene": np.array([0, 1, 1, 0.0])}
    assert window_means(sig, Window(1.0, 3.0, 2.5, 1.0)) == {"scene": 1.0}
    assert window_means(sig, Window(0.5, 2.5, 1.5, 1.0)) == {"scene": pytest.approx(0.6667, abs=1e-4)}


def test_pick_windows_does_not_climb_into_a_higher_peak():
    s = np.array([0, 0, 0.9, 0.85, 0.5, 0.45, 0.55, 0.5, 0, 0, 0, 0.0])
    ws = pick_windows(s, 12.0, 2.0, 8.0, 0.7)
    assert ws[0] == Window(2.0, 4.0, 2.5, 0.9)  # 0.85 >= 0.63 joins; 0.5 does not
    assert ws[1] == Window(4.0, 8.0, 6.5, 0.55)  # grows over 0.45-0.5 but not up into 0.85
```

- [ ] **Step 3: Run them to verify they fail**

Run: `uv run pytest tests/test_scoring.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.scoring'`

- [ ] **Step 4: Implement `editz/scoring.py`**

Create `editz/scoring.py`:

```python
"""Candidate scoring maths (no media): content type, weights, smoothing, peak-picked windows.

score(t) = w_gyro*gyro_energy + w_speed*gps_speed_peak + w_scene*scene_change + w_look*look_appeal
per second, each signal in 0..1, weights from [candidates.travel] / [candidates.action]. A signal a
source doesn't have (no telemetry, no GPS fix) is dropped and the remaining weights are rescaled to
sum to 1, so footage without GPS isn't ranked below footage with it.
"""
from dataclasses import dataclass

import numpy as np

from editz.config import CandidatesConfig, Weights
from editz.signals import Telemetry

SIGNALS = ("gyro", "speed", "scene", "look")


def classify(tel: Telemetry, cfg: CandidatesConfig) -> tuple[str, str]:
    """('travel' | 'action', reason). Sustained speed or gyro variance above a threshold means action."""
    if cfg.content_type != "auto":
        return cfg.content_type, "set by [candidates] content_type"
    if tel.median_speed is not None and tel.median_speed >= cfg.action_speed_mps:
        return "action", f"median speed {tel.median_speed:.1f} m/s >= {cfg.action_speed_mps:g}"
    if tel.gyro_var is not None and tel.gyro_var >= cfg.action_gyro_var:
        return "action", f"gyro variance {tel.gyro_var:.2f} >= {cfg.action_gyro_var:g}"
    speed = "n/a" if tel.median_speed is None else f"{tel.median_speed:.1f} m/s"
    var = "n/a" if tel.gyro_var is None else f"{tel.gyro_var:.2f}"
    return "travel", f"median speed {speed}, gyro variance {var}: below action thresholds"


def effective_weights(weights: Weights, available: set[str]) -> dict[str, float]:
    raw = {k: getattr(weights, k) for k in SIGNALS if k in available}
    total = sum(raw.values())
    if total <= 0:
        return {k: 1 / len(raw) for k in raw}
    return {k: v / total for k, v in raw.items()}


def robust_scale(arrays: list[np.ndarray]) -> float:
    """95th percentile across every source's samples (1.0 if there is nothing to scale)."""
    present = [a for a in arrays if a is not None and len(a)]
    if not present:
        return 1.0
    values = np.concatenate(present)
    p95 = float(np.percentile(values, 95))
    return p95 if p95 > 0 else 1.0


def smooth(x: np.ndarray, window: int) -> np.ndarray:
    """Centred moving average over `window` seconds (made odd); edges average what exists."""
    x = np.asarray(x, dtype=np.float64)
    if window <= 1 or len(x) == 0:
        return x
    half = window // 2
    sums = np.concatenate([[0.0], np.cumsum(x)])
    idx = np.arange(len(x))
    lo, hi = np.maximum(0, idx - half), np.minimum(len(x), idx + half + 1)
    return (sums[hi] - sums[lo]) / (hi - lo)


def combine(signals: dict[str, np.ndarray], weights: dict[str, float]) -> np.ndarray:
    n = len(next(iter(signals.values())))
    out = np.zeros(n)
    for k, w in weights.items():
        out += w * signals[k]
    return out


@dataclass(frozen=True)
class Window:
    in_s: float
    out_s: float
    peak_s: float
    score: float


def local_maxima(s: np.ndarray) -> list[int]:
    n = len(s)
    return [i for i in range(n)
            if s[i] > 0 and (i == 0 or s[i] >= s[i - 1]) and (i == n - 1 or s[i] > s[i + 1])]


def fit_window(lo: float, hi: float, peak: float, duration: float, min_len: float, max_len: float) -> tuple[float, float]:
    """Clamp [lo, hi) to min_len..max_len around the peak, inside [0, duration]."""
    a, b = lo, hi
    if b - a > max_len:
        a = min(max(lo, peak - max_len / 2), hi - max_len)
        b = a + max_len
    if b - a < min_len:
        a = peak - min_len / 2
        b = a + min_len
    if a < 0:
        a, b = 0.0, b - a
    if b > duration:
        a, b = a - (b - duration), duration
    return max(0.0, a), b


def pick_windows(s: np.ndarray, duration: float, min_len: float, max_len: float, frac: float) -> list[Window]:
    """Peaks in descending score; each grows while frac * peak <= score <= peak (it never climbs into a
    higher neighbour), then is clamped to min_len..max_len.

    A peak inside an accepted window, or a window overlapping one by more than half its length, is dropped.
    """
    n = len(s)
    accepted: list[Window] = []
    for i in sorted(local_maxima(s), key=lambda i: (-s[i], i)):
        thr = frac * s[i]
        lo = hi = i
        while lo > 0 and thr <= s[lo - 1] <= s[i]:
            lo -= 1
        while hi < n - 1 and thr <= s[hi + 1] <= s[i]:
            hi += 1
        peak = (i + min(i + 1.0, duration)) / 2
        a, b = fit_window(float(lo), float(hi + 1), peak, duration, min_len, max_len)
        if any(w.in_s <= peak < w.out_s or min(b, w.out_s) - max(a, w.in_s) > 0.5 * (b - a) for w in accepted):
            continue
        accepted.append(Window(round(a, 3), round(b, 3), round(peak, 3), round(float(s[i]), 4)))
    return accepted


def window_means(signals: dict[str, np.ndarray], w: Window) -> dict[str, float]:
    lo, hi = int(np.floor(w.in_s)), max(int(np.ceil(w.out_s)), int(np.floor(w.in_s)) + 1)
    return {k: round(float(np.mean(v[lo:hi])), 4) for k, v in signals.items()}
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_scoring.py -q`
Expected: PASS (`12 passed`)

- [ ] **Step 6: Commit**

```bash
git add editz/scoring.py tests/test_scoring.py
git commit -m "feat: candidate scoring, smoothing and window picking"
```

---

### Task 9: Candidates stage

**Files:**
- Create: `editz/candidates.py`
- Test: `tests/test_candidates.py`

- [ ] **Step 1: Decisions**

- All video sources are scored, their windows pooled, sorted by peak score (ties: source id, then start) and the top `[candidates] top_n` (40, the spec's Scout budget) kept and ranked 1..N. A candidate id is `<source>-<peak ms, 7 digits>`; each peak is a distinct second, so ids are unique within a source and stable across re-runs with the same footage.
- **Keyframes (4–6 per candidate), for Scout:** k1–k4 are `direction` views at the peak, yaw 0/90/180/−90, 100° wide (640×360): four 100° views cover the whole 360° horizon with 10° overlap, so Scout can choose the best yaw itself instead of trusting one guess. k5 (and k6 for windows ≥ 4 s) are `moment` views at 15% and 85% through the window, facing the **active yaw**, so Scout sees how the moment develops where it happens. The four direction views come from one ffmpeg run (`split=4`).
- **Active yaw** = the centre of the 45° sector (horizon band of a 256×128 grey frame) with the most change between peak − 0.25 s and peak + 0.25 s; on a static shot, the sector with the most detail.
- **Golden hour** (Assumption 5): `golden_basis = "sun"` with `sun_elevation` when GPS gave a fix and a UTC time, else `"frames"`.
- `keyframes/` is wiped before rendering so a re-run never leaves keyframes of candidates that dropped out. `analysis/<id>.signals.json` records every per-second series and the weights used, for tuning.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_candidates.py`:

```python
from pathlib import Path

import numpy as np
import pytest
from media import equirect_clip, install_proxy, moving_box_clip, needs_ffmpeg, new_project, write_telemetry

from editz.candidates import (
    CandidatesError, active_yaw, golden_hour, load_candidates, moment_times, run_candidates,
)
from editz.config import CandidatesConfig, Config
from editz.ffprobe import probe_file
from editz.scoring import Window
from editz.signals import FrameSeries, Telemetry

SUNSET_KTM_MS = 1_791_805_500_000  # 2026-10-12 11:45 UTC: the sun is ~1 degree up in Kathmandu


def _fs(warmth: float, luma: float) -> FrameSeries:
    z = np.zeros(10)
    return FrameSeries(scene=z, look=z, warmth=np.full(10, warmth), luma=np.full(10, luma))


def test_golden_hour_from_sun_when_gps_has_time():
    tel = Telemetry(fix=(27.7172, 85.3240), utc_start=SUNSET_KTM_MS / 1000)
    assert golden_hour(tel, _fs(0, 0.5), Window(0, 4, 2, 1), CandidatesConfig()) == (True, "sun", 0.93)
    noon = Telemetry(fix=(27.7172, 85.3240), utc_start=SUNSET_KTM_MS / 1000 - 5.5 * 3600)
    golden, basis, elev = golden_hour(noon, _fs(0.2, 0.5), Window(0, 4, 2, 1), CandidatesConfig())
    assert (golden, basis) == (False, "sun") and elev > 50


def test_golden_hour_falls_back_to_frames():
    w = Window(0, 4, 2, 1)
    assert golden_hour(Telemetry(), _fs(0.05, 0.4), w, CandidatesConfig()) == (True, "frames", None)
    assert golden_hour(Telemetry(), _fs(0.0, 0.4), w, CandidatesConfig())[0] is False  # neutral light
    assert golden_hour(Telemetry(fix=(1, 1)), _fs(0.05, 0.9), w, CandidatesConfig())[0] is False  # too bright


def test_moment_times():
    assert moment_times(Window(4, 8, 5.5, 1)) == [4.6, 7.4]
    assert moment_times(Window(0, 2, 1, 1)) == [1.7]


@needs_ffmpeg
def test_active_yaw_follows_motion(tmp_path: Path):
    clip = moving_box_clip(tmp_path / "box.mp4")
    assert active_yaw(clip, 1.0, 1.5) == -22.5  # box near yaw -15..-7.5
    assert active_yaw(clip, 3.0, 3.5) == 22.5  # box near yaw +15..+22


def _project(tmp_path: Path, n_sources: int = 1):
    names = [f"VID_20261012_10150{k}_00_007.insv" for k in range(n_sources)]
    project = new_project(tmp_path, *names)
    clip = equirect_clip(tmp_path / "eq.mp4")
    sids = [s.id for s in project.manifest.sources]
    for sid in sids:
        install_proxy(project, sid, clip)
    return project, sids


@needs_ffmpeg
def test_candidates_travel_without_telemetry(tmp_path: Path):
    project, (sid,) = _project(tmp_path)
    result = run_candidates(project, Config())
    (src,) = result.sources
    assert (src.content_type, src.weights) == ("travel", {"scene": 0.4286, "look": 0.5714})
    (c,) = result.candidates
    assert (c.rank, c.source, c.in_s, c.out_s, c.peak_s) == (1, sid, 4.0, 8.0, 5.5)
    assert c.id == f"{sid}-0005500"
    assert set(c.signals) == {"scene", "look"} and c.signals["look"] > 0.9
    assert (c.golden_hour, c.golden_basis) == (False, "frames")
    assert [k.kind for k in c.keyframes] == ["direction"] * 4 + ["moment"] * 2
    assert [k.yaw for k in c.keyframes[:4]] == [0, 90, 180, -90]
    assert [k.t for k in c.keyframes[4:]] == [4.6, 7.4]
    for k in c.keyframes:
        info = probe_file(project.root / k.path)
        assert (info.width, info.height) == (640, 360)
    assert load_candidates(project) == result
    assert (project.root / "analysis" / f"{sid}.signals.json").exists()


@needs_ffmpeg
def test_candidates_action_with_gps_sun(tmp_path: Path):
    project, (sid,) = _project(tmp_path)
    write_telemetry(project, sid, gps_epoch_ms=SUNSET_KTM_MS)  # gyro burst at 9-10 s
    result = run_candidates(project, Config())
    assert result.sources[0].content_type == "action"
    assert result.sources[0].weights == {"gyro": 0.35, "speed": 0.25, "scene": 0.2, "look": 0.2}
    c = result.candidates[0]
    assert set(c.signals) == {"gyro", "speed", "scene", "look"}
    assert c.out_s >= 9.5  # the gyro burst pulls the window towards 9-10 s
    assert (c.golden_hour, c.golden_basis) == (True, "sun")
    assert c.sun_elevation == pytest.approx(1.0, abs=0.3)


@needs_ffmpeg
def test_candidates_ranked_across_sources_and_capped(tmp_path: Path):
    project, sids = _project(tmp_path, n_sources=2)
    result = run_candidates(project, Config())
    assert [(c.rank, c.source) for c in result.candidates] == [(1, sids[0]), (2, sids[1])]
    capped = run_candidates(project, Config(candidates=CandidatesConfig(top_n=1)))
    assert len(capped.candidates) == 1
    assert not (project.root / "keyframes" / result.candidates[1].id).exists()  # stale keyframes removed


def test_candidates_need_proxies(tmp_path: Path):
    project = new_project(tmp_path)
    with pytest.raises(CandidatesError, match="editz proxy"):
        run_candidates(project, Config())
    with pytest.raises(CandidatesError, match="editz candidates trip"):
        load_candidates(project)
```

- [ ] **Step 3: Run them to verify they fail**

Run: `uv run pytest tests/test_candidates.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.candidates'`

- [ ] **Step 4: Implement `editz/candidates.py`**

Create `editz/candidates.py`:

```python
"""editz candidates: rank 2-8 s windows across every source -> candidates.json + keyframes/<id>/k*.jpg.

Per source: per-second signals (signals.py), content type and weights (scoring.py), smoothing and
peak-picking. Then the top [candidates] top_n windows across all sources get a golden-hour flag, the
yaw with the most motion, and 4-6 flat keyframes for Scout:
  k1-k4  "direction": at the peak, yaw 0/90/180/-90, 100 deg wide (4 x 100 > 360: the whole horizon,
         with overlap), so Scout can pick the best yaw without guessing where the action is;
  k5(-k6) "moment": early and late in the window (one, late, for windows under 4 s) at the most-active
         yaw, so Scout sees how the moment develops where it happens.
"""
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict

from editz.config import CandidatesConfig, Config
from editz.ff import BytesRunner, ffmpeg, gray_frame, run_bytes, run_ffmpeg
from editz.fsutil import read_json, write_json
from editz.proc import run_capture
from editz.project import Project
from editz.proxy import ProxyError, load_meta, proxy_path
from editz.scoring import (
    Window, classify, combine, effective_weights, pick_windows, robust_scale, smooth, window_means,
)
from editz.sdkrun import CaptureRunner
from editz.signals import FrameSeries, Telemetry, frame_series, frame_stats, load_telemetry, n_seconds
from editz.sun import sun_elevation
from editz.views import View, wrap_yaw

DIRECTION_YAWS = (0.0, 90.0, 180.0, -90.0)
SECTORS = 8  # active-yaw resolution: 45 degrees


class CandidatesError(Exception):
    pass


class Keyframe(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str  # relative to the project folder
    t: float
    yaw: float
    pitch: float
    fov: float  # horizontal, degrees
    kind: Literal["direction", "moment"]


class Candidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    rank: int
    source: str
    in_s: float
    out_s: float
    peak_s: float
    score: float
    content_type: Literal["travel", "action"]
    signals: dict[str, float]  # window means of the 0..1 signals used
    golden_hour: bool
    golden_basis: Literal["sun", "frames"]
    sun_elevation: float | None = None
    active_yaw: float
    keyframes: list[Keyframe]


class SourceAnalysis(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    content_type: Literal["travel", "action"]
    reason: str
    duration_s: float
    weights: dict[str, float]
    windows: int


class CandidatesFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    sources: list[SourceAnalysis] = []
    candidates: list[Candidate] = []


def candidates_path(project: Project) -> Path:
    return project.root / "candidates.json"


def load_candidates(project: Project) -> CandidatesFile:
    path = candidates_path(project)
    if not path.exists():
        raise CandidatesError(f"no candidates.json; run `editz candidates {project.name}`")
    return CandidatesFile.model_validate(read_json(path))


def golden_hour(tel: Telemetry, fs: FrameSeries, w: Window, cfg: CandidatesConfig) -> tuple[bool, str, float | None]:
    """Sun elevation from the GPS fix + GPS UTC time when both exist, else warm light at moderate exposure."""
    mid = (w.in_s + w.out_s) / 2
    if tel.fix is not None and tel.utc_start is not None:
        elev = sun_elevation(tel.fix[0], tel.fix[1], datetime.fromtimestamp(tel.utc_start + mid, UTC))
        return cfg.golden_sun_min <= elev <= cfg.golden_sun_max, "sun", round(elev, 2)
    means = window_means({"warmth": fs.warmth, "luma": fs.luma}, w)
    golden = means["warmth"] >= cfg.golden_warmth and 0.15 <= means["luma"] <= 0.65
    return golden, "frames", None


def active_yaw(proxy: Path, t0: float, t1: float, frames: BytesRunner = run_bytes) -> float:
    """Centre of the 45-degree sector with the most change between t0 and t1 (most detail if static)."""
    a = gray_frame(proxy, t0, 256, 128, frames)[32:96]
    b = gray_frame(proxy, t1, 256, 128, frames)[32:96]
    per_sector = lambda m: m.reshape(m.shape[0], SECTORS, -1).sum(axis=(0, 2))  # noqa: E731
    motion = per_sector(np.abs(a - b))
    if motion.max() < a.size / SECTORS:  # less than 1 grey level per pixel: nothing moves
        motion = a.reshape(a.shape[0], SECTORS, -1).std(axis=(0, 2))
    k = int(np.argmax(motion))
    return wrap_yaw((k + 0.5) * 360 / SECTORS - 180)


def moment_times(w: Window) -> list[float]:
    length = w.out_s - w.in_s
    if length >= 4:
        return [round(w.in_s + 0.15 * length, 3), round(w.out_s - 0.15 * length, 3)]
    return [round(w.out_s - 0.15 * length, 3)]


def render_keyframes(
    project: Project, proxy: Path, cand_id: str, w: Window, yaw: float, cfg: CandidatesConfig,
    run: CaptureRunner = run_capture,
) -> list[Keyframe]:
    out_dir = project.root / "keyframes" / cand_id
    out_dir.mkdir(parents=True, exist_ok=True)
    size = (cfg.keyframe_width, cfg.keyframe_height)
    rel = lambda name: str((out_dir / name).relative_to(project.root))  # noqa: E731
    views = [View(y, 0.0, cfg.keyframe_fov, *size) for y in DIRECTION_YAWS]
    graph = f"[0:v]split={len(views)}" + "".join(f"[s{i}]" for i in range(len(views))) + ";"
    graph += ";".join(f"[s{i}]{v.v360()}[o{i}]" for i, v in enumerate(views))
    outputs: list[str] = []
    keyframes: list[Keyframe] = []
    for i, v in enumerate(views):
        name = f"k{i + 1}.jpg"
        outputs += ["-map", f"[o{i}]", "-frames:v", "1", "-q:v", "3", str(out_dir / name)]
        keyframes.append(Keyframe(path=rel(name), t=w.peak_s, yaw=v.yaw, pitch=0.0, fov=v.fov, kind="direction"))
    run_ffmpeg(ffmpeg("-ss", f"{w.peak_s:.3f}", "-i", str(proxy), "-filter_complex", graph, *outputs), run)
    for t in moment_times(w):
        name = f"k{len(keyframes) + 1}.jpg"
        view = View(yaw, 0.0, cfg.keyframe_fov, *size)
        run_ffmpeg(ffmpeg("-ss", f"{t:.3f}", "-i", str(proxy), "-frames:v", "1", "-q:v", "3", "-vf", view.v360(),
                          str(out_dir / name)), run)
        keyframes.append(Keyframe(path=rel(name), t=t, yaw=yaw, pitch=0.0, fov=view.fov, kind="moment"))
    return keyframes


def _signals_for(tel: Telemetry, fs: FrameSeries, gyro_scale: float, cfg: CandidatesConfig) -> dict[str, np.ndarray]:
    out = {"scene": fs.scene, "look": fs.look}
    if tel.gyro_rms is not None:
        out["gyro"] = np.minimum(1.0, tel.gyro_rms / gyro_scale)
    if tel.speed is not None:
        out["speed"] = np.minimum(1.0, tel.speed / cfg.speed_full_mps)
    return out


def run_candidates(
    project: Project, cfg: Config, run: CaptureRunner = run_capture, frames: BytesRunner = run_bytes
) -> CandidatesFile:
    c = cfg.candidates
    videos = [s for s in project.manifest.sources if s.kind == "video"]
    if not videos:
        raise CandidatesError("no video sources in the project")
    loaded = []
    for source in videos:
        try:
            meta = load_meta(project, source.id)
        except ProxyError as e:
            raise CandidatesError(str(e)) from e
        n = n_seconds(meta.duration_s)
        tel = load_telemetry(project.telemetry_dir / source.id, meta.duration_s)
        stats = frame_stats(proxy_path(project, source.id), c.analysis_fps,
                            project.root / "analysis" / f"{source.id}.frames.json", run)
        loaded.append((source, meta, tel, frame_series(stats, n, c.scene_full)))
    gyro_scale = max(c.gyro_floor, robust_scale([tel.gyro_rms for _, _, tel, _ in loaded]))
    durations = {source.id: meta.duration_s for source, meta, _, _ in loaded}

    analyses: list[SourceAnalysis] = []
    pool: list[tuple[str, Window, str, dict[str, float], Telemetry, FrameSeries]] = []
    for source, meta, tel, fs in loaded:
        signals = _signals_for(tel, fs, gyro_scale, c)
        kind, reason = classify(tel, c)
        weights = effective_weights(getattr(c, kind), set(signals))
        raw = combine(signals, weights)
        smoothed = smooth(raw, c.smooth_s)
        windows = pick_windows(smoothed, meta.duration_s, c.min_len_s, c.max_len_s, c.window_frac)
        write_json(project.root / "analysis" / f"{source.id}.signals.json", {
            "weights": weights, "content_type": kind,
            **{k: np.round(v, 4).tolist() for k, v in signals.items()},
            "score": np.round(raw, 4).tolist(), "smoothed": np.round(smoothed, 4).tolist(),
        })
        analyses.append(SourceAnalysis(id=source.id, content_type=kind, reason=reason, duration_s=meta.duration_s,
                                       weights={k: round(v, 4) for k, v in weights.items()}, windows=len(windows)))
        pool += [(source.id, w, kind, window_means(signals, w), tel, fs) for w in windows]

    pool.sort(key=lambda p: (-p[1].score, p[0], p[1].in_s))
    shutil.rmtree(project.root / "keyframes", ignore_errors=True)
    candidates: list[Candidate] = []
    for rank, (sid, w, kind, means, tel, fs) in enumerate(pool[: c.top_n], start=1):
        cand_id = f"{sid}-{round(w.peak_s * 1000):07d}"  # one peak per second bin: unique per source
        proxy = proxy_path(project, sid)
        yaw = active_yaw(proxy, max(0.0, w.peak_s - 0.25), min(durations[sid] - 0.05, w.peak_s + 0.25), frames)
        golden, basis, elev = golden_hour(tel, fs, w, c)
        candidates.append(Candidate(
            id=cand_id, rank=rank, source=sid, in_s=w.in_s, out_s=w.out_s, peak_s=w.peak_s, score=w.score,
            content_type=kind, signals=means, golden_hour=golden, golden_basis=basis, sun_elevation=elev,
            active_yaw=yaw, keyframes=render_keyframes(project, proxy, cand_id, w, yaw, c, run),
        ))
    result = CandidatesFile(sources=analyses, candidates=candidates)
    write_json(candidates_path(project), result.model_dump(mode="json"))
    return result
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_candidates.py -q`
Expected: PASS (`8 passed`)

- [ ] **Step 6: Commit**

```bash
git add editz/candidates.py tests/test_candidates.py
git commit -m "feat: candidates.json with golden hour, active yaw and keyframes"
```

---

### Task 10: `editz candidates`

**Files:**
- Modify: `editz/cli.py`
- Test: `tests/test_cli_candidates.py`

- [ ] **Step 1: Write the failing CLI tests**

Create `tests/test_cli_candidates.py`:

```python
from pathlib import Path

from media import SID, cli_new
from typer.testing import CliRunner

import editz.cli as cli
from editz.candidates import Candidate, CandidatesError, CandidatesFile, SourceAnalysis
from editz.cli import app
from editz.fsutil import write_json
from editz.status import read_status

runner = CliRunner()


def _cands() -> CandidatesFile:
    c = Candidate(id=f"{SID}-0005500", rank=1, source=SID, in_s=4, out_s=8, peak_s=5.5, score=0.7,
                  content_type="travel", signals={"look": 0.9}, golden_hour=True, golden_basis="frames",
                  active_yaw=-22.5, keyframes=[])
    s = SourceAnalysis(id=SID, content_type="travel", reason="slow", duration_s=12, weights={"look": 1.0}, windows=1)
    return CandidatesFile(sources=[s], candidates=[c])


def test_candidates_runs_then_skips(tmp_path: Path, monkeypatch):
    root = cli_new(tmp_path)
    calls = []

    def fake(project, cfg):
        calls.append(1)
        write_json(root / "candidates.json", _cands().model_dump(mode="json"))
        return _cands()

    monkeypatch.setattr(cli, "run_candidates", fake)
    result = runner.invoke(app, ["candidates", "trip"])
    assert result.exit_code == 0, result.output
    assert f"#1 {SID}-0005500  4-8 s  score 0.700  yaw -22.5  golden hour" in result.output
    assert read_status(root, "candidates").status == "ok"
    result = runner.invoke(app, ["candidates", "trip"])
    assert result.exit_code == 0 and len(calls) == 1
    assert read_status(root, "candidates").status == "skipped"
    assert runner.invoke(app, ["candidates", "trip", "--force"]).exit_code == 0 and len(calls) == 2


def test_candidates_failure(tmp_path: Path, monkeypatch):
    root = cli_new(tmp_path)

    def boom(project, cfg):
        raise CandidatesError("no proxy for x; run `editz proxy trip` first")

    monkeypatch.setattr(cli, "run_candidates", boom)
    result = runner.invoke(app, ["candidates", "trip"])
    assert result.exit_code == 1 and "editz proxy trip" in result.output
    assert read_status(root, "candidates").status == "failed"
```

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest tests/test_cli_candidates.py -q`
Expected: FAIL with `AttributeError: <module 'editz.cli' …> has no attribute 'run_candidates'`

- [ ] **Step 3: Wire the command: import**

In `editz/cli.py`, replace:

```python
from editz.config import Config, SdkConfig, find_config_path, load_config, projects_root
```

with:

```python
from editz.candidates import CandidatesError, candidates_path, load_candidates, run_candidates
from editz.config import Config, SdkConfig, find_config_path, load_config, projects_root
```

- [ ] **Step 4: Wire the command: `candidates`**

Append to the end of `editz/cli.py`:

```python


@app.command()
def candidates(project_name: ProjectArg, force: ForceOpt = False) -> None:
    """Rank 2-8 s windows across all sources -> candidates.json + keyframes/ (needs `editz proxy`)."""
    cfg, project = _project(project_name)
    try:
        with stage(project.root, "candidates") as run:
            if candidates_path(project).exists() and not force:
                run.skip("candidates.json exists (use --force to redo)")
                result = load_candidates(project)
            else:
                result = run_candidates(project, cfg)
    except (CandidatesError, ProjectError, ProxyError, FFmpegError) as e:
        raise _fail(str(e)) from e
    for s in result.sources:
        typer.echo(f"{s.id}: {s.content_type} ({s.reason}); {s.windows} window(s)")
    for c in result.candidates[:10]:
        golden = "  golden hour" if c.golden_hour else ""
        typer.echo(f"#{c.rank} {c.id}  {c.in_s:g}-{c.out_s:g} s  score {c.score:.3f}  yaw {c.active_yaw:g}{golden}")
    typer.echo(f"{len(result.candidates)} candidate(s) -> {candidates_path(project)}")
```

- [ ] **Step 5: Run the suite**

Run: `uv run pytest -q`
Expected: PASS (`248 passed, 4 skipped`)

- [ ] **Step 6: Commit**

```bash
git add editz/cli.py tests/test_cli_candidates.py
git commit -m "feat: editz candidates"
```

---

### Task 11: Beat analysis

**Files:**
- Create: `editz/beats.py`
- Test: `tests/test_beats.py`

- [ ] **Step 1: Decisions**

- ffmpeg decodes any audio to 22.05 kHz mono float32 on stdout (no `audioread`/`soundfile` codec surprises), then librosa: `onset_strength` → `beat_track` → beat times.
- `bpm` = 60 / (median 8-beat span / 8), see Facts. `downbeats` = every 4th beat starting at the phase (0–3) with the strongest onsets (4/4 assumed). `phrases` = every 4th downbeat (4 bars), for "the video ends on a phrase boundary". `energy` = RMS in 0.1 s blocks smoothed over 1 s (a loudness envelope, not single hits), max = 1. `drops` = where the envelope climbs ≥ 0.3 within 2 s to ≥ 0.6, timed at the climb's midpoint and snapped to the nearest beat (≤ 0.5 s), at least 8 s apart, for "the hook lands on the first drop".
- Cache: `music/.cache/beats/<sha256[:16]>.json`, keyed by file **content**, so a renamed or copied file is not re-analysed and an edited one is.
- librosa is imported inside `analyse()`: it costs ~1 s (numba), and every other `editz` command shouldn't pay it.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_beats.py`:

```python
from pathlib import Path

import numpy as np
import pytest
from media import click_track, needs_ffmpeg

from editz.beats import BeatsError, beats_for, downbeat_phase, file_sha256, find_drops, snap


def test_downbeat_phase():
    assert downbeat_phase(np.array([1, 5, 1, 1, 1, 5, 1, 1.0])) == 1
    assert downbeat_phase(np.ones(8)) == 0


def test_find_drops():
    energy = np.concatenate([np.full(80, 0.2), np.full(80, 1.0)])  # 10 Hz: quiet 8 s, then loud
    (drop,) = find_drops(energy, 10)
    assert drop == pytest.approx(8.0, abs=0.3)
    assert find_drops(np.full(100, 0.9), 10) == []
    assert find_drops(np.array([]), 10) == []


def test_snap():
    assert snap([7.6, 3.0], np.array([2.0, 7.5, 8.0])) == [7.5, 3.0]
    assert snap([1.0], np.array([])) == [1.0]


def test_file_sha256(tmp_path: Path):
    p = tmp_path / "a.bin"
    p.write_bytes(b"abc")
    assert file_sha256(p) == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


@needs_ffmpeg
def test_click_track_analysis(tmp_path: Path):
    track = click_track(tmp_path / "click120.mp3", bpm=120, seconds=16, drop_at=8)
    info = beats_for(track, tmp_path / "cache")
    assert info.bpm == pytest.approx(120, abs=2)
    assert info.duration_s == pytest.approx(16, abs=0.1)
    gaps = np.diff(info.beats)
    assert np.all(np.abs(gaps - 0.5) < 0.05)
    assert len(info.beats) >= 25
    # accents every 4th beat (on the even seconds): downbeats 2 s apart, on even seconds
    assert np.allclose(np.diff(info.downbeats), 2.0, atol=0.06)
    assert all(abs(t / 2 - round(t / 2)) * 2 < 0.08 for t in info.downbeats)
    assert info.phrases == info.downbeats[::4]
    assert len(info.drops) == 1 and info.drops[0] == pytest.approx(8.0, abs=0.05)  # snapped onto the beat
    assert len(info.energy) == pytest.approx(160, abs=2) and max(info.energy) == 1.0
    assert (tmp_path / "cache" / f"{info.sha256[:16]}.json").exists()


@needs_ffmpeg
def test_beats_cached_by_content(tmp_path: Path):
    track = click_track(tmp_path / "a.mp3", seconds=6)
    first = beats_for(track, tmp_path / "cache")
    copy = tmp_path / "renamed.mp3"
    copy.write_bytes(track.read_bytes())
    assert beats_for(copy, tmp_path / "cache", run=lambda c, t: (1, b"", "must not decode")) == first


def test_missing_or_silent_track(tmp_path: Path):
    with pytest.raises(BeatsError, match="no such track"):
        beats_for(tmp_path / "nope.mp3", tmp_path / "cache")
    (tmp_path / "x.mp3").write_bytes(b"junk")
    with pytest.raises(BeatsError, match="cannot decode"):
        beats_for(tmp_path / "x.mp3", tmp_path / "cache", run=lambda c, t: (1, b"", "Invalid data"))
    with pytest.raises(BeatsError, match="no audio"):
        beats_for(tmp_path / "x.mp3", tmp_path / "cache", run=lambda c, t: (0, b"\0" * 16, ""))
```

- [ ] **Step 3: Run them to verify they fail**

Run: `uv run pytest tests/test_beats.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.beats'`

- [ ] **Step 4: Implement `editz/beats.py`**

Create `editz/beats.py`:

```python
"""editz beats: beat grid, downbeats, phrases, drops and an energy curve for one track (cached by file hash).

Audio is decoded by ffmpeg (any format it reads) to 22.05 kHz mono float PCM, then analysed with
librosa. librosa is imported lazily so other commands don't pay its start-up cost.
- bpm: 60 / median 8-beat span / 8. Beat times are quantised to the 23 ms hop, so single intervals are
  too coarse; librosa's tempogram estimate is coarser still (117.5 for a 120 BPM click).
- downbeats: every 4th beat, starting at whichever of the 4 phases has the strongest onsets (4/4 assumed).
- phrases: every 4th downbeat (4 bars), where a short-form video can end cleanly.
- energy: RMS in 0.1 s blocks, smoothed over 1 s (a loudness envelope, not single hits), max = 1.
- drops: where the energy climbs by >= 0.3 within 2 s to >= 0.6, timed at the climb's midpoint
  (drops at least 8 s apart), then snapped to the nearest beat within 0.5 s.
"""
import hashlib
from pathlib import Path
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict

from editz.ff import BytesRunner, FFmpegError, ffmpeg, run_bytes
from editz.fsutil import read_json, write_json
from editz.scoring import smooth
from editz.signals import per_second

SR = 22050
HOP = 512
ENERGY_HZ = 10
ANALYSIS_VERSION = 1


class BeatsError(Exception):
    pass


class BeatInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    sha256: str
    duration_s: float
    bpm: float
    beats: list[float]
    downbeats: list[float]
    phrases: list[float]
    drops: list[float]
    energy_hz: int = ENERGY_HZ
    energy: list[float]
    energy_mean: float


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def decode_mono(path: Path, run: BytesRunner = run_bytes) -> np.ndarray:
    code, out, err = run(ffmpeg("-i", str(path), "-vn", "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"), 600)
    if code != 0:
        raise BeatsError(f"cannot decode {path}: {err.strip()[-300:] or f'exit {code}'}")
    if len(out) < SR * 4:  # under ~0.25 s of audio
        raise BeatsError(f"{path} has (almost) no audio")
    return np.frombuffer(out, dtype=np.float32)


def downbeat_phase(strength: np.ndarray) -> int:
    """Which of the 4 beat phases carries the strongest onsets (ties: the earliest)."""
    sums = [float(strength[p::4].sum()) for p in range(4)]
    return int(np.argmax(sums))


def find_drops(energy: np.ndarray, hz: int, rise: float = 0.3, level: float = 0.6, gap_s: float = 8.0) -> list[float]:
    if len(energy) == 0:
        return []
    lag = 2 * hz
    drops: list[float] = []
    i = lag
    while i < len(energy):
        if energy[i] >= level and energy[i] - energy[i - lag] >= rise:
            top = i
            while top + 1 < len(energy) and energy[top + 1] > energy[top]:
                top += 1  # follow the climb to its top
            mid = (energy[top] + energy[i - lag]) / 2
            j = i - lag + int(np.argmax(energy[i - lag:top + 1] >= mid))
            t = round(j / hz, 2)
            if not drops or t - drops[-1] >= gap_s:
                drops.append(t)
            i = top
        i += 1
    return drops


def snap(times: list[float], grid: np.ndarray, tolerance: float = 0.5) -> list[float]:
    out = []
    for t in times:
        if len(grid):
            nearest = float(grid[np.argmin(np.abs(grid - t))])
            t = nearest if abs(nearest - t) <= tolerance else t
        out.append(t)
    return out


def analyse(y: np.ndarray, sha: str) -> BeatInfo:
    import librosa  # lazy: ~1 s import

    duration = len(y) / SR
    onset = librosa.onset.onset_strength(y=y, sr=SR, hop_length=HOP)
    tempo, frames = librosa.beat.beat_track(onset_envelope=onset, sr=SR, hop_length=HOP)
    beats = librosa.frames_to_time(frames, sr=SR, hop_length=HOP)
    if len(beats) >= 2:
        k = min(8, len(beats) - 1)
        bpm = 60.0 / float(np.median((beats[k:] - beats[:-k]) / k))
    else:
        bpm = float(np.atleast_1d(tempo)[0])
    strength = onset[np.minimum(frames, len(onset) - 1)] if len(frames) else np.array([])
    phase = downbeat_phase(strength) if len(beats) >= 4 else 0
    downbeats = beats[phase::4]
    rms = librosa.feature.rms(y=y, hop_length=HOP)[0]
    rms_t = librosa.frames_to_time(np.arange(len(rms)), sr=SR, hop_length=HOP)
    blocks = per_second(rms_t * ENERGY_HZ, rms, max(1, int(np.ceil(duration * ENERGY_HZ))), "mean")
    energy = smooth(blocks, ENERGY_HZ)
    peak = float(energy.max()) if len(energy) else 0.0
    energy = energy / peak if peak > 0 else energy
    r = lambda xs: [round(float(x), 3) for x in xs]  # noqa: E731
    return BeatInfo(
        sha256=sha, duration_s=round(duration, 3), bpm=round(bpm, 1), beats=r(beats), downbeats=r(downbeats),
        phrases=r(downbeats[::4]), drops=r(snap(find_drops(energy, ENERGY_HZ), beats)), energy=r(energy),
        energy_mean=round(float(energy.mean()) if len(energy) else 0.0, 3),
    )


def beats_for(path: Path, cache_dir: Path, run: BytesRunner = run_bytes) -> BeatInfo:
    """Analyse a track, reusing music/.cache/beats/<sha256>.json when the file content is unchanged."""
    if not path.is_file():
        raise BeatsError(f"no such track: {path}")
    sha = file_sha256(path)
    cache = cache_dir / f"{sha[:16]}.json"
    if cache.exists():
        data = read_json(cache)
        if data.get("version") == ANALYSIS_VERSION and data.get("sha256") == sha:
            return BeatInfo.model_validate(data)
    try:
        info = analyse(decode_mono(path, run), sha)
    except FFmpegError as e:
        raise BeatsError(str(e)) from e
    write_json(cache, info.model_dump(mode="json"))
    return info
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_beats.py -q`
Expected: PASS (`7 passed`)

- [ ] **Step 6: Commit**

```bash
git add editz/beats.py tests/test_beats.py
git commit -m "feat: beat grid, downbeats, drops and energy with a content-hash cache"
```

---

### Task 12: Music catalog

**Files:**
- Create: `editz/music.py`
- Create: `tests/fakes.py`
- Test: `tests/test_music.py`

- [ ] **Step 1: Decisions**

- `music/music.json` holds one entry per audio file under `music/` (recursively, `.cache/` excluded): id (slug of the file name, made unique), path relative to `music/`, title, artist, `tags` (`trending` for files under `music/trending/`, else `no-copyright`), `platforms` (where it is trending or meant for: `reels`, `shorts`, `tiktok`; empty = any, since editz targets short-form vertical video on any platform), `mood`, `genre`, `source` (`local` | `jamendo`), Jamendo id and licence URL, content hash, duration, BPM, mean energy.
- `scan` adds new files, re-analyses files whose content changed (only the analysis fields), and drops entries whose file is gone. It never rewrites title/artist/mood/genre/tags/platforms of an existing entry, so hand edits survive.
- Mood tags start from a heuristic (`energetic` ≥ 125 BPM and mean energy ≥ 0.5; `upbeat` ≥ 105 BPM; `calm` < 90 BPM and mean energy < 0.35; else `chill`; plus `dramatic` when the 10–90% energy spread is ≥ 0.5) and are meant to be edited.
- `add` copies a file into `music/` (or `music/trending/` with `--trending`) unless it is already inside, then catalogues it; `--mood`/`--title` override the guesses and `--platforms reels,shorts,tiktok` records where it trends (unknown names are rejected).
- The tests use `tests/fakes.py`'s analyser (fixed BPM, real content hash) so they don't decode audio; one test runs the real analysis on a click track.

- [ ] **Step 2: Create the fake analyser**

Create `tests/fakes.py`:

```python
"""Test doubles shared by the music tests."""
from pathlib import Path

from editz.beats import BeatInfo, file_sha256


def fake_analyse(bpm: float = 128.0, energy_mean: float = 0.6):
    """Stands in for beats.beats_for: fixed BPM/energy, the real content hash (so edits are detected)."""

    def analyse(path: Path, cache: Path) -> BeatInfo:
        return BeatInfo(sha256=file_sha256(path), duration_s=30.0, bpm=bpm, beats=[0.5], downbeats=[0.5],
                        phrases=[0.5], drops=[], energy=[energy_mean] * 10, energy_mean=energy_mean)

    return analyse
```

- [ ] **Step 3: Write the failing tests**

Create `tests/test_music.py`:

```python
from pathlib import Path

import pytest
from fakes import fake_analyse
from media import click_track, needs_ffmpeg

from editz.fsutil import read_json, write_json
from editz.music import (
    MusicError, add_track, catalog_path, load_catalog, mood_tags, resolve_track, scan, slug,
)


def _put(music: Path, rel: str, content: bytes = b"audio") -> Path:
    p = music / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(content)
    return p


def test_slug_and_moods():
    assert slug("Sunny Days (Remix)!") == "sunny-days-remix"
    assert slug("???") == "track"
    assert mood_tags(130, [0.6] * 10, 0.6) == ["energetic"]
    assert mood_tags(110, [0.5] * 10, 0.5) == ["upbeat"]
    assert mood_tags(80, [0.2] * 10, 0.2) == ["calm"]
    assert mood_tags(95, [0.0] * 5 + [1.0] * 5, 0.5) == ["chill", "dramatic"]


def test_scan_tags_and_keeps_edits(tmp_path: Path):
    music = tmp_path / "music"
    _put(music, "Sunny Days.mp3")
    _put(music, "trending/Hit Song.m4a")
    _put(music, ".cache/beats/x.mp3")  # never scanned
    _put(music, "notes.txt")
    catalog, report = scan(music, fake_analyse())
    assert sorted(report.added) == ["hit-song", "sunny-days"]
    hit = catalog.find("hit-song")
    assert (hit.tags, hit.path, hit.mood, hit.bpm) == (["trending"], "trending/Hit Song.m4a", ["energetic"], 128.0)
    assert catalog.find("sunny-days").tags == ["no-copyright"]
    assert catalog.find("sunny-days").platforms == []  # any platform
    data = read_json(catalog_path(music))
    data["tracks"][0]["mood"] = ["epic"]  # a hand edit
    write_json(catalog_path(music), data)
    _put(music, "Sunny Days.mp3", b"new mix")  # content changed
    catalog, report = scan(music, fake_analyse(bpm=90))
    assert report.updated == ["sunny-days"] and report.unchanged == ["hit-song"]
    assert catalog.find("hit-song").mood == ["epic"]
    assert catalog.find("sunny-days").bpm == 90
    (music / "trending" / "Hit Song.m4a").unlink()
    _, report = scan(music, fake_analyse())
    assert report.removed == ["hit-song"]


def test_duplicate_stems_get_unique_ids(tmp_path: Path):
    music = tmp_path / "music"
    _put(music, "a/Song.mp3", b"1")
    _put(music, "b/Song.mp3", b"2")
    catalog, _ = scan(music, fake_analyse())
    assert sorted(t.id for t in catalog.tracks) == ["song", "song-2"]


def test_add_copies_and_tags(tmp_path: Path):
    music = tmp_path / "music"
    src = _put(tmp_path / "downloads", "Viral.mp3")
    track = add_track(music, src, trending=True, mood=["happy"], platforms=["tiktok", "reels"], analyse=fake_analyse())
    assert (music / "trending" / "Viral.mp3").read_bytes() == b"audio"
    assert (track.tags, track.mood, track.path) == (["trending"], ["happy"], "trending/Viral.mp3")
    assert track.platforms == ["tiktok", "reels"]
    again = add_track(music, music / "trending" / "Viral.mp3", analyse=fake_analyse())  # already inside: no copy
    assert again.id == track.id and len(load_catalog(music).tracks) == 1
    with pytest.raises(MusicError, match="unknown platform"):
        add_track(music, src, platforms=["myspace"], analyse=fake_analyse())
    with pytest.raises(MusicError, match="not an audio file"):
        add_track(music, _put(tmp_path, "x.txt"), analyse=fake_analyse())


def test_resolve_track(tmp_path: Path):
    music = tmp_path / "music"
    _put(music, "Sunny Days.mp3")
    scan(music, fake_analyse())
    assert resolve_track(music, "sunny-days") == music / "Sunny Days.mp3"
    other = _put(tmp_path, "elsewhere.mp3")
    assert resolve_track(music, str(other)) == other
    with pytest.raises(MusicError, match="no track 'nope'"):
        resolve_track(music, "nope")


@needs_ffmpeg
def test_scan_real_analysis(tmp_path: Path):
    music = tmp_path / "music"
    click_track(_put(music, "click.mp3"), bpm=120, seconds=10)
    catalog, _ = scan(music)
    (t,) = catalog.tracks
    assert t.bpm == pytest.approx(120, abs=2) and t.duration_s == pytest.approx(10, abs=0.1)
    assert list((music / ".cache" / "beats").glob("*.json"))
```

- [ ] **Step 4: Run them to verify they fail**

Run: `uv run pytest tests/test_music.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.music'`

- [ ] **Step 5: Implement `editz/music.py`**

Create `editz/music.py`:

```python
"""The music library: music/ (any audio files) + music/music.json.

`scan` adds every audio file under music/ (except .cache/) and refreshes the analysis of files whose
content changed. It never touches title/artist/mood/genre/tags of an existing entry, so hand edits to
music.json survive re-scans. Files under music/trending/ are tagged `trending`, the rest
`no-copyright`. "Trending" is per platform: `platforms` lists where (reels, shorts, tiktok); empty means
any. Mood tags start from a BPM/energy heuristic and are meant to be edited.
"""
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from editz.beats import BeatInfo, beats_for
from editz.fsutil import read_json, write_json

AUDIO_EXTS = {".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".opus"}
Tag = Literal["trending", "no-copyright"]
Platform = Literal["reels", "shorts", "tiktok"]
PLATFORMS: tuple[str, ...] = ("reels", "shorts", "tiktok")
Analyser = Callable[[Path, Path], BeatInfo]


class MusicError(Exception):
    pass


class Track(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    path: str  # relative to the music folder
    title: str
    artist: str | None = None
    tags: list[Tag]
    platforms: list[Platform] = []  # where the track is trending / meant for; empty = any platform
    mood: list[str] = []
    genre: list[str] = []
    source: Literal["local", "jamendo"] = "local"
    jamendo_id: str | None = None
    license_url: str | None = None
    sha256: str
    duration_s: float
    bpm: float
    energy_mean: float


class Catalog(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    tracks: list[Track] = []

    def find(self, key: str) -> Track | None:
        for t in self.tracks:
            if key in (t.id, t.path):
                return t
        return None


@dataclass
class ScanReport:
    added: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)


def catalog_path(music_dir: Path) -> Path:
    return music_dir / "music.json"


def cache_dir(music_dir: Path) -> Path:
    return music_dir / ".cache" / "beats"


def load_catalog(music_dir: Path) -> Catalog:
    path = catalog_path(music_dir)
    return Catalog.model_validate(read_json(path)) if path.exists() else Catalog()


def save_catalog(music_dir: Path, catalog: Catalog) -> None:
    catalog.tracks.sort(key=lambda t: t.id)
    write_json(catalog_path(music_dir), catalog.model_dump(mode="json"))


def slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s or "track"


def mood_tags(bpm: float, energy: list[float], energy_mean: float) -> list[str]:
    """Rough first guess; edit music.json to taste."""
    if bpm >= 125 and energy_mean >= 0.5:
        moods = ["energetic"]
    elif bpm >= 105:
        moods = ["upbeat"]
    elif bpm < 90 and energy_mean < 0.35:
        moods = ["calm"]
    else:
        moods = ["chill"]
    if energy:
        ordered = sorted(energy)
        spread = ordered[int(0.9 * (len(ordered) - 1))] - ordered[int(0.1 * (len(ordered) - 1))]
        if spread >= 0.5:
            moods.append("dramatic")
    return moods


def audio_files(music_dir: Path) -> list[Path]:
    if not music_dir.exists():
        return []
    return sorted(p for p in music_dir.rglob("*")
                  if p.is_file() and p.suffix.lower() in AUDIO_EXTS and ".cache" not in p.relative_to(music_dir).parts)


def unique_id(catalog: Catalog, base: str) -> str:
    ids = {t.id for t in catalog.tracks}
    if base not in ids:
        return base
    n = 2
    while f"{base}-{n}" in ids:
        n += 1
    return f"{base}-{n}"


def new_track(catalog: Catalog, music_dir: Path, path: Path, info: BeatInfo, **extra) -> Track:
    rel = path.relative_to(music_dir)
    tag: Tag = "trending" if rel.parts[0] == "trending" else "no-copyright"
    fields = {
        "id": unique_id(catalog, slug(path.stem)), "path": rel.as_posix(), "title": path.stem, "tags": [tag],
        "mood": mood_tags(info.bpm, info.energy, info.energy_mean),
        "sha256": info.sha256, "duration_s": info.duration_s, "bpm": info.bpm, "energy_mean": info.energy_mean,
    }
    fields.update(extra)
    return Track(**fields)


def scan(music_dir: Path, analyse: Analyser = beats_for) -> tuple[Catalog, ScanReport]:
    catalog = load_catalog(music_dir)
    report = ScanReport()
    by_path = {t.path: t for t in catalog.tracks}
    seen: set[str] = set()
    for path in audio_files(music_dir):
        rel = path.relative_to(music_dir).as_posix()
        seen.add(rel)
        info = analyse(path, cache_dir(music_dir))
        existing = by_path.get(rel)
        if existing is None:
            track = new_track(catalog, music_dir, path, info)
            catalog.tracks.append(track)
            by_path[rel] = track
            report.added.append(track.id)
        elif existing.sha256 != info.sha256:
            existing.sha256, existing.duration_s = info.sha256, info.duration_s
            existing.bpm, existing.energy_mean = info.bpm, info.energy_mean
            report.updated.append(existing.id)
        else:
            report.unchanged.append(existing.id)
    for t in list(catalog.tracks):
        if t.path not in seen:
            catalog.tracks.remove(t)
            report.removed.append(t.id)
    save_catalog(music_dir, catalog)
    return catalog, report


def add_track(
    music_dir: Path, src: Path, trending: bool = False, mood: list[str] | None = None, title: str | None = None,
    platforms: list[str] | None = None, analyse: Analyser = beats_for,
) -> Track:
    """Copy src into music/ (music/trending/ with trending) unless it is already there, then catalogue it."""
    unknown = sorted(set(platforms or []) - set(PLATFORMS))
    if unknown:
        raise MusicError(f"unknown platform(s) {', '.join(unknown)}; use {', '.join(PLATFORMS)}")
    src = src.expanduser().resolve()
    if not src.is_file() or src.suffix.lower() not in AUDIO_EXTS:
        raise MusicError(f"not an audio file ({', '.join(sorted(AUDIO_EXTS))}): {src}")
    root = music_dir.resolve()
    if root in src.parents:
        dest = src
    else:
        dest = root / ("trending" if trending else "") / src.name
        if dest.exists() and dest.read_bytes() != src.read_bytes():
            raise MusicError(f"{dest} already exists with different content")
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
    catalog = load_catalog(root)
    rel = dest.relative_to(root).as_posix()
    info = analyse(dest, cache_dir(root))
    track = catalog.find(rel)
    if track is None:
        track = new_track(catalog, root, dest, info)
        catalog.tracks.append(track)
    if trending and "trending" not in track.tags:
        track.tags = ["trending"]
    if mood:
        track.mood = mood
    if title:
        track.title = title
    if platforms:
        track.platforms = list(dict.fromkeys(platforms))
    save_catalog(root, catalog)
    return track


def resolve_track(music_dir: Path, key: str) -> Path:
    """A catalogue id, a path relative to music/, or any file path."""
    track = load_catalog(music_dir).find(key)
    if track is not None:
        return music_dir / track.path
    p = Path(key).expanduser()
    if p.is_file():
        return p
    raise MusicError(f"no track {key!r} in {catalog_path(music_dir)} and no such file")
```

- [ ] **Step 6: Run the tests**

Run: `uv run pytest tests/test_music.py -q`
Expected: PASS (`6 passed`)

- [ ] **Step 7: Commit**

```bash
git add editz/music.py tests/fakes.py tests/test_music.py
git commit -m "feat: music library catalog with scan and add"
```

---

### Task 13: Jamendo fetch

**Files:**
- Create: `editz/jamendo.py`
- Test: `tests/test_jamendo.py`

- [ ] **Step 1: Decisions**

- One search request, parameters as in the module docstring (`fuzzytags=<mood>`, `order=popularity_total`, `include=musicinfo`, `audiodlformat=mp32`). Jamendo has no BPM filter, so `--bpm lo-hi` maps the range's midpoint to Jamendo's `speed` bucket (< 80 verylow, < 100 low, < 120 medium, < 140 high, else veryhigh) and every download is analysed; a track whose BPM, double or half isn't in the range is deleted again.
- Tracks with `audiodownload_allowed: false` or no download URL are skipped, as are tracks already in the catalogue (by Jamendo id). Files go to `music/jamendo/<id>-<slug>.mp3` (downloaded to `.part`, then renamed). Entries get `source = "jamendo"`, the artist, the licence URL, Jamendo's genres, the requested mood plus the heuristic ones, and the `no-copyright` tag (the spec does no licence checks; the licence URL is kept for the user).
- HTTP is stdlib `urllib`; `get` and `fetch_file` are injected, so tests never touch the network.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_jamendo.py`:

```python
import json
from pathlib import Path

import pytest
from fakes import fake_analyse

from editz.jamendo import bpm_fits, fetch, parse_bpm_range, search_url, speed_bucket
from editz.music import MusicError


def test_jamendo_helpers():
    assert [speed_bucket(a, b) for a, b in ((60, 70), (90, 95), (100, 130), (125, 140), (150, 170))] == [
        "verylow", "low", "medium", "high", "veryhigh"]
    assert parse_bpm_range("100-130") == (100, 130)
    with pytest.raises(MusicError):
        parse_bpm_range("fast")
    assert bpm_fits(62, 110, 130) and bpm_fits(240, 110, 130) and not bpm_fits(90, 110, 130)
    url = search_url("KEY", "chill", 3, (100, 130))
    assert url.startswith("https://api.jamendo.com/v3.0/tracks/?client_id=KEY&format=json&limit=3")
    assert "fuzzytags=chill" in url and "speed=medium" in url and "audiodlformat=mp32" in url


RESULTS = {"headers": {"status": "success", "code": 0, "error_message": "", "results_count": 3}, "results": [
    {"id": "101", "name": "Morning Glow", "duration": 30, "artist_name": "Ann", "audiodownload": "https://dl/101",
     "audiodownload_allowed": True, "license_ccurl": "http://creativecommons.org/licenses/by/3.0/",
     "musicinfo": {"tags": {"genres": ["pop"], "vartags": ["happy"]}}},
    {"id": "102", "name": "Locked", "audiodownload": "", "audiodownload_allowed": False},
    {"id": "103", "name": "Too Slow", "audiodownload": "https://dl/103", "audiodownload_allowed": True},
]}


def test_fetch_downloads_filters_and_catalogues(tmp_path: Path):
    music = tmp_path / "music"
    urls, files = [], []

    def get(url):
        urls.append(url)
        return json.dumps(RESULTS).encode()

    def fetch_file(url, dest):
        files.append(url)
        dest.write_bytes(url.encode())

    def analyse(path, cache):
        bpm = 70.0 if "103" in path.name else 120.0
        return fake_analyse(bpm=bpm)(path, cache)

    added, skipped = fetch(music, "KEY", "chill", 3, (110, 130), get=get, fetch_file=fetch_file, analyse=analyse)
    (t,) = added
    assert (t.id, t.title, t.artist, t.source, t.jamendo_id, t.genre) == (
        "morning-glow", "Morning Glow", "Ann", "jamendo", "101", ["pop"])
    assert t.tags == ["no-copyright"] and "chill" in t.mood
    assert t.license_url.startswith("http://creativecommons.org")
    assert (music / "jamendo" / "101-morning-glow.mp3").exists()
    assert not (music / "jamendo" / "103-too-slow.mp3").exists()
    assert skipped == ["Locked: download not allowed", "Too Slow: 70 BPM is outside 110-130"]
    assert files == ["https://dl/101", "https://dl/103"]
    added, skipped = fetch(music, "KEY", "chill", 3, None, get=get, fetch_file=fetch_file, analyse=analyse)
    assert "Morning Glow: already in the library" in skipped


def test_fetch_errors(tmp_path: Path):
    with pytest.raises(MusicError, match="jamendo_client_id"):
        fetch(tmp_path, "", "chill")
    bad = json.dumps({"headers": {"status": "failed", "error_message": "Invalid client_id"}, "results": []})
    with pytest.raises(MusicError, match="Invalid client_id"):
        fetch(tmp_path, "KEY", "chill", get=lambda url: bad.encode())

    def offline(url):
        raise OSError("network unreachable")

    with pytest.raises(MusicError, match="network unreachable"):
        fetch(tmp_path, "KEY", "chill", get=offline)
```

- [ ] **Step 3: Run them to verify they fail**

Run: `uv run pytest tests/test_jamendo.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.jamendo'`

- [ ] **Step 4: Implement `editz/jamendo.py`**

Create `editz/jamendo.py`:

```python
"""editz music fetch: Creative Commons tracks from the Jamendo API v3.0 into music/jamendo/.

GET https://api.jamendo.com/v3.0/tracks/ with:
  client_id      from [music] jamendo_client_id (free at https://devportal.jamendo.com)
  format=json, limit=<n> (max 200), order=popularity_total
  fuzzytags=<mood>          OR-match on Jamendo's tags (e.g. chill, energetic, happy, epic)
  speed=<bucket>            only with --bpm: verylow <80, low <100, medium <120, high <140, veryhigh
  include=musicinfo         genres and vartags in the response
  audiodlformat=mp32        VBR mp3 download (the `audiodownload` URL)
Response: {"headers": {"status": "success"|"failed", "error_message", "results_count"}, "results": [
  {"id", "name", "duration", "artist_name", "audiodownload", "audiodownload_allowed", "license_ccurl",
   "musicinfo": {"tags": {"genres": [...], "vartags": [...]}}}]}
Tracks whose measured BPM (or its double/half) falls outside --bpm are deleted again.
"""
import json
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path

from editz.beats import beats_for
from editz.music import (
    Analyser, MusicError, Track, cache_dir, load_catalog, new_track, save_catalog, slug, unique_id,
)

API = "https://api.jamendo.com/v3.0/tracks/"
HttpGet = Callable[[str], bytes]
Download = Callable[[str, Path], None]


def http_get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=30) as r:  # noqa: S310 (fixed https URL)
        return r.read()


def download(url: str, dest: Path) -> None:
    part = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(url, timeout=120) as r, part.open("wb") as f:  # noqa: S310
        while chunk := r.read(1 << 16):
            f.write(chunk)
    part.replace(dest)


def speed_bucket(bpm_lo: float, bpm_hi: float) -> str:
    mid = (bpm_lo + bpm_hi) / 2
    for limit, name in ((80, "verylow"), (100, "low"), (120, "medium"), (140, "high")):
        if mid < limit:
            return name
    return "veryhigh"


def parse_bpm_range(text: str) -> tuple[float, float]:
    try:
        lo, hi = (float(x) for x in text.split("-"))
    except ValueError as e:
        raise MusicError(f"--bpm must look like 100-130, got {text!r}") from e
    if not 0 < lo <= hi:
        raise MusicError(f"--bpm range must be increasing and positive, got {text!r}")
    return lo, hi


def search_url(client_id: str, mood: str, limit: int, bpm: tuple[float, float] | None) -> str:
    params = {
        "client_id": client_id, "format": "json", "limit": str(limit), "order": "popularity_total",
        "fuzzytags": mood, "include": "musicinfo", "audiodlformat": "mp32",
    }
    if bpm:
        params["speed"] = speed_bucket(*bpm)
    return f"{API}?{urllib.parse.urlencode(params)}"


def bpm_fits(bpm: float, lo: float, hi: float) -> bool:
    return any(lo <= b <= hi for b in (bpm, bpm * 2, bpm / 2))


def fetch(
    music_dir: Path, client_id: str, mood: str, limit: int = 5, bpm: tuple[float, float] | None = None,
    get: HttpGet = http_get, fetch_file: Download = download, analyse: Analyser = beats_for,
) -> tuple[list[Track], list[str]]:
    """Download up to `limit` tracks for a mood. Returns (tracks added, skip messages)."""
    if not client_id:
        raise MusicError("set [music] jamendo_client_id in config.toml (free at https://devportal.jamendo.com)")
    try:
        data = json.loads(get(search_url(client_id, mood, limit, bpm)))
    except (OSError, ValueError) as e:
        raise MusicError(f"Jamendo request failed: {e}") from e
    headers = data.get("headers", {})
    if headers.get("status") != "success":
        raise MusicError(f"Jamendo error: {headers.get('error_message') or headers}")
    catalog = load_catalog(music_dir)
    known = {t.jamendo_id for t in catalog.tracks if t.jamendo_id}
    added: list[Track] = []
    skipped: list[str] = []
    for r in data.get("results", []):
        jid, name = str(r["id"]), r.get("name", str(r["id"]))
        if jid in known:
            skipped.append(f"{name}: already in the library")
            continue
        if not r.get("audiodownload_allowed") or not r.get("audiodownload"):
            skipped.append(f"{name}: download not allowed")
            continue
        dest = music_dir / "jamendo" / f"{jid}-{slug(name)}.mp3"
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            fetch_file(r["audiodownload"], dest)
        except OSError as e:
            skipped.append(f"{name}: download failed ({e})")
            continue
        info = analyse(dest, cache_dir(music_dir))
        if bpm and not bpm_fits(info.bpm, *bpm):
            dest.unlink()
            skipped.append(f"{name}: {info.bpm:g} BPM is outside {bpm[0]:g}-{bpm[1]:g}")
            continue
        tags = r.get("musicinfo", {}).get("tags", {})
        track = new_track(
            catalog, music_dir, dest, info, id=unique_id(catalog, slug(name)), title=name,
            artist=r.get("artist_name"), source="jamendo",
            jamendo_id=jid, license_url=r.get("license_ccurl"), genre=list(tags.get("genres", [])),
        )
        track.mood = sorted({mood, *track.mood})
        catalog.tracks.append(track)
        known.add(jid)
        added.append(track)
    save_catalog(music_dir, catalog)
    return added, skipped
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_jamendo.py -q`
Expected: PASS (`3 passed`)

- [ ] **Step 6: Commit**

```bash
git add editz/jamendo.py tests/test_jamendo.py
git commit -m "feat: fetch Creative Commons tracks from Jamendo"
```

---

### Task 14: `editz music scan|fetch|add` and `editz beats`

**Files:**
- Modify: `editz/cli.py`
- Test: `tests/test_cli_music.py`

- [ ] **Step 1: Write the failing CLI tests**

Create `tests/test_cli_music.py`:

```python
import json
from pathlib import Path

from media import click_track, needs_ffmpeg
from typer.testing import CliRunner

import editz.cli as cli
import editz.config as config_mod
from editz.cli import app

runner = CliRunner()


@needs_ffmpeg
def test_music_scan_add_and_beats(tmp_path: Path):
    music = config_mod.REPO_ROOT / "music"
    src = tmp_path / "Beat.mp3"
    click_track(src, bpm=120, seconds=8)
    result = runner.invoke(app, ["music", "add", str(src), "--trending", "--mood", "upbeat, happy",
                                 "--platforms", "shorts,tiktok"])
    assert result.exit_code == 0, result.output
    assert result.output.startswith("+ beat: ") and "[trending, upbeat, happy] on shorts, tiktok" in result.output
    assert (music / "trending" / "Beat.mp3").exists()
    result = runner.invoke(app, ["music", "scan"])
    assert result.exit_code == 0 and f"1 track(s) in {music / 'music.json'}" in result.output
    result = runner.invoke(app, ["beats", "beat"])
    assert result.exit_code == 0, result.output
    assert abs(json.loads(result.output)["bpm"] - 120) <= 2



def test_music_fetch_needs_client_id():
    result = runner.invoke(app, ["music", "fetch", "--mood", "chill"])
    assert result.exit_code == 1 and "jamendo_client_id" in result.output


def test_music_fetch_passes_config(monkeypatch, tmp_path: Path):
    cfg = tmp_path / "config.toml"
    cfg.write_text('[music]\njamendo_client_id = "KEY"\n')
    monkeypatch.setenv("EDITZ_CONFIG", str(cfg))
    seen = {}

    def fake(music_dir, client_id, mood, limit, bpm):
        seen.update(client_id=client_id, mood=mood, limit=limit, bpm=bpm)
        return [], ["X: download not allowed"]

    monkeypatch.setattr(cli, "jamendo_fetch", fake)
    result = runner.invoke(app, ["music", "fetch", "--mood", "epic", "--bpm", "90-110", "--limit", "2"])
    assert result.exit_code == 0, result.output
    assert seen == {"client_id": "KEY", "mood": "epic", "limit": 2, "bpm": (90.0, 110.0)}
    assert "skipped X: download not allowed" in result.output


def test_beats_unknown_track():
    result = runner.invoke(app, ["beats", "nope"])
    assert result.exit_code == 1 and "no track 'nope'" in result.output
```

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest tests/test_cli_music.py -q`
Expected: FAIL (`4 failed`): `No such command 'music'` / `No such command 'beats'` in the output assertions, and `AttributeError: <module 'editz.cli' …> has no attribute 'jamendo_fetch'`

- [ ] **Step 3: Wire the commands: imports**

In `editz/cli.py`, replace:

```python
from editz.candidates import CandidatesError, candidates_path, load_candidates, run_candidates
from editz.config import Config, SdkConfig, find_config_path, load_config, projects_root
```

with:

```python
from editz.beats import BeatsError, beats_for
from editz.candidates import CandidatesError, candidates_path, load_candidates, run_candidates
from editz.config import Config, SdkConfig, find_config_path, load_config, music_root, projects_root
```

Then replace:

```python
from editz.import_stitched import import_stitched
```

with:

```python
from editz.import_stitched import import_stitched
from editz.jamendo import fetch as jamendo_fetch
from editz.jamendo import parse_bpm_range
from editz.music import MusicError, Track, add_track, cache_dir, catalog_path, resolve_track, scan
```

- [ ] **Step 4: Wire the commands: the `music` group and `beats`**

Append to the end of `editz/cli.py`:

```python


music_app = typer.Typer(no_args_is_help=True, help="The music library: music/ + music/music.json.")
app.add_typer(music_app, name="music")


def _track_line(t: Track) -> str:
    where = f" on {', '.join(t.platforms)}" if t.platforms else ""
    return f"{t.id}: {t.bpm:g} BPM, {t.duration_s:g} s [{', '.join(t.tags + t.mood)}]{where}"


@music_app.command("scan")
def music_scan() -> None:
    """Analyse every audio file under music/ (BPM, beats, energy) and update music.json."""
    cfg, _ = _load_config()
    music = music_root(cfg)
    try:
        catalog, report = scan(music)
    except (BeatsError, MusicError) as e:
        raise _fail(str(e)) from e
    for tid in report.added:
        typer.echo(f"+ {_track_line(catalog.find(tid))}")
    for tid in report.updated:
        typer.echo(f"~ {tid}: re-analysed (file changed)")
    for tid in report.removed:
        typer.echo(f"- {tid}: file gone")
    typer.echo(f"{len(catalog.tracks)} track(s) in {catalog_path(music)}")


@music_app.command("fetch")
def music_fetch(
    mood: Annotated[str, typer.Option(help="Jamendo tag to match, e.g. chill, energetic, happy, epic.")],
    bpm: Annotated[str | None, typer.Option(help="BPM range, e.g. 100-130 (half/double time counts).")] = None,
    limit: Annotated[int, typer.Option(min=1, max=200, help="Tracks to request.")] = 5,
) -> None:
    """Download Creative Commons tracks from Jamendo into music/jamendo/ and catalogue them."""
    cfg, _ = _load_config()
    try:
        added, skipped = jamendo_fetch(music_root(cfg), cfg.music.jamendo_client_id, mood, limit,
                                       parse_bpm_range(bpm) if bpm else None)
    except (BeatsError, MusicError) as e:
        raise _fail(str(e)) from e
    for t in added:
        typer.echo(f"+ {_track_line(t)}  {t.title} by {t.artist}  {t.license_url}")
    for s in skipped:
        typer.echo(f"  skipped {s}")
    typer.echo(f"{len(added)} track(s) added")


@music_app.command("add")
def music_add(
    file: Annotated[Path, typer.Argument(help="An audio file (copied into music/ unless already there).")],
    trending: Annotated[bool, typer.Option(help="Tag as trending (copied into music/trending/).")] = False,
    mood: Annotated[str | None, typer.Option(help="Comma-separated mood tags, e.g. upbeat,happy.")] = None,
    title: Annotated[str | None, typer.Option(help="Display title.")] = None,
    platforms: Annotated[str | None, typer.Option(help="Comma-separated: reels, shorts, tiktok (default: any).")] = None,
) -> None:
    """Add one track to the library."""
    cfg, _ = _load_config()
    split = lambda s: [x.strip() for x in s.split(",") if x.strip()] if s else None  # noqa: E731
    try:
        track = add_track(music_root(cfg), file, trending=trending, mood=split(mood), title=title,
                          platforms=split(platforms))
    except (BeatsError, MusicError) as e:
        raise _fail(str(e)) from e
    typer.echo(f"+ {_track_line(track)}")


@app.command()
def beats(track: Annotated[str, typer.Argument(help="Catalogue id, path under music/, or any audio file.")]) -> None:
    """Print a track's beat grid, downbeats, phrases, drops and energy curve as JSON (cached; agent tool)."""
    cfg, _ = _load_config()
    music = music_root(cfg)
    try:
        info = beats_for(resolve_track(music, track), cache_dir(music))
    except (BeatsError, MusicError) as e:
        raise _fail(str(e)) from e
    typer.echo(info.model_dump_json(indent=2))
```

- [ ] **Step 5: Run the suite**

Run: `uv run pytest -q`
Expected: PASS (`268 passed, 4 skipped`)

- [ ] **Step 6: Try it on a click track**

Run:

```bash
uv run python -c "import sys; sys.path.insert(0, 'tests'); from pathlib import Path; from media import click_track; click_track(Path('/tmp/editz-click.mp3'))"
uv run editz beats /tmp/editz-click.mp3 | head -12
rm -f /tmp/editz-click.mp3
```

Expected: JSON starting `{`, `"version": 1`, `"sha256": "…"`, `"duration_s": 16.0`, `"bpm": 120.2`, then `"beats": [2.02, 2.531, 3.019, …` (librosa skips the first beats). The cache lands in the repo's `music/.cache/beats/` (gitignored).

- [ ] **Step 7: Commit**

```bash
git add editz/cli.py tests/test_cli_music.py
git commit -m "feat: editz music scan|fetch|add and editz beats"
```

---

### Task 15: Subject tracking core

**Files:**
- Create: `editz/track.py`
- Test: `tests/test_track.py`

- [ ] **Step 1: Decisions**

- Each sampled frame (`[track] fps` = 5) becomes 4 square flat views, yaw 0/90/180/−90 at 100° (`view_size` 640, YOLO's native size), rendered in **one** ffmpeg pass (`split=4` → `v360` ×4 → `hstack`) and streamed as raw BGR, so there is no per-frame process start and no temp files.
- Detections (cx, cy, w, h in view pixels) map back to yaw/pitch exactly (`flat_to_angles`); angular width/height are measured edge to edge through the box centre. The same object seen in two overlapping views is kept once: preferably the copy not cut by a view border, then the most confident.
- Tracking runs in an equirect "canvas" (3600×1800, 0.1° per pixel), so a track continues across view borders. The canvas seam is at yaw ±180°, behind the forward direction: a subject crossing it gets a new id (documented limitation).
- Only classes in `[track] classes` are kept (people, vehicles, boats, animals, board/ski gear, balls, kites). `primary` = the track with ≥ 3 samples maximising samples × mean confidence × √(mean angular area).
- `Detector` and `Tracker` are protocols. Unit tests use a bright-blob detector and a nearest-neighbour tracker on a synthetic moving box, so the geometry is tested for real without YOLO; Task 16 adds the real ones.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_track.py`:

```python
from pathlib import Path

import numpy as np
import pytest
from media import SID, install_proxy, moving_box_clip, needs_ffmpeg, new_project

from editz.config import Config, TrackConfig
from editz.fsutil import read_json, write_json
from editz.proxy import ProxyMeta, meta_path, proxy_path
from editz.track import (
    SubjectTrack, TrackError, TrackSample, merge_views, primary_track, run_track, to_canvas, views_for,
)
from editz.views import angles_to_flat


class BrightBlobDetector:
    """Stands in for YOLO: one 'box' detection around the bright pixels of each view."""

    names = {0: "box", 1: "other"}

    def __call__(self, images):
        out = []
        for img in images:
            ys, xs = np.nonzero(img[:, :, 1] > 200)
            if len(xs) < 4:
                out.append(np.zeros((0, 6), np.float32))
                continue
            x0, x1, y0, y1 = xs.min(), xs.max() + 1, ys.min(), ys.max() + 1
            out.append(np.array([[(x0 + x1) / 2, (y0 + y1) / 2, x1 - x0, y1 - y0, 0.9, 0]], np.float32))
        return out


class NearestTracker:
    """Stands in for ByteTrack: same id when the box is within 100 canvas px (10 deg) of a known track."""

    def __init__(self):
        self.last: dict[int, np.ndarray] = {}

    def update(self, dets):
        out = []
        for i, d in enumerate(dets):
            near = [tid for tid, p in self.last.items() if np.hypot(*(p - d[:2])) < 100]
            tid = near[0] if near else len(self.last) + 1
            self.last[tid] = d[:2].copy()
            out.append((tid, i))
        return out


CFG = Config(track=TrackConfig(fps=5.0, view_size=256, classes=["box"]))


def _project(tmp_path: Path, **box):
    project = new_project(tmp_path)
    install_proxy(project, SID, moving_box_clip(tmp_path / "box.mp4", **box))
    return project


def test_views_cover_the_horizon():
    views = views_for(TrackConfig())
    assert [v.yaw for v in views] == [0, 90, 180, -90] and all(v.fov == 100 for v in views)


def test_merge_views_dedupes_overlap():
    views = views_for(TrackConfig(view_size=200))
    # the same object at yaw 45 (inside both view 0 and view 90), plus another class at the same spot
    u0, v0 = angles_to_flat(views[0], 45, 0)
    u1, v1 = angles_to_flat(views[1], 45, 0)
    per_view = [np.array([[u0, v0, 20, 20, 0.6, 0], [u0, v0, 20, 20, 0.5, 1]], np.float32),
                np.array([[u1, v1, 20, 20, 0.8, 0]], np.float32), np.zeros((0, 6)), np.zeros((0, 6))]
    kept = merge_views(per_view, views)
    assert sorted((d["cls"], d["conf"]) for d in kept) == [(0, pytest.approx(0.8)), (1, pytest.approx(0.5))]
    assert all(d["yaw"] == pytest.approx(45, abs=0.01) for d in kept)


def test_to_canvas():
    rows = to_canvas([{"yaw": 0.0, "pitch": 0.0, "w_deg": 10.0, "h_deg": 5.0, "conf": 0.9, "cls": 2}])
    assert rows.tolist() == [[1800.0, 900.0, 100.0, 50.0, pytest.approx(0.9), 2.0]]
    assert to_canvas([]).shape == (0, 6)


def test_primary_track():
    s = lambda c: TrackSample(t=0, yaw=0, pitch=0, w_deg=10, h_deg=10, conf=c)  # noqa: E731
    tracks = [SubjectTrack(id=1, label="person", score=5.0, samples=[s(0.9)] * 2),
              SubjectTrack(id=2, label="person", score=3.0, samples=[s(0.5)] * 3)]
    assert primary_track(tracks) == 2  # id 1 is too short
    assert primary_track([]) is None


@needs_ffmpeg
def test_track_follows_moving_box(tmp_path: Path):
    project = _project(tmp_path)
    result, path = run_track(project, SID, CFG, detector=BrightBlobDetector(), tracker=NearestTracker())
    assert path == project.root / "tracks" / f"{SID}_0.00-4.00.json"
    assert read_json(path)["primary"] == result.primary == 1
    (track,) = result.tracks
    assert track.label == "box" and len(track.samples) == 20
    for s in track.samples:
        assert s.yaw == pytest.approx(-30 + 60 * s.t / 4, abs=2.0)
        assert s.pitch == pytest.approx(0, abs=1.0)
        assert s.w_deg == pytest.approx(15, abs=3)  # the box is 1/24 of 360 degrees wide


@needs_ffmpeg
def test_track_across_view_overlap_and_subrange(tmp_path: Path):
    project = _project(tmp_path, yaw_from=30, yaw_to=60)  # crosses the 40-50 deg overlap of views 0 and 90
    result, _ = run_track(project, SID, CFG, from_s=1.0, to_s=3.0, detector=BrightBlobDetector(),
                          tracker=NearestTracker())
    (track,) = result.tracks
    assert [s.t for s in track.samples] == [1.0, 1.2, 1.4, 1.6, 1.8, 2.0, 2.2, 2.4, 2.6, 2.8]
    assert all(s.yaw == pytest.approx(30 + 30 * s.t / 4, abs=2.0) for s in track.samples)


def test_track_rejects_bad_range(tmp_path: Path):
    project = new_project(tmp_path)
    write_json(meta_path(project, SID), ProxyMeta(source=SID, via="lrv", layout="equirect", width=960, height=480,
                                                  fps=10.0, duration_s=4.0).model_dump(mode="json"))
    proxy_path(project, SID).write_bytes(b"")
    with pytest.raises(TrackError, match="bad range"):
        run_track(project, SID, CFG, from_s=3.0, to_s=2.0, detector=BrightBlobDetector(), tracker=NearestTracker())
```

- [ ] **Step 3: Run them to verify they fail**

Run: `uv run pytest tests/test_track.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.track'`

- [ ] **Step 4: Implement `editz/track.py`**

Create `editz/track.py`:

```python
"""editz track: YOLO + ByteTrack on flat views of a proxy -> subject yaw/pitch over time (agent tool).

Each sampled frame is rendered as 4 square flat views (yaw 0/90/180/-90, 100 deg wide, so neighbours
overlap by 10 deg) in one ffmpeg pass. Detections are mapped back to yaw/pitch with the exact v360
projection (views.flat_to_angles); the same object seen in two overlapping views is kept once. The
tracker runs in an equirect "canvas" (0.1 deg per pixel), so one track can cross view borders. Its
seam is at yaw +-180, behind the camera's forward direction: a subject crossing it gets a new id.
"""
import math
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Literal, Protocol

import numpy as np
from pydantic import BaseModel, ConfigDict

from editz.config import Config, TrackConfig, models_root
from editz.ff import ffmpeg, iter_raw_frames
from editz.fsutil import write_json
from editz.project import Project
from editz.proxy import load_meta, proxy_path
from editz.views import View, flat_to_angles, wrap_yaw

VIEW_YAWS = (0.0, 90.0, 180.0, -90.0)
CANVAS_W, CANVAS_H = 3600, 1800  # tracker coordinates: 0.1 degree per pixel
MIN_SAMPLES = 3

Reader = Callable[[list[str], int], Iterator[bytes]]


class TrackError(Exception):
    pass


class Detector(Protocol):
    names: dict[int, str]

    def __call__(self, images: list[np.ndarray]) -> list[np.ndarray]:
        """Per BGR image: an (N, 6) array of cx, cy, w, h (pixels), conf, class id."""


class Tracker(Protocol):
    def update(self, dets: np.ndarray) -> list[tuple[int, int]]:
        """dets: (N, 6) cx, cy, w, h, conf, class in canvas pixels -> (track id, row index in dets)."""


class TrackSample(BaseModel):
    model_config = ConfigDict(extra="forbid")

    t: float
    yaw: float
    pitch: float
    w_deg: float
    h_deg: float
    conf: float


class SubjectTrack(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    label: str
    score: float
    samples: list[TrackSample]


class TrackFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    source: str
    from_s: float
    to_s: float
    fps: float
    model: str
    views: list[dict]
    tracks: list[SubjectTrack]
    primary: int | None  # id of the most prominent subject (longest x most confident x biggest)


def views_for(cfg: TrackConfig) -> list[View]:
    return [View(y, 0.0, cfg.view_fov, cfg.view_size, cfg.view_size) for y in VIEW_YAWS]


def frames_cmd(proxy: Path, from_s: float, to_s: float, fps: float, views: list[View]) -> list[str]:
    n = len(views)
    graph = f"[0:v]fps={fps:g},split={n}" + "".join(f"[s{i}]" for i in range(n)) + ";"
    graph += "".join(f"[s{i}]{v.v360()}[o{i}];" for i, v in enumerate(views))
    graph += "".join(f"[o{i}]" for i in range(n)) + f"hstack=inputs={n},format=bgr24[out]"
    return ffmpeg("-ss", f"{from_s:.3f}", "-t", f"{to_s - from_s:.3f}", "-i", str(proxy),
                  "-filter_complex", graph, "-map", "[out]", "-f", "rawvideo", "-")


def iter_view_frames(
    proxy: Path, from_s: float, to_s: float, fps: float, views: list[View], reader: Reader = iter_raw_frames
) -> Iterator[tuple[float, list[np.ndarray]]]:
    s = views[0].width
    for k, chunk in enumerate(reader(frames_cmd(proxy, from_s, to_s, fps, views), len(views) * s * s * 3)):
        strip = np.frombuffer(chunk, dtype=np.uint8).reshape(s, len(views) * s, 3)
        yield round(from_s + k / fps, 3), [strip[:, i * s:(i + 1) * s] for i in range(len(views))]


def to_angles(view: View, det: np.ndarray) -> tuple[float, float, float, float]:
    """(yaw, pitch) of the box centre and its angular width/height (edge to edge through the centre)."""
    cx, cy, w, h = (float(x) for x in det[:4])
    yaw, pitch = flat_to_angles(view, cx, cy)
    left, right = flat_to_angles(view, cx - w / 2, cy), flat_to_angles(view, cx + w / 2, cy)
    top, bottom = flat_to_angles(view, cx, cy - h / 2), flat_to_angles(view, cx, cy + h / 2)
    w_deg = abs(wrap_yaw(right[0] - left[0])) * math.cos(math.radians(pitch))
    return yaw, pitch, w_deg, abs(top[1] - bottom[1])


def angular_distance(a: dict, b: dict) -> float:
    dyaw = wrap_yaw(a["yaw"] - b["yaw"]) * math.cos(math.radians((a["pitch"] + b["pitch"]) / 2))
    return math.hypot(dyaw, a["pitch"] - b["pitch"])


def touches_border(view: View, det: np.ndarray, margin: float = 1.0) -> bool:
    cx, cy, w, h = (float(x) for x in det[:4])
    return (cx - w / 2 <= margin or cy - h / 2 <= margin
            or cx + w / 2 >= view.width - margin or cy + h / 2 >= view.height - margin)


def merge_views(per_view: list[np.ndarray], views: list[View]) -> list[dict]:
    """All views' detections in yaw/pitch. The same object seen in two overlapping views is kept once:
    preferably where it is not cut by the view border, then the most confident."""
    found = []
    for view, dets in zip(views, per_view):
        for d in dets:
            yaw, pitch, w_deg, h_deg = to_angles(view, d)
            found.append({"yaw": yaw, "pitch": pitch, "w_deg": w_deg, "h_deg": h_deg,
                          "conf": float(d[4]), "cls": int(d[5]), "clipped": touches_border(view, d)})
    kept: list[dict] = []
    for d in sorted(found, key=lambda d: (d["clipped"], -d["conf"])):
        if not any(k["cls"] == d["cls"] and angular_distance(k, d) < 0.5 * max(k["w_deg"], d["w_deg"]) for k in kept):
            kept.append(d)
    return kept


def to_canvas(dets: list[dict]) -> np.ndarray:
    rows = [[(d["yaw"] + 180) / 360 * CANVAS_W, (90 - d["pitch"]) / 180 * CANVAS_H,
             d["w_deg"] * CANVAS_W / 360, d["h_deg"] * CANVAS_H / 180, d["conf"], d["cls"]] for d in dets]
    return np.array(rows, dtype=np.float32).reshape(-1, 6)


def track_subjects(
    frames: Iterator[tuple[float, list[np.ndarray]]], views: list[View], detector: Detector, tracker: Tracker,
    classes: list[str],
) -> list[SubjectTrack]:
    wanted = {i for i, name in detector.names.items() if name in classes}
    samples: dict[int, list[TrackSample]] = {}
    labels: dict[int, str] = {}
    for t, images in frames:
        per_view = [d[np.isin(d[:, 5].astype(int), list(wanted))] if len(d) else d for d in detector(images)]
        dets = merge_views(per_view, views)
        for track_id, idx in tracker.update(to_canvas(dets)):
            d = dets[idx]
            samples.setdefault(track_id, []).append(TrackSample(
                t=t, yaw=round(d["yaw"], 2), pitch=round(d["pitch"], 2), w_deg=round(d["w_deg"], 2),
                h_deg=round(d["h_deg"], 2), conf=round(d["conf"], 3)))
            labels[track_id] = detector.names[d["cls"]]
    tracks = []
    for tid, ss in samples.items():
        size = float(np.mean([s.w_deg * s.h_deg for s in ss]))
        score = len(ss) * float(np.mean([s.conf for s in ss])) * math.sqrt(size)
        tracks.append(SubjectTrack(id=tid, label=labels[tid], score=round(score, 3), samples=ss))
    return sorted(tracks, key=lambda tr: -tr.score)


def primary_track(tracks: list[SubjectTrack]) -> int | None:
    long_enough = [t for t in tracks if len(t.samples) >= MIN_SAMPLES]
    return max(long_enough, key=lambda t: t.score).id if long_enough else None


def track_path(project: Project, source_id: str, from_s: float, to_s: float) -> Path:
    return project.root / "tracks" / f"{source_id}_{from_s:.2f}-{to_s:.2f}.json"


def run_track(
    project: Project, source_id: str, cfg: Config, from_s: float | None = None, to_s: float | None = None,
    detector: Detector | None = None, tracker: Tracker | None = None, reader: Reader = iter_raw_frames,
) -> tuple[TrackFile, Path]:
    project.source(source_id)
    meta = load_meta(project, source_id)
    a = 0.0 if from_s is None else from_s
    b = meta.duration_s if to_s is None else min(to_s, meta.duration_s)
    if not 0 <= a < b:
        raise TrackError(f"bad range {a:g}-{b:g}s for {source_id} (0-{meta.duration_s:g}s)")
    tc = cfg.track
    if detector is None or tracker is None:
        from editz.vision import ByteTracker, YoloDetector  # needs the `vision` extra

        detector = detector or YoloDetector(models_root(cfg) / tc.model, tc.conf, tc.view_size)
        tracker = tracker or ByteTracker(tc.fps)
    views = views_for(tc)
    tracks = track_subjects(iter_view_frames(proxy_path(project, source_id), a, b, tc.fps, views, reader),
                            views, detector, tracker, tc.classes)
    result = TrackFile(
        source=source_id, from_s=a, to_s=b, fps=tc.fps, model=tc.model,
        views=[{"yaw": v.yaw, "pitch": v.pitch, "fov": v.fov, "size": v.width} for v in views],
        tracks=tracks, primary=primary_track(tracks),
    )
    path = track_path(project, source_id, a, b)
    write_json(path, result.model_dump(mode="json"))
    return result, path
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_track.py -q`
Expected: PASS (`7 passed`)

- [ ] **Step 6: Commit**

```bash
git add editz/track.py tests/test_track.py
git commit -m "feat: subject tracking on four flat views of the proxy"
```

---

### Task 16: Vision extra and `editz track`

**Files:**
- Modify: `pyproject.toml` (via `uv add --optional`)
- Modify: `.gitignore`
- Create: `editz/vision.py`
- Modify: `editz/cli.py`
- Test: `tests/test_cli_track.py`
- Test: `tests/test_vision.py`

- [ ] **Step 1: Add the optional extra**

Run: `uv add --optional vision 'ultralytics==8.4.182' 'lap>=0.5.12'`
Expected: `pyproject.toml` gains `[project.optional-dependencies] vision = ["lap>=0.5.12", "ultralytics==8.4.182"]` and `uv.lock` resolves torch 2.14.1, torchvision, opencv-python, polars and friends. `uv add` also installs them into `.venv` (~2 minutes, ~1 GB on first download); a later plain `uv sync` removes them again, `uv sync --extra vision` keeps them.

- [ ] **Step 2: Register the test marker and ignore downloaded models**

In `pyproject.toml`, replace:

```toml
    "needs_video: needs a real X5 .insv clip in EDITZ_SAMPLE_INSV",
]
```

with:

```toml
    "needs_video: needs a real X5 .insv clip in EDITZ_SAMPLE_INSV",
    "vision: real YOLO + ByteTrack (set EDITZ_VISION_TESTS=1; needs `uv sync --extra vision`)",
]
```

Append to the end of `.gitignore`:

```
models/
```

- [ ] **Step 3: Write the failing CLI tests**

Create `tests/test_cli_track.py`:

```python
from pathlib import Path

from media import SID, cli_new
from typer.testing import CliRunner

import editz.cli as cli
from editz.cli import app
from editz.track import SubjectTrack, TrackFile, TrackSample
from editz.vision import VisionMissing

runner = CliRunner()


def test_track_prints_primary(tmp_path: Path, monkeypatch):
    cli_new(tmp_path)
    samples = [TrackSample(t=t, yaw=y, pitch=0, w_deg=10, h_deg=20, conf=0.9) for t, y in ((0, -10), (0.2, 5), (0.4, 12))]
    tf = TrackFile(source=SID, from_s=0, to_s=1, fps=5, model="yolo26n.pt", views=[], primary=7,
                   tracks=[SubjectTrack(id=7, label="person", score=3.0, samples=samples)])
    seen = {}

    def fake(project, sid, cfg, from_s, to_s):
        seen.update(sid=sid, from_s=from_s, to_s=to_s)
        return tf, tmp_path / "t.json"

    monkeypatch.setattr(cli, "run_track", fake)
    result = runner.invoke(app, ["track", "trip", SID, "--from", "1.5", "--to", "4"])
    assert result.exit_code == 0, result.output
    assert seen == {"sid": SID, "from_s": 1.5, "to_s": 4.0}
    assert "primary #7 person: 3 samples, yaw -10..12" in result.output


def test_track_without_vision_extra(tmp_path: Path, monkeypatch):
    cli_new(tmp_path)

    def missing(project, sid, cfg, from_s, to_s):
        raise VisionMissing("editz track needs the vision extra: run `uv sync --extra vision`")

    monkeypatch.setattr(cli, "run_track", missing)
    result = runner.invoke(app, ["track", "trip", SID])
    assert result.exit_code == 1 and "uv sync --extra vision" in result.output
```

- [ ] **Step 4: Run them to verify they fail**

Run: `uv run pytest tests/test_cli_track.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.vision'`

- [ ] **Step 5: Implement `editz/vision.py`**

Create `editz/vision.py`:

```python
"""The real detector and tracker behind `editz track`: ultralytics YOLO + its ByteTrack (CPU only).

Needs the optional extra: `uv sync --extra vision` (torch, ultralytics, lap). Weights are fetched by
ultralytics on first use into [paths] models_dir, and its settings file is kept there too
(YOLO_CONFIG_DIR), not in ~/Library. Note: ultralytics is AGPL-3.0.
"""
import os
from pathlib import Path
from types import SimpleNamespace

import numpy as np


class VisionMissing(Exception):
    pass


def _import_ultralytics(config_dir: Path) -> None:
    config_dir.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("YOLO_CONFIG_DIR", str(config_dir))
    try:
        import ultralytics  # noqa: F401
    except ImportError as e:
        raise VisionMissing("editz track needs the vision extra: run `uv sync --extra vision`") from e


class YoloDetector:
    def __init__(self, weights: Path, conf: float, imgsz: int):
        _import_ultralytics(weights.parent / "ultralytics")
        from ultralytics import YOLO

        self.model = YOLO(str(weights))
        self.names: dict[int, str] = dict(self.model.names)
        self.conf, self.imgsz = conf, imgsz

    def __call__(self, images: list[np.ndarray]) -> list[np.ndarray]:
        results = self.model.predict(list(images), imgsz=self.imgsz, conf=self.conf, device="cpu", verbose=False)
        out = []
        for r in results:
            b = r.boxes.cpu().numpy()
            rows = np.column_stack([b.xywh, b.conf, b.cls]) if len(b) else np.zeros((0, 6))
            out.append(rows.astype(np.float32))
        return out


class _Dets:
    """The minimal Results-like object ultralytics' BYTETracker.update() reads."""

    def __init__(self, xywh: np.ndarray, conf: np.ndarray, cls: np.ndarray):
        self.xywh, self.conf, self.cls = xywh, conf, cls

    def __len__(self) -> int:
        return len(self.conf)

    def __getitem__(self, mask) -> "_Dets":
        return _Dets(self.xywh[mask], self.conf[mask], self.cls[mask])


class ByteTracker:
    def __init__(self, fps: float):
        from ultralytics.trackers.byte_tracker import BYTETracker

        # ultralytics' cfg/trackers/bytetrack.yaml defaults; lost tracks are kept for 2 s.
        self.tracker = BYTETracker(SimpleNamespace(
            track_high_thresh=0.25, track_low_thresh=0.1, new_track_thresh=0.25,
            track_buffer=max(1, round(2 * fps)), match_thresh=0.8, fuse_score=True,
        ))

    def update(self, dets: np.ndarray) -> list[tuple[int, int]]:
        out = np.asarray(self.tracker.update(_Dets(dets[:, :4], dets[:, 4], dets[:, 5]))).reshape(-1, 8)
        return [(int(r[4]), int(r[7])) for r in out]
```

- [ ] **Step 6: Wire the command: imports**

In `editz/cli.py`, replace:

```python
from editz.telemetry import TelemetryError, run_telemetry
```

with:

```python
from editz.telemetry import TelemetryError, run_telemetry
from editz.track import TrackError, run_track
```

Then replace:

```python
from editz.views import View, parse_size, wrap_yaw
```

with:

```python
from editz.views import View, parse_size, wrap_yaw
from editz.vision import VisionMissing
```

- [ ] **Step 7: Wire the command: `track`**

Append to the end of `editz/cli.py`:

```python


@app.command()
def track(
    project_name: ProjectArg,
    source_id: Annotated[str, typer.Argument(help="Source id, as in project.json.")],
    from_s: Annotated[float | None, typer.Option("--from", min=0, help="Start, seconds (default 0).")] = None,
    to_s: Annotated[float | None, typer.Option("--to", min=0, help="End, seconds (default: clip end).")] = None,
) -> None:
    """Track subjects (YOLO + ByteTrack) on flat views of the proxy -> tracks/<id>_<from>-<to>.json (agent tool)."""
    cfg, project = _project(project_name)
    try:
        result, path = run_track(project, source_id, cfg, from_s, to_s)
    except (TrackError, ProxyError, ProjectError, FFmpegError, VisionMissing) as e:
        raise _fail(str(e)) from e
    typer.echo(str(path))
    main = next((t for t in result.tracks if t.id == result.primary), None)
    if main is None:
        typer.echo(f"no subject followed for 3+ samples in {result.from_s:g}-{result.to_s:g} s")
    else:
        yaws = [s.yaw for s in main.samples]
        typer.echo(f"primary #{main.id} {main.label}: {len(main.samples)} samples, yaw {min(yaws):g}..{max(yaws):g}")
```

- [ ] **Step 8: Run the suite**

Run: `uv run pytest -q`
Expected: PASS (`277 passed, 4 skipped`)

- [ ] **Step 9: Write the opt-in real test**

Create `tests/test_vision.py`:

```python
"""Opt-in: the real YOLO + ByteTrack path. EDITZ_VISION_TESTS=1 uv run --extra vision pytest -m vision -v

Needs the `vision` extra and network on first run (ultralytics downloads the weights into models/).
"""
import importlib.util
import os
import subprocess
from pathlib import Path

import pytest
from media import SID, VIDEO, needs_ffmpeg

from editz.config import Config, PathsConfig
from editz.fsutil import write_json
from editz.project import create_project
from editz.proxy import ProxyMeta, meta_path, proxy_path
from editz.track import run_track

REPO_MODELS = Path(__file__).resolve().parent.parent / "models"

pytestmark = [
    pytest.mark.vision,
    pytest.mark.skipif(os.environ.get("EDITZ_VISION_TESTS") != "1", reason="set EDITZ_VISION_TESTS=1"),
    pytest.mark.skipif(importlib.util.find_spec("ultralytics") is None, reason="needs `uv sync --extra vision`"),
    needs_ffmpeg,
]


def test_yolo_bytetrack_finds_people_in_a_projected_photo(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("YOLO_CONFIG_DIR", str(REPO_MODELS / "ultralytics"))  # before anything imports ultralytics
    bus = Path(importlib.util.find_spec("ultralytics").submodule_search_locations[0]) / "assets" / "bus.jpg"
    card = tmp_path / "card"
    card.mkdir()
    (card / VIDEO).write_bytes(b"x")
    project, _ = create_project(tmp_path / "projects", "trip", [card])
    proxy = proxy_path(project, SID)
    proxy.parent.mkdir(parents=True)
    # ultralytics' bus.jpg (810x1080) projected onto the sphere around yaw 40, 3 s long
    subprocess.run(["ffmpeg", "-v", "error", "-loop", "1", "-i", str(bus), "-t", "3", "-r", "10",
                    "-vf", "v360=flat:e:ih_fov=60:iv_fov=75.2:yaw=-40:w=1920:h=960,format=yuv420p", "-c:v", "libx264",
                    "-preset", "ultrafast", str(proxy)], check=True)
    write_json(meta_path(project, SID), ProxyMeta(source=SID, via="lrv", layout="equirect", width=1920, height=960,
                                                  fps=10.0, duration_s=3.0).model_dump(mode="json"))
    result, _ = run_track(project, SID, Config(paths=PathsConfig(models_dir=REPO_MODELS)))
    main = next(t for t in result.tracks if t.id == result.primary)
    assert main.label in {"person", "bus"}
    assert len(main.samples) >= 10
    assert all(abs(s.yaw - 40) < 25 for s in main.samples)
```

- [ ] **Step 10: Run it for real**

Run: `EDITZ_VISION_TESTS=1 uv run --extra vision pytest tests/test_vision.py -v`
Expected: `test_yolo_bytetrack_finds_people_in_a_projected_photo PASSED` (about 10 s the first time, including the 5.3 MB `yolo26n.pt` download into `models/`; about 3 s after). `ls models` shows `yolo26n.pt` and `ultralytics/`, and nothing new appears in `~/Library/Application Support/`.

- [ ] **Step 11: Check it is skipped by default**

Run: `uv run pytest tests/test_vision.py -q -rs`
Expected: `1 skipped` with reason `set EDITZ_VISION_TESTS=1`

- [ ] **Step 12: Commit**

```bash
git add pyproject.toml uv.lock .gitignore editz/vision.py editz/cli.py tests/test_cli_track.py tests/test_vision.py
git commit -m "feat: editz track with YOLO + ByteTrack (optional vision extra)"
```

---

### Task 17: `editz doctor` checks the analysis tools

**Files:**
- Modify: `editz/doctor.py`
- Modify: `editz/cli.py`
- Test: `tests/test_doctor.py`

- [ ] **Step 1: Write the failing tests**

In `tests/test_doctor.py`, replace:

```python
from editz.doctor import SHIM_VERSION_SCRIPT, run_checks
```

with:

```python
from editz.doctor import SHIM_VERSION_SCRIPT, analysis_checks, run_checks
```

Append to the end of `tests/test_doctor.py`:

```python


def test_analysis_checks_without_vision(tmp_path):
    checks = analysis_checks(tmp_path / "yolo26n.pt", find_spec=lambda name: object() if name == "librosa" else None)
    assert [(c.name, c.ok) for c in checks] == [("librosa", True), ("vision extra", True)]
    assert "uv sync --extra vision" in checks[1].detail


def test_analysis_checks_with_vision_and_missing_librosa(tmp_path):
    checks = analysis_checks(tmp_path / "yolo26n.pt", find_spec=lambda name: None if name == "librosa" else object())
    assert [(c.name, c.ok) for c in checks] == [("librosa", False), ("vision extra", True), ("YOLO weights", True)]
    assert "not downloaded yet" in checks[2].detail
```

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest tests/test_doctor.py -q`
Expected: FAIL with `ImportError: cannot import name 'analysis_checks' from 'editz.doctor'`

- [ ] **Step 3: Implement `analysis_checks()`**

In `editz/doctor.py`, replace:

```python
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
```

with:

```python
import importlib.util
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
```

Append to the end of `editz/doctor.py`:

```python


def analysis_checks(weights: Path, find_spec: Callable[[str], object | None] = importlib.util.find_spec) -> list[Check]:
    """Host-side analysis dependencies: librosa (required) and the optional `vision` extra."""
    has_librosa = find_spec("librosa") is not None
    checks = [Check("librosa", has_librosa, "" if has_librosa else "missing: run `uv sync`")]
    if find_spec("ultralytics") is None:
        checks.append(Check("vision extra", True, "not installed (optional, for `editz track`: uv sync --extra vision)"))
        return checks
    checks.append(Check("vision extra", True, "ultralytics installed"))
    detail = str(weights) if weights.exists() else f"{weights} not downloaded yet (fetched on the first `editz track`)"
    checks.append(Check("YOLO weights", True, detail))
    return checks
```

- [ ] **Step 4: Run the doctor tests**

Run: `uv run pytest tests/test_doctor.py -q`
Expected: PASS (`12 passed`)

- [ ] **Step 5: Show them in `editz doctor`**

In `editz/cli.py`, replace:

```python
from editz.config import Config, SdkConfig, find_config_path, load_config, music_root, projects_root
from editz.doctor import run_checks
```

with:

```python
from editz.config import (
    Config, SdkConfig, find_config_path, load_config, models_root, music_root, projects_root,
)
from editz.doctor import analysis_checks, run_checks
```

Then replace:

```python
    """Check the runtime, Rosetta, SDK image, ffmpeg and software GL."""
    cfg, path = _load_config()
    typer.echo(f"config: {path}" if path else "config: defaults (no config.toml found)")
    checks = run_checks(cfg.sdk)
```

with:

```python
    """Check the runtime, Rosetta, SDK image, ffmpeg, software GL, librosa and the vision extra."""
    cfg, path = _load_config()
    typer.echo(f"config: {path}" if path else "config: defaults (no config.toml found)")
    checks = run_checks(cfg.sdk) + analysis_checks(models_root(cfg) / cfg.track.model)
```

The vision checks are always `ok` (the extra is optional); their detail says what is missing.

- [ ] **Step 6: Run the suite**

Run: `uv run pytest -q`
Expected: PASS (`279 passed, 5 skipped`)

- [ ] **Step 7: Commit**

```bash
git add editz/doctor.py editz/cli.py tests/test_doctor.py
git commit -m "feat: doctor checks librosa and the vision extra"
```

---

### Task 18: End-to-end check on synthetic footage and wrap-up

**Files:**
- Modify: `docs/spike/2026-10-18-results.md`

- [ ] **Step 1: Full unit suite**

Run: `uv run pytest -q`
Expected: PASS (`279 passed, 5 skipped`)

- [ ] **Step 2: Walk a synthetic clip through the CLI**

This makes a fake card (a placeholder `.insv` plus a real dual-fisheye "LRV" made from the 12 s test pattern) and runs every new stage on it through the real CLI, with projects and music in `/tmp`.

Run:

```bash
mkdir -p /tmp/editz-e2e/card
uv run python -c "
import sys; sys.path.insert(0, 'tests')
from pathlib import Path
from media import LRV, VIDEO, dual_fisheye, equirect_clip
d = Path('/tmp/editz-e2e')
dual_fisheye(equirect_clip(d / 'eq.mp4', width=960), d / 'card' / LRV)
(d / 'card' / VIDEO).write_bytes(b'x')
"
printf '[paths]\nprojects_dir = "/tmp/editz-e2e/projects"\nmusic_dir = "/tmp/editz-e2e/music"\n[proxy]\nwidth = 960\n' > /tmp/editz-e2e/config.toml
export EDITZ_CONFIG=/tmp/editz-e2e/config.toml
uv run editz new trip /tmp/editz-e2e/card
uv run editz proxy trip
uv run editz preview-view trip VID_20261012_101500_007 -t 5 --yaw 30 --size 540x960
uv run editz candidates trip
uv run editz candidates trip
ls /tmp/editz-e2e/projects/trip /tmp/editz-e2e/projects/trip/keyframes/*
uv run editz doctor | tail -3
unset EDITZ_CONFIG
rm -rf /tmp/editz-e2e
```

Expected:
- `proxy`: `VID_20261012_101500_007: 960x480 10 fps 12 s (LRV dfisheye)` (after a progress line ending at `100%`).
- `preview-view`: prints `/tmp/editz-e2e/projects/trip/previews/VID_20261012_101500_007_t5.00_y30_p0_f90_540x960.png`.
- `candidates` (both runs, the second one from the existing file): `VID_20261012_101500_007: travel (median speed n/a, gyro variance n/a: below action thresholds); 2 window(s)`, then `#1 VID_20261012_101500_007-0005500  4-8 s  score 0.699  yaw -157.5` and `#2 VID_20261012_101500_007-0011500  10-12 s  score 0.206  yaw -157.5`, then `2 candidate(s) -> …/candidates.json`.
- `ls`: `analysis candidates.json keyframes previews project.json proxy sources status`, and `k1.jpg` … `k6.jpg` for the first candidate (`k1`–`k5` for the 2 s one).
- `doctor` ends with `[ok  ] librosa` and the `vision extra` line (plus `YOLO weights` when the extra is installed).

- [ ] **Step 3: Record what to verify on the first real clip**

Append to the end of `docs/spike/2026-10-18-results.md`:

```markdown

## Plan 2b: verify on the first real X5 clip

Plan 2b (analysis) was built and tested on synthetic footage only. On the first real `.insv` + LRV:

- **LRV layout:** `ffprobe` the LRV (streams, size); check `editz proxy` picks the right `lrv_layout`, then
  `editz preview-view <p> <id> -t 5 --yaw 90` and `--yaw -90` (the lens seams): if they don't line up, tune
  `[proxy] fisheye_fov` (assumed 193) and, if the image is rotated or mirrored, `lrv_v360_extra`.
- **Front direction:** compare an LRV proxy with an SDK proxy of the same clip (`editz proxy --force` after
  removing the LRV link) at yaw 0; set `[proxy] lrv_yaw` so they match.
- **Telemetry units:** `analysis/<id>.signals.json` gyro should be ~0.1–1 rad/s for handheld walking, and the
  burst of a jump should land at the right second; check GPS speed against the known pace, and whether GPS
  timestamps are epoch (then `golden_basis` is `sun`).
- **SDK proxy speed:** time `editz proxy` without an LRV (TEMPLATE, every 3rd frame); if too slow, consider an
  `output_video` mode in `ins-stitch-frames`.
- **Orientation vs FlowState:** yaw from proxies (unstabilised) vs final FlowState stitches; see Plan 2b's spec gap 1.
```

- [ ] **Step 4: Commit**

```bash
git add docs/spike/2026-10-18-results.md
git commit -m "docs: what plan 2b must verify on a real clip"
```

---

## Self-Review

**Spec coverage (Plan 2b scope):**

| Requirement | Task |
| --- | --- |
| `editz proxy`: LRV → ffmpeg `v360` dual-fisheye → equirect 1920×960; no LRV → MediaSDK TEMPLATE at 1920×960 → `proxy/` | 4, 5 |
| LRV layout auto-detect + `[proxy] lrv_layout` override | 4 (`detect_layout`, `lrv_filter`), 1 (config) |
| `editz preview-view` (yaw/pitch/fov at time t, agent tool) | 3 (`View`), 5 |
| Per-second score `w_gyro·gyro_energy + w_speed·gps_speed_peak + w_scene·scene_change + w_look·exposure_colour_appeal`, smoothed, peak-picked | 7, 8, 9 |
| Default weights travel `{0.15, 0.15, 0.30, 0.40}`, action `{0.35, 0.25, 0.20, 0.20}`, set in `config.toml` | 1, 8 |
| Content type per clip from telemetry (sustained speed or gyro variance above a threshold → action) | 8 (`classify`) |
| 2–8 s windows, 4–6 flat keyframes each, top 40 across all sources → `candidates.json` | 8, 9 |
| Golden hour from exposure/white balance + GPS timestamp; degrades without GPS | 6 (`sun`), 7 (warmth/luma), 9 (`golden_hour`) |
| `editz music scan` (BPM, beat grid, energy curve, duration, mood/genre tags, `trending`/`no-copyright`) → `music/music.json` | 11, 12, 14 |
| `editz music fetch --mood <mood> [--bpm <range>]` from Jamendo (client id in `config.toml`) | 13, 14 |
| `editz music add <file> --trending`, `music/trending/`; per-platform `platforms` (`reels`/`shorts`/`tiktok`, empty = any) | 12, 14 |
| `editz beats` (beat grid + energy curve for one track, cached; agent tool) | 11, 14 |
| `editz track`: YOLO + ByteTrack on proxy frames → subject yaw/pitch over time (agent tool) | 15, 16 |
| `editz doctor` checks librosa and models | 17 |
| Stage status files and skip-if-exists for `proxy`, `candidates` | 5, 10 |
| Unit tests without media/models; golden tests (frame count, duration, resolution) on footage | every task; synthetic footage in 2 |

**Placeholder scan:** none. Every code step has full content; the only `<…>` left are user-supplied names in the verification checklist (`<p>`, `<id>`).

**Type/name consistency (checked by the replay):** `ProxyMeta`/`load_meta`/`proxy_path` (Task 4) feed `preview.py`, `candidates.py` and `track.py`. `View.v360()` is the only filter string used for flat views (keyframes, previews, tracking). `Telemetry`/`FrameSeries` (Task 7) are what `scoring.classify` and `candidates.golden_hour` read. `Window` (Task 8) is what `candidates` and the keyframe/golden helpers take. `BeatInfo` (Task 11) is what `music.new_track`, `jamendo.fetch` and `tests/fakes.py` build on. `Config` sections (Task 1) are read as `cfg.proxy`, `cfg.candidates`, `cfg.music.jamendo_client_id`, `cfg.track`, `music_root`, `models_root`.

**Deviations from the spec (deliberate):**
1. Missing signals (no telemetry, no GPS fix) are dropped and the remaining weights rescaled to sum to 1, instead of contributing 0 (Task 8). Without this, every clip without GPS would rank 15–25% lower.
2. Gyro is normalised by the project-wide 95th percentile (floored at 1 rad/s) because its unit and range are unverified; speed and scene use fixed full-scale values (20 m/s, scdet 25).
3. The proxy without an LRV is the SDK's TEMPLATE frames at 10 fps, encoded by ffmpeg, not a full-rate SDK MP4 (Task 4's reasoning).
4. Golden hour uses the warmth and luma of the proxy frames as the "white balance and exposure" signal: InsMetaDataSDK (as wrapped by Plan 2a) exposes shutter speed but no white balance.
5. Synthetic ffmpeg footage replaces the spec's 10 s Git LFS X5 sample for the golden tests (none exists yet).

**Spec gaps / questions found while planning:**
1. **Proxy yaw vs final stitch yaw.** LRV and SDK proxies are unstabilised (camera frame). Plan 2a's `StitchParams` defaults to FlowState on, which levels the horizon and smooths heading, so Scout's best yaw/pitch, `editz track` angles and Cameraman keyframes measured on proxies can be off on the final frames (pitch/roll by the camera's tilt, yaw by shake). Options for Plan 2d/3: stitch finals with `direction_lock` off and treat proxy yaw as approximate; or rotate proxy angles by the gyro-integrated orientation; or make proxies through the SDK with FlowState too (slow, and not possible for LRV proxies). Needs a decision once a real clip shows the size of the error.
2. **LRV front direction.** Which fisheye circle is the front lens, and whether yaw 0 of an LRV proxy matches yaw 0 of an SDK stitch, is unknown (`[proxy] lrv_yaw`).
3. **"Golden hour from exposure and white-balance data".** The SDK's exposure stream is only shutter speed; there is no white balance in Plan 2a's telemetry. If InsMetaDataSDK exposes white balance elsewhere, `ins-telemetry` could add it.
4. **Track scope.** The spec says `editz track` gives "subject yaw/pitch over time"; it doesn't say how to pick the subject. This plan returns every track plus a `primary` heuristic; the Cameraman may need a `--near <yaw>` hint later.
5. **`fov` meaning.** The spec doesn't define whether `fov` in `camera.json` is horizontal, vertical or diagonal. This plan defines it as horizontal everywhere (`views.View`); Plan 2d's reframe should reuse `View`.
6. **Music mood vocabulary.** The spec lists moods for fonts (bold, energetic, elegant, calm, playful, adventurous, minimal) but not for music. This plan's heuristic uses energetic/upbeat/chill/calm/dramatic plus whatever Jamendo tag was fetched; the Director must read free-form moods.
7. **Licences.** The spec says no licensing checks; Jamendo tracks keep their `license_url` (some are NonCommercial). Worth surfacing at checkpoint 1 if videos are monetised.
8. **Platforms.** editz targets short-form vertical video in general (Reels, Shorts, TikTok). This plan hard-codes nothing platform-specific; the only platform data is the music catalogue's optional `platforms` list. Safe zones, durations and export presets belong in Plan 2d's `[platforms.<name>]` config tables.
9. **ultralytics is AGPL-3.0.** Fine for local personal use; worth knowing before distributing editz.
