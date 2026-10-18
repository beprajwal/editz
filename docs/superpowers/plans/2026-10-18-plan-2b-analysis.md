# Plan 2b: Analysis (proxy, candidates, beats, music, track) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give every project the analysis stages the agents work from:
- `editz proxy`: 1920×960 equirect proxies.
- `editz preview-view`: a flat still at any yaw/pitch/fov.
- `editz candidates`: the top 40 scored 2–8 s windows across all sources, with 4–6 keyframes each.
- The music library: `editz music scan|fetch|add` and `editz beats`.
- `editz track`: subject yaw/pitch over time, from YOLO + ByteTrack, on a proxy or on final stitched frames.

**Architecture:** Everything here runs on the Mac and builds on Plan 2a: the project folder, manifest, `source_dir()` paths, status files, telemetry parquet, probe, stitch cache and shims.
- ffmpeg does all pixel work: `v360` for every projection, `scdet` and `signalstats` for frame statistics.
- A pure-numpy scoring module turns telemetry and frame statistics into per-second scores and windows.
- librosa analyses audio.
- ultralytics YOLO + ByteTrack (an optional `vision` extra) tracks subjects on four flat views.
- Outputs that later stages read (proxies, candidates) are published as immutable generations behind one atomically written manifest, and they carry provenance fingerprints, so a re-run reuses only what is still valid.
- Every subprocess and network call goes through an injected runner. Synthetic footage made with ffmpeg (`tests/media.py`) stands in for X5 clips, so the whole suite runs without real footage, a container or the network.

**Tech Stack:** Python 3.12, typer, pydantic v2, numpy 2.x, pyarrow, librosa 1.0.0 (numba 0.68 / llvmlite 0.50), ffmpeg 9.0.1 (Homebrew, VideoToolbox), ultralytics 8.4.182 + torch 2.14.1 + lap 0.5.13 (optional `vision` extra, CPU), Jamendo API v3.0, pytest.

---

## Coordinate contract (decided; binding for Plans 2d and 3)

> **Angles measured on a proxy are scouting hints only.** Proxies (LRV, `.insv` or SDK TEMPLATE) are unstabilised camera-frame views. Final frames are stitched by MediaSDK with FlowState (horizon levelling, smoothed heading; Plan 2a's default), so proxy yaw/pitch do **not** carry over to them: roll and pitch differ by the camera's tilt, and yaw by shake.
> - **Scouting** (Scout, candidate keyframes, Director intent, rough Cameraman hints) may use proxy-space angles: `editz track <project> <source-id>` writes `"space": "proxy"`.
> - **Authoritative camera paths** are computed by the Cameraman on low-res samples of the **final stitched range**: `editz track <project> --stitched <key>` reads a Plan 2a `stitched/<key>/` entry (SDK frames, or an imported Studio clip) and writes `"space": "stitched"` plus the stabilisation that produced those pixels (`{"by": "mediasdk", "stitch_type", "flowstate", "direction_lock"}`, or the import's provenance). Times are always source seconds.
> - **Plan 2d's reframe must only consume `space: "stitched"` angles.** Plan 3's Cameraman stitches a low-res FlowState preview of the chosen range first (Plan 2a `stitch-frames` with small `output_width`), tracks on it, and writes camera.json from that.
> - Still to do once a real clip exists: an acceptance test on a tilted, rotating real clip that checks a subject tracked on the stitched range stays framed after reframing. It is in Task 20's checklist.

---

**Facts this plan relies on.** Checked on this Mac on 2026-10-18. "Real X5 file" means `~/Movies/editz/samples/downloaded/VID_20250416_143628_00_005.insv` (never copied into a repo).

**Real X5 file, main `.insv`** (it is NOT an LRV):
- One file holds **two HEVC 3840×3840 @ 25 fps video streams (611 frames each), one per lens, plus AAC**, 24.44 s long. Each stream is one fisheye circle filling its square: stream 0 faces the bike's dash and stream 1 faces the rider. There is no LRV for this file.
- `ffmpeg [0:v:0][0:v:1]hstack,v360=input=dfisheye:output=e:ih_fov=193:iv_fov=193` produces a coherent equirect: the sun, the road and the grass continue across both seams. Mirroring stream 1 first (`hflip`) makes it clearly worse, so ffmpeg's `dfisheye` already expects the back lens as the X5 stores it. This is a **visual sanity check, not a FOV calibration**: 193° and the yaw offset stay assumptions.
- Host ffmpeg makes the 1920×960 proxy straight from this file in **11 s with `-hwaccel videotoolbox`** (30 s in software) for 24.44 s of footage.
- **SDK TEMPLATE through 2a's `ins-stitch-frames`:**
  - A job with many single-frame ranges (`[[0,1],[3,4],…]`) works, and outputs 1920×960 JPGs **named by unpadded frame index** (`0.jpg`, `3.jpg`, `6.jpg`; 2a's `frame_files()` natural-sorts them).
  - It costs **~1 s per source frame decoded, whatever the stride**: 50 kept frames out of 150 took 146 s, and 3 out of 7 took 5.6 s. A no-LRV SDK proxy is therefore ~25× slower than real time.
- **Telemetry (2a's `ins-telemetry`):**
  - Camera `Insta360 X5`, firmware `v0.8.50_build1`, no GPS.
  - Gyro: 24,816 samples at 1 kHz, timestamps 1823976 … 26547507. Exposure: 618 samples at 25 Hz from 1833394. `first_timestamp` = 2033409.
  - So **gyro, exposure and `first_timestamp` share one microsecond clock**, with 0.209 s of gyro pre-roll before video t = 0, **despite metaData.h's "return ms"** for `GetFirstTimeStamp` and common.h's "in milliseconds" for exposure.
  - Gyro magnitudes on a motorbike ride: p50 0.55, p99 1.91, max 2.43 (rad/s scale). Per-second RMS from `load_telemetry`: 0.36–1.21; variance 0.15.
  - The `.insp` photo from the spike (fw `v1.1.22_build1`) is consistent with this: `first_timestamp` 6098934 lies inside its µs gyro span.

**InsMetaDataSDK 2.0.2 headers** (read from the `editz-sdk:3.1.5` image):
- `ExposureDataItem.timestamp` is "in milliseconds".
- `GpsDataItem.timestampMs` has the comment "in seconds" (contradictory).
- `GyroDataItem.timestamp` has no unit.
- `RawTimelapseItem.timestamp` is "in milliseconds".
- `GetFirstTimeStamp()` is "used for GyroData", "\return ms".
- Where these disagree with the real file, the real file wins for the X5 (Task 2).

**ffmpeg `v360` conventions** (ffmpeg 9.0.1):
- In `v360=e:flat`, yaw 0 is the equirect's centre column, **+yaw looks right** and **+pitch looks up**.
- A 4 px dot drawn at a known yaw/pitch lands within 0.5° of where Task 4's maths predicts, including across the ±180° seam.
- `h_fov` and `v_fov` are independent, so `views.py` derives `v_fov` from the aspect.
- `v360=e:dfisheye` followed by `v360=dfisheye:e` at the same FOV reproduces the horizon band (mean abs luma difference 1.2/255).
- `dfisheye` output fills the corners outside the circles, and `alpha_mask` doesn't help, so synthetic fisheyes are masked with `geq`.
- `scdet=t=0,signalstats,metadata=print:file=-` prints per-frame `lavfi.scd.score` (0–100; 32 at a hard cut) and `lavfi.signalstats.*`, even at `-loglevel error`.
- In `drawbox`, `t` is the thickness, not time (moving boxes use `overlay`).
- The image2 demuxer with `-framerate` gives exact frame times, while the concat demuxer quantises image durations to 1/25 s (0.08/0.12 jitter at 10 fps). Stitched frames are therefore fed through numbered symlinks.

**Libraries and services:**
- **librosa 1.0.0** installs on Python 3.12. On a 120 BPM click, `beat_track` gives beats 0.49–0.51 s apart but a tempo of 117.45, and beat times are quantised to the 23 ms hop. A median over 8-beat spans gives 120.2.
- **ultralytics 8.4.182:**
  - Defaults to `yolo26n.pt` (5.3 MB, fetched into the path given to `YOLO()`).
  - `BYTETracker(args).update(results)` takes any object with `xywh`, `conf` and `cls` arrays and boolean indexing. It returns `[x1, y1, x2, y2, id, score, cls, idx]` rows, or shape `(0,)` when empty.
  - It needs `lap`.
  - It writes `~/Library/Application Support/Ultralytics/` unless `YOLO_CONFIG_DIR` is set before the import.
  - It is AGPL-3.0.
- **Jamendo** `GET https://api.jamendo.com/v3.0/tracks/` (developer.jamendo.com):
  - Request: `client_id`, `format`, `limit` (≤ 200), `order`, `fuzzytags`/`tags`, `speed` (`verylow…veryhigh`), `include=musicinfo`, `audiodlformat=mp32`. There is no BPM filter.
  - Each result: `id`, `name`, `artist_name`, `audiodownload` (empty if not allowed), `audiodownload_allowed`, `license_ccurl`, `musicinfo.tags`. The envelope is `{"headers": {"status", "error_message"}, "results"}`.
- **Sun elevation:** Task 8's almanac formulas match `astral` 3.2 to 0.01° at four places and times (astral is not a dependency).

**Plan 2a, as merged on `main` @ 3dd1b8b:**
- `project.source_dir(root, kind, id)`: every per-source path. Ids match `^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$`. The base is resolved but the leaf is not (a symlinked leaf is refused), so paths under it start with the resolved base (`/private/tmp/...` on macOS).
- `require_probe()` needs `probe.inputs == sorted(source.files)`.
- Stitch jobs take explicit `frame_ranges`, and `build_shim_job()` accepts several ranges.
- Stitched `result.json` carries `kind: "frames" | "video"`, `files`, `frame_ranges` and `frame_map` (`[{"file", "frame"}]`, `mapping: by-name`), and `cached_result()` checks that the artifacts exist.
- `telemetry.py` writes per-source parquet plus `summary.json` (with `inputs` and `warnings`). Task 2 replaces its `PARQUET_METADATA = {"unit": "raw-sdk"}`.
- Containers are only ever started through 2a's runners: `build_run_cmd` (always `--name editz-<id>`) and `run_streaming` (runtime-level signal escalation, because apple/container 1.5.0 doesn't forward client signals, upstream #1941). No code here calls `container`/`docker` directly.

**How this plan was checked:**
- On a copy of `main` @ 3dd1b8b, i.e. Plan 2a as merged (257 passed, 10 skipped), every task was replayed in order. Each "verify it fails" step failed as shown, each "verify it passes" step passed, and the counts are the real ones (406 passed, 12 skipped at the end).
- The reviewer's adversarial tests are ported into the plan's tests (B1–B6, B3b–B3d).
- The opt-in real-YOLO test and the opt-in real-sample test (`EDITZ_SAMPLE_INSV`, the X5 file) passed, and Task 20's CLI walk-through printed what it shows.
- If `main` moves before execution, re-check the `replace:` anchors in Tasks 1, 2, 7, 12, 16, 18 and 19: they quote its current text.

**Assumptions (flagged; change them here if wrong):**
1. **LRV layout (unverified: no LRV exists here).** `[proxy] layout = "auto"` samples frames at 10/30/50/70/90% of the clip. Black or blank frames abstain, and the rest must agree. Otherwise the error asks for `[proxy] layout`.
   - Two equal streams → `two_streams`. This is how the real X5 *main* file stores its lenses; an LRV may or may not do the same.
   - 2:1 with black corners → `dfisheye`.
   - 2:1 without black corners → `equirect`.
   - 1:2 → `dfisheye_tb`.
   - Per-lens FOV 193° (`fisheye_fov`) and yaw offset 0 (`yaw`) are assumptions; `v360_extra` handles rotated or mirrored circles.
   - Known limitation (reviewed, not fixed): the layout vote treats a frame as blank only when its luma std is < 4, so a night clip whose frames are all dark but not flat can vote `dfisheye` on an equirect LRV (or the reverse). Set `[proxy] layout` for night footage.
2. **Non-X5 telemetry.** For other cameras or firmware, the header units apply, with inference only where the headers are silent or contradictory (cadence, never coverage), and an alignment check of `first_timestamp` against the gyro clock (Task 8). X5 GPS units are unverified (the real file has no GPS).
3. **Proxy time = source time.** True for `.insv` proxies (same file). For LRV proxies it is assumed. SDK proxies keep every n-th frame at `fps / n`.
4. **No-LRV proxies come from the `.insv` by default.** This uses ffmpeg geometry, not the SDK's calibration. That is fine for scouting under the coordinate contract; `[proxy] no_lrv = "sdk"` restores the spec's TEMPLATE stitch.
5. **Golden hour** = sun elevation between −4° and +6° at the clip's GPS fix, when GPS gives UTC. Otherwise it is warm light (mean V−U ≥ 0.03) at moderate exposure (luma 15–65%) over the window.

**Out of scope (later plans):**
- Plan 2c: looks, LUTs, fonts, text.
- Plan 2d: reframe, grade, compose, export, and `[platforms.<name>]` tables (safe zones, durations, export presets).
- Plan 3: the agents and `editz run`.

editz targets short-form vertical video in general (Reels, Shorts, TikTok); nothing here is platform-specific except the music catalogue's optional `platforms` list.

---

## File Structure

```
editz/
  config.py       # MODIFY: [paths] music_dir/models_dir, [proxy], [candidates] (+ travel/action weights), [music], [track]
  telemetry.py    # MODIFY (Plan 2a's): timestamp units with provenance (verified X5 table, else SDK headers)
  cli.py          # MODIFY: proxy, preview-view, candidates, music scan|fetch|add, beats, track; doctor gains analysis checks
  doctor.py       # MODIFY: analysis_checks() (librosa, vision extra, YOLO weights)
  ff.py           # NEW: ffmpeg argv/runner helpers, binary-stdout runner, ffprobe video streams, grey frames, raw frame streaming
  views.py        # NEW: View (yaw/pitch/fov/size) -> v360 filter; exact flat <-> sphere <-> equirect maths
  generations.py  # NEW: gen-<n>/ + current.json publishing (the one commit point), safe discard and cleanup
  proxy.py        # NEW: LRV/.insv layout detection + v360, or SDK TEMPLATE frames; provenance fingerprint; generations
  preview.py      # NEW: preview-view: one flat view of a proxy at time t -> previews/<id>/*.png
  timebase.py     # NEW: unit resolution (verified/declared/cadence), origin validation, video-relative seconds
  sun.py          # NEW: solar elevation from lat/lon/UTC
  signals.py      # NEW: per-second gyro energy, GPS speed peak (aligned only); scene change, look appeal, warmth, luma
  scoring.py      # NEW: content type, weight renormalisation, smoothing, peak-picked windows (pure numpy)
  candidates.py   # NEW: CandidatesFile + fingerprint, per-source signal cache, golden hour, active yaw, keyframes, generations
  beats.py        # NEW: ffmpeg decode + librosa: bpm, beats, downbeats, phrases, drops, energy; cache by sha256
  music.py        # NEW: music/music.json catalog: scan, add, platforms, mood heuristic, track lookup
  jamendo.py      # NEW: Jamendo v3.0 search + download + BPM filter into music/jamendo/
  track.py        # NEW: coordinate contract; proxy or stitched input; 4 flat views -> yaw/pitch -> tracker -> tracks/<id>/
  vision.py       # NEW: YoloDetector + ByteTracker adapters over ultralytics (optional `vision` extra)
tests/
  media.py        # NEW: synthetic equirect/dual-fisheye/two-stream .insv/moving-box clips, click track, X5-like telemetry, helpers
  fakes.py        # NEW: fake beat analyser for music tests
  test_ff.py test_views.py test_generations.py test_proxy.py test_preview.py test_cli_proxy.py test_timebase_sun.py
  test_signals.py test_scoring.py test_candidates.py test_cli_candidates.py test_beats.py test_music.py test_jamendo.py
  test_cli_music.py test_track.py test_cli_track.py           # NEW
  test_vision.py test_real_sample.py                          # NEW (opt-in: EDITZ_VISION_TESTS=1 / EDITZ_SAMPLE_INSV)
  test_config.py test_telemetry.py test_doctor.py             # MODIFY
pyproject.toml    # MODIFY: numpy, librosa; optional extra `vision` (ultralytics, lap); pytest marker `vision`
config.toml       # MODIFY: commented [paths]/[proxy]/[candidates]/[music]/[track] keys
.gitignore        # MODIFY: models/
docs/spike/2026-10-18-results.md  # MODIFY: Plan 2b's verified facts and what still needs a real clip
```

**Boundaries:**
- `views.py` is the only place that knows projection maths. Every flat render goes through `View.v360()`, so Plan 2d's reframe can reuse the same yaw/pitch/fov meaning.
- `timebase.py` is the only place that turns telemetry timestamps into video time.
- `generations.py` is the only place that publishes outputs.
- `scoring.py` is pure numpy.
- `candidates.py`, `proxy.py`, `track.py`, `music.py` and `jamendo.py` take injected runners and return data. `cli.py` only wires and prints.
- ultralytics is imported only inside `vision.py`, and only when `editz track` runs without injected fakes.

**Project layout added by this plan** (every `<id>` path goes through Plan 2a's `source_dir()`):

```
projects/<name>/
  proxy/<id>/current.json + gen-<n>/{proxy.mp4,meta.json}   # meta: source, via (lrv|insv|sdk), layout, size, fps,
                                                            #   duration_s, stride, fingerprint (provenance)
  analysis/<id>/frames.json      # cached per-frame scdet/signalstats of the proxy (keyed by proxy size+mtime+fps)
  analysis/<id>/signals.json     # cached per-source signals, own fingerprint (proxy + telemetry + analysis config)
  analysis/<id>/scores.json      # per-second signals, score and smoothed score of the last run (for tuning)
  candidates/current.json + gen-<n>/{candidates.json, keyframes/<candidate id>/k1..k6.jpg}
                                 # candidates.json: {"version":2,"fingerprint","sources":[...],"candidates":[...]};
                                 #   keyframe paths are relative to the project folder; read via load_candidates()
  previews/<id>/<id>_t<t>_y<yaw>_p<pitch>_f<fov>_<W>x<H>.png
  tracks/<id>/{proxy-proxy|stitched-<key>}_<from>-<to>.json   # {"version":2,"space","input","input_fingerprint",
                                                             #   "stabilization","source","from_s","to_s",...}
  status/{proxy,candidates}.status.json
music/
  music.json                     # {"version":1,"tracks":[{id, path, title, artist, tags, platforms, mood, genre, ...}]}
  trending/  jamendo/  .cache/beats/<sha256[:16]>.json
models/yolo26n.pt  models/ultralytics/   # YOLO weights and ultralytics' settings (gitignored)
```

**Commands to know:**
- `uv run pytest -q`: everything that needs no container, network, YOLO or real footage.
- `EDITZ_VISION_TESTS=1 uv run --extra vision pytest -m vision -v`: real YOLO + ByteTrack.
- `EDITZ_SAMPLE_INSV=<clip.insv> uv run pytest tests/test_real_sample.py -v`: a real `.insv`.
- `uv sync --extra vision`: install torch/ultralytics for `editz track`.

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
    assert (cfg.proxy.width, cfg.proxy.layout, cfg.proxy.fisheye_fov, cfg.proxy.sdk_fps) == (1920, "auto", 193.0, 10.0)
    assert (cfg.proxy.no_lrv, cfg.proxy.hwaccel) == ("insv", "auto")
    assert (cfg.candidates.top_n, cfg.candidates.min_len_s, cfg.candidates.max_len_s) == (40, 2.0, 8.0)
    assert (cfg.candidates.travel.look, cfg.candidates.action.gyro) == (0.40, 0.35)
    assert (cfg.music.jamendo_client_id, cfg.track.model, cfg.track.fps) == ("", "yolo26n.pt", 5.0)


def test_analysis_sections_override(tmp_path: Path):
    p = tmp_path / "config.toml"
    p.write_text('[proxy]\nlayout = "dfisheye"\n[candidates.travel]\ngyro = 0.1\nspeed = 0.1\nscene = 0.4\n'
                 'look = 0.4\n[music]\njamendo_client_id = "abc"\n')
    cfg = load_config(p)
    assert cfg.proxy.layout == "dfisheye" and cfg.music.jamendo_client_id == "abc"
    assert cfg.candidates.travel.scene == 0.4 and cfg.candidates.action.gyro == 0.35


@pytest.mark.parametrize("body", [
    '[proxy]\nwidth = 1921\n',
    '[proxy]\nlayout = "cube"\n',
    '[proxy]\nno_lrv = "studio"\n',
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
Expected: FAIL (`3 failed, 25 passed`): `AttributeError: 'Config' object has no attribute 'proxy'`, a `ValidationError` (`proxy: Extra inputs are not permitted`) for the override test, and `AttributeError: module 'editz.config' has no attribute 'music_root'`. The rejection cases already pass because `extra="forbid"` rejects the unknown sections today; after Step 4 they pass for the right reason.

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
    no_lrv: Literal["insv", "sdk"] = "insv"  # without an LRV: ffmpeg on the .insv's lens streams, or SDK TEMPLATE
    hwaccel: Literal["auto", "none"] = "auto"  # ffmpeg decode acceleration (VideoToolbox on the Mac)
    # The four settings below apply to the ffmpeg proxies (LRV or .insv) only.
    layout: Literal["auto", "dfisheye", "dfisheye_tb", "two_streams", "equirect"] = "auto"
    fisheye_fov: float = Field(193.0, gt=90, le=360)  # per-lens FOV for v360 ih_fov/iv_fov (assumed, not calibrated)
    yaw: float = Field(0.0, ge=-180, le=180)  # yaw offset so ffmpeg and SDK proxies face the same way
    v360_extra: str = ""  # extra v360 options for odd layouts, e.g. "in_trans=1:ih_flip=1"
    sdk_fps: float = Field(10.0, gt=0)  # SDK proxies: frames/s kept (the SDK still decodes every frame)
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
Expected: PASS (`28 passed`)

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
# width = 1920               # proxies are width x width/2 equirect (scouting only: camera-frame, unstabilised)
# no_lrv = "insv"            # no LRV: "insv" = ffmpeg on the .insv's lens streams (fast), "sdk" = MediaSDK TEMPLATE (slow)
# hwaccel = "auto"           # ffmpeg decode acceleration ("none" to force software)
# layout = "auto"            # LRV/.insv layout: auto | dfisheye | dfisheye_tb | two_streams | equirect
# fisheye_fov = 193.0        # per-lens FOV (assumed); tune on a real clip until the seams line up
# yaw = 0.0                  # turn ffmpeg proxies so yaw 0 matches SDK-stitched frames
# v360_extra = ""            # extra v360 options for odd layouts, e.g. "in_trans=1:ih_flip=1"
# sdk_fps = 10.0             # no_lrv = "sdk": frames per second kept (the SDK still decodes every frame)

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
Expected: PASS (`267 passed, 10 skipped`)

- [ ] **Step 8: Commit**

```bash
git add pyproject.toml uv.lock editz/config.py config.toml tests/test_config.py
git commit -m "feat: analysis config sections and librosa/numpy deps"
```

---

### Task 2: Telemetry timestamp units with provenance

**Files:**
- Modify: `editz/telemetry.py` (Plan 2a's)
- Test: `tests/test_telemetry.py`

- [ ] **Step 1: Why**

Plan 2a stores timestamps exactly as InsMetaDataSDK reports them and tags every parquet `{"unit": "raw-sdk"}`. The headers' units are contradictory, and on the real X5 file they are wrong (see Facts: everything is microseconds, including `first_timestamp`, which metaData.h calls ms). So the telemetry stage now records, per stream and for `first_timestamp`, the unit **and where it came from**:
- `"verified on an Insta360 X5 file (fw v0.8.50_build1)"` for cameras in `VERIFIED_UNITS`;
- `"InsMetaDataSDK 2.0.2 headers"` otherwise (`undocumented` for gyro, `ms|s` for gps).

Values are still stored as reported. Task 8 resolves the remaining ambiguity (cadence, alignment check) for cameras that aren't verified.

- [ ] **Step 2: Write the failing tests**

In `tests/test_telemetry.py`, replace:

```python
from editz.telemetry import SCHEMAS, TelemetryError, csv_to_parquet, run_telemetry, summary_path
```

with:

```python
from editz.telemetry import (
    SCHEMAS, TelemetryError, csv_to_parquet, run_telemetry, summary_path, timestamp_units,
)
```

Then replace:

```python
def test_parquet_carries_unit_metadata(tmp_path: Path):
    (tmp_path / "gyro.csv").write_text(GYRO_CSV)
    csv_to_parquet(tmp_path / "gyro.csv", tmp_path / "gyro.parquet", SCHEMAS["gyro"])
    assert pq.read_schema(tmp_path / "gyro.parquet").metadata[b"unit"] == b"raw-sdk"
```

with:

```python
def test_parquet_carries_unit_metadata(tmp_path: Path):
    (tmp_path / "gyro.csv").write_text(GYRO_CSV)
    csv_to_parquet(tmp_path / "gyro.csv", tmp_path / "gyro.parquet", SCHEMAS["gyro"], ("us", "verified"))
    meta = pq.read_schema(tmp_path / "gyro.parquet").metadata
    assert (meta[b"timestamp_unit"], meta[b"unit_source"]) == (b"us", b"verified")


def test_units_known_camera_vs_documented():
    x5 = timestamp_units("Insta360 X5")
    assert x5["gyro"][0] == x5["exposure"][0] == x5["first_timestamp"][0] == "us"
    assert x5["gps"] == ("ms|s", "InsMetaDataSDK 2.0.2 headers")  # no GPS on the verified file
    other = timestamp_units("Insta360 X4")
    assert (other["gyro"][0], other["exposure"][0], other["first_timestamp"][0]) == ("undocumented", "ms", "ms")
```

Append to the end of `tests/test_telemetry.py`:

```python


def test_summary_records_first_timestamp_unit(tmp_path: Path):
    project = _project(tmp_path)
    run_telemetry(project, SdkConfig(), capture=FakeTelemetry(project))  # camera_type "Insta360 X5"
    summary = read_json(summary_path(project, "VID_20261012_101500_007"))
    assert summary["first_timestamp_unit"] == "us" and "verified" in summary["first_timestamp_unit_source"]
    meta = pq.read_schema(project.telemetry_dir / "VID_20261012_101500_007" / "gyro.parquet").metadata
    assert meta[b"timestamp_unit"] == b"us"
```

- [ ] **Step 3: Run them to verify they fail**

Run: `uv run pytest tests/test_telemetry.py -q`
Expected: FAIL with `ImportError: cannot import name 'timestamp_units' from 'editz.telemetry'`

- [ ] **Step 4: Record the units**

In `editz/telemetry.py`, replace:

```python
PARQUET_METADATA = {"unit": "raw-sdk"}  # timestamps are exactly as the SDK reports them (units differ per stream)
```

with:

```python
# Timestamp units, recorded with their provenance in each parquet's metadata (`timestamp_unit`,
# `unit_source`) and in summary.json (`first_timestamp_unit[_source]`). Values are stored as the SDK reports
# them; readers convert (editz/timebase.py).
# DOCUMENTED: InsMetaDataSDK 2.0.2 headers. exposure/timelapse "in milliseconds"; gps contradictory (field
#   `timestampMs`, comment "in seconds"); gyro not stated; GetFirstTimeStamp "used for GyroData", "return ms".
# VERIFIED: what a real file showed, overriding the headers. Insta360 X5, fw v0.8.50_build1
#   (VID_20250416_143628_00_005.insv, 24.44 s): gyro 1 kHz from 1823976 to 26547507, exposure 25 Hz from
#   1833394, first_timestamp 2033409: one microsecond clock, with 0.209 s of gyro pre-roll.
DOCUMENTED_UNITS = {"gyro": "undocumented", "gps": "ms|s", "exposure": "ms", "timelapse": "ms", "first_timestamp": "ms"}
VERIFIED_UNITS = {"Insta360 X5": {"gyro": "us", "exposure": "us", "first_timestamp": "us"}}
DOCUMENTED_SOURCE = "InsMetaDataSDK 2.0.2 headers"
VERIFIED_SOURCE = "verified on an Insta360 X5 file (fw v0.8.50_build1)"


def timestamp_units(camera_type: str) -> dict[str, tuple[str, str]]:
    """stream (and "first_timestamp") -> (unit, provenance) for a camera."""
    verified = VERIFIED_UNITS.get(camera_type, {})
    return {k: (verified[k], VERIFIED_SOURCE) if k in verified else (v, DOCUMENTED_SOURCE)
            for k, v in DOCUMENTED_UNITS.items()}
```

Then replace:

```python
def csv_to_parquet(csv_path: Path, parquet_path: Path, schema: pa.Schema) -> int:
```

with:

```python
def csv_to_parquet(
    csv_path: Path, parquet_path: Path, schema: pa.Schema, unit: tuple[str, str] = ("undocumented", "unknown")
) -> int:
```

Then replace:

```python
    pq.write_table(table.cast(schema).replace_schema_metadata(PARQUET_METADATA), parquet_path)
```

with:

```python
    metadata = {"timestamp_unit": unit[0], "unit_source": unit[1]}
    pq.write_table(table.cast(schema).replace_schema_metadata(metadata), parquet_path)
```

Then replace:

```python
    rows = {}
    for stream, schema in SCHEMAS.items():
        rows[stream] = csv_to_parquet(raw / result["files"][stream], out_dir / f"{stream}.parquet", schema)
```

with:

```python
    rows = {}
    units = timestamp_units(result["camera_type"])
    for stream, schema in SCHEMAS.items():
        rows[stream] = csv_to_parquet(raw / result["files"][stream], out_dir / f"{stream}.parquet", schema,
                                      units[stream])
```

Then replace:

```python
        "first_timestamp": result["first_timestamp"],
```

with:

```python
        "first_timestamp": result["first_timestamp"],
        "first_timestamp_unit": units["first_timestamp"][0],
        "first_timestamp_unit_source": units["first_timestamp"][1],
```

- [ ] **Step 5: Run the telemetry tests**

Run: `uv run pytest tests/test_telemetry.py -q`
Expected: PASS (`11 passed`)

- [ ] **Step 6: Commit**

```bash
git add editz/telemetry.py tests/test_telemetry.py
git commit -m "feat: telemetry timestamp units with provenance (verified X5 table)"
```

---

### Task 3: ffmpeg helpers and synthetic test media

**Files:**
- Create: `tests/media.py`
- Create: `editz/ff.py`
- Test: `tests/test_ff.py`

- [ ] **Step 1: Why synthetic media**

The one real X5 file is 580 MB and can't live in the repo, there is no LRV at all, and the spec's 10 s Git LFS sample doesn't exist yet. `tests/media.py` makes small clips with ffmpeg whose content is known exactly, so tests can assert where the interesting part is (4–8 s), where a box is (yaw −30 → +30), and what the BPM is (120). Each generator takes well under a second.
- `two_stream_insv` mirrors the real X5 container: one square fisheye stream per lens.
- `write_telemetry` mirrors the real X5 clock: microseconds everywhere, gyro pre-roll optional, with Task 2's unit metadata.
- `write_probe` fills Plan 2a's `inputs`, which `require_probe` checks.
- `new_project` and `cli_new` build `projects/trip` with placeholder `.insv` files (Plan 2a's grouping only looks at names).

- [ ] **Step 2: Create `tests/media.py`**

Create `tests/media.py`:

```python
"""Synthetic test media, made with ffmpeg and pyarrow, so golden tests run without real X5 footage.

- equirect_clip: 12 s 2:1 "proxy" with three shots and hard cuts at 4 s and 8 s:
  dark static grey (0-4 s), colourful moving testsrc2 (4-8 s), mid grey static (8-12 s).
- moving_box_clip: a white box gliding along the horizon from yaw -30 to +30 degrees.
- dual_fisheye: re-projects an equirect clip into a side-by-side dual-fisheye "LRV" (black outside the circles).
- two_stream_insv: the same two fisheyes as two square video streams in one file, the way a real X5 .insv
  stores its lenses (checked on VID_20250416_143628_00_005.insv: 2 x HEVC 3840x3840 @ 25 fps + AAC).
- click_track: clicks at a known BPM with an accent every 4th beat over a tone bed, and a quiet-to-loud
  jump (a "drop").
- write_telemetry / write_probe: the files Plan 2a's probe/telemetry stages would have written, laid out like
  the real X5 file (one microsecond clock, unit metadata), with pre-roll / late-start / other-camera options.
- new_project: a project with placeholder .insv files (or a real synthetic .insv/LRV).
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
from editz.telemetry import SCHEMAS, timestamp_units

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not on PATH")

VIDEO = "VID_20261012_101500_00_007.insv"
LRV = "LRV_20261012_101500_01_007.lrv"
SID = "VID_20261012_101500_007"


def new_project(tmp_path: Path, *names: str, lrv: Path | None = None, insv: Path | None = None) -> Project:
    """projects/trip with placeholder .insv files (default: one VIDEO), optionally a real LRV or a real
    (synthetic) two-stream .insv as VIDEO."""
    card = tmp_path / "card"
    card.mkdir(exist_ok=True)
    for name in names or (VIDEO,):
        (card / name).write_bytes(b"x")
    if insv is not None:
        insv.replace(card / VIDEO)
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


def two_stream_insv(src: Path, dst: Path, fov: float = 193.0, fps: int = 10) -> Path:
    inside = "lte(hypot(mod(X,W/2)-W/4,Y-H/2),H/2)"
    _ffmpeg(
        "-i", str(src),
        "-filter_complex", f"[0]v360=e:dfisheye:h_fov={fov:g}:v_fov={fov:g},format=gbrp,"
                           f"geq=r='r(X,Y)*{inside}':g='g(X,Y)*{inside}':b='b(X,Y)*{inside}',split[a][b];"
                           "[a]crop=iw/2:ih:0:0,format=yuv420p[front];[b]crop=iw/2:ih:iw/2:0,format=yuv420p[back]",
        "-map", "[front]", "-map", "[back]", "-c:v", "libx264", "-preset", "ultrafast", "-g", str(fps),
        "-f", "mp4", str(dst),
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
                                     duration_ms=round(duration_s * 1000), frame_count=round(fps * duration_s),
                                     inputs=sorted(project.source(sid).files))
    write_json(project.probe_path, probe.model_dump(mode="json"))


def _parquet(table: pa.Table, path: Path, unit: tuple[str, str]) -> None:
    pq.write_table(table.replace_schema_metadata({"timestamp_unit": unit[0], "unit_source": unit[1]}), path)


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
    gyro_from_s: float = 0.0,
    gps_from_s: float = 0.0,
    first_timestamp: int | None = None,
    camera: str = "Insta360 X5",
) -> Path:
    """Telemetry as Plan 2a writes it, laid out like the real X5 file: one microsecond camera clock.

    Video t = 0 is `first_timestamp` = origin_us. Gyro (rad/s, noise + an optional burst at video time
    `burst`) and exposure are in microseconds on that clock; gyro starts at video time gyro_from_s
    (negative = pre-roll, as on the real file). GPS (10 Hz, heading north at speed_mps) starts at gps_from_s,
    in camera-clock milliseconds, or in Unix epoch milliseconds when gps_epoch_ms is given (X5 GPS is
    unverified). Unit metadata comes from telemetry.timestamp_units(camera), as Plan 2a records it.
    """
    out = project.telemetry_dir / sid
    out.mkdir(parents=True, exist_ok=True)
    units = timestamp_units(camera)
    rng = np.random.default_rng(7)
    t = np.arange(gyro_from_s, duration_s, 1 / gyro_hz)
    g = rng.normal(0, 0.05, size=(len(t), 3))
    if burst:
        on = (t >= burst[0]) & (t < burst[1])
        g[on] += burst_rad_s * np.sin(2 * math.pi * 3 * t[on])[:, None]
    a = rng.normal(0, 0.02, size=(len(t), 3)) + np.array([0, 0, 1.0])
    ts = np.round(origin_us + t * 1e6).astype(np.int64)
    _parquet(pa.table({"timestamp": ts, "ax": a[:, 0], "ay": a[:, 1], "az": a[:, 2],
                       "gx": g[:, 0], "gy": g[:, 1], "gz": g[:, 2]}, schema=SCHEMAS["gyro"]),
             out / "gyro.parquet", units["gyro"])
    n_gps = 0
    if speed_mps is None:
        gps = SCHEMAS["gps"].empty_table()
    else:
        tg = np.arange(gps_from_s, duration_s, 0.1)
        n_gps = len(tg)
        lat = latlon[0] + speed_mps * tg / 111_320.0
        base = gps_epoch_ms if gps_epoch_ms else origin_us / 1000
        gts = np.round(base + tg * 1000).astype(np.int64)
        gps = pa.table({"timestamp": gts, "latitude": lat, "north_south": ["N"] * n_gps,
                        "longitude": np.full(n_gps, latlon[1]), "east_west": ["E"] * n_gps,
                        "altitude": np.full(n_gps, 1400.0)}, schema=SCHEMAS["gps"])
    _parquet(gps, out / "gps.parquet", units["gps"])
    te = np.arange(0, duration_s, 0.04)  # 25 Hz, like the real file
    _parquet(pa.table({"timestamp": np.round(origin_us + te * 1e6).astype(np.int64),
                       "shutter_speed_s": np.full(len(te), 1 / 500)}, schema=SCHEMAS["exposure"]),
             out / "exposure.parquet", units["exposure"])
    _parquet(SCHEMAS["timelapse"].empty_table(), out / "timelapse.parquet", units["timelapse"])
    write_json(out / "summary.json", {
        "source": sid, "inputs": sorted(project.source(sid).files), "warnings": [],
        "camera_type": camera, "firmware": "test", "serial": "TEST",
        "first_timestamp": origin_us if first_timestamp is None else first_timestamp,
        "first_timestamp_unit": units["first_timestamp"][0], "first_timestamp_unit_source": units["first_timestamp"][1],
        "counts": {"gyro": len(t), "gps": n_gps, "exposure": len(te), "timelapse": 0},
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

### Task 4: Flat-view geometry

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

### Task 5: Generation publishing

**Files:**
- Create: `editz/generations.py`
- Test: `tests/test_generations.py`

- [ ] **Step 1: Decisions**

Proxies and candidates are multi-file outputs that later stages reference by path, and their rebuilds can fail or be interrupted part-way. So each build writes a fresh `gen-<n>/` folder completely, and one small manifest, `current.json`, is repointed by an atomic `write_json` (temp file + rename) as the **only commit point**. Readers always resolve through the manifest. Rules:
- `commit()` writes the manifest, then best-effort removes the other generations (`collect()`).
- `discard()`, the writers' error path, re-reads the manifest and never deletes the live generation. A Ctrl-C during cleanup, which lands after the manifest switched, therefore can't remove what is live (reviewer regression B3d).
- Manifests pointing at a missing or unsafe name read as "nothing committed".

- [ ] **Step 2: Write the failing tests**

Create `tests/test_generations.py`:

```python
from pathlib import Path

import pytest

import editz.generations as generations


def test_commit_repoints_and_collects(tmp_path: Path):
    base = tmp_path / "out"
    assert generations.current(base) is None
    g1 = generations.new(base)
    (g1 / "a.txt").write_text("one")
    generations.commit(base, g1)
    assert generations.current(base) == g1
    g2 = generations.new(base)
    assert g2.name == "gen-2" and generations.current(base) == g1  # not live until committed
    generations.commit(base, g2)
    assert generations.current(base) == g2 and not g1.exists()


def test_failed_commit_keeps_the_old_generation(tmp_path: Path, monkeypatch):
    base = tmp_path / "out"
    g1 = generations.new(base)
    generations.commit(base, g1)
    g2 = generations.new(base)

    def boom(path, data):
        raise OSError("injected manifest failure")

    monkeypatch.setattr(generations, "write_json", boom)
    with pytest.raises(OSError, match="injected"):
        generations.commit(base, g2)
    assert generations.current(base) == g1 and g1.is_dir()


@pytest.mark.parametrize("manifest", ['{"generation": "../../etc"}', '{"generation": "gen-9"}', "not json"])
def test_bad_or_dangling_manifest_reads_as_nothing(tmp_path: Path, manifest: str):
    base = tmp_path / "out"
    generations.commit(base, generations.new(base))
    (base / "current.json").write_text(manifest)
    assert generations.current(base) is None


def test_interrupt_during_cleanup_keeps_the_new_live_generation(tmp_path: Path, monkeypatch):
    """Reviewer regression B3d: Ctrl-C while old generations are deleted must not discard the new live one."""
    base = tmp_path / "out"
    old = generations.new(base)
    generations.commit(base, old)
    new = generations.new(base)
    (new / "data.json").write_text("{}")
    real = generations.shutil.rmtree

    def interrupt(path, *args, **kwargs):
        if Path(path) == old:
            raise KeyboardInterrupt("injected Ctrl-C during cleanup")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(generations.shutil, "rmtree", interrupt)
    with pytest.raises(KeyboardInterrupt):
        try:
            generations.commit(base, new)
        except BaseException:
            generations.discard(new)  # what every writer's error path does
            raise
    monkeypatch.undo()
    assert generations.current(base) == new and (new / "data.json").is_file()
    generations.collect(base)  # the leftover old generation goes on the next cleanup
    assert not old.exists()
```

- [ ] **Step 3: Run them to verify they fail**

Run: `uv run pytest tests/test_generations.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.generations'`

- [ ] **Step 4: Implement `editz/generations.py`**

Create `editz/generations.py`:

```python
"""Crash-consistent outputs: write <base>/gen-<n>/ completely, then repoint <base>/current.json.

The atomic write of current.json (fsutil.write_json: temp file + rename) is the ONLY commit point.
Readers always resolve the live generation through it, so a failure or crash at any moment leaves
either the old generation or the new one live, never a mix. Publication and cleanup are separate:
- commit() writes the manifest; only then does collect() remove *other* generations, best-effort.
- discard() (the writer's error path) re-reads the manifest and never deletes the live generation, so an
  interrupt that lands after the manifest switched (e.g. Ctrl-C during cleanup) can't remove what is live.
Leftover generations (a crash mid-build or mid-cleanup) are harmless and swept by the next commit.
"""
import re
import shutil
from pathlib import Path

from editz.fsutil import read_json, write_json

MANIFEST = "current.json"
_GEN_RE = re.compile(r"^gen-(\d+)$")


def current(base: Path) -> Path | None:
    """The live generation folder, or None if nothing was ever committed (or the manifest is damaged)."""
    manifest = base / MANIFEST
    if not manifest.is_file():
        return None
    try:
        name = read_json(manifest).get("generation", "")
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(name, str) or not _GEN_RE.match(name) or not (base / name).is_dir():
        return None
    return base / name


def new(base: Path) -> Path:
    """A fresh, empty gen-<n> folder (n above every existing one)."""
    base.mkdir(parents=True, exist_ok=True)
    numbers = [int(m.group(1)) for p in base.iterdir() if (m := _GEN_RE.match(p.name))]
    gen = base / f"gen-{max(numbers, default=0) + 1}"
    gen.mkdir()
    return gen


def commit(base: Path, gen: Path) -> None:
    """Make gen live (the commit point), then best-effort remove the other generations."""
    write_json(base / MANIFEST, {"generation": gen.name})
    collect(base)


def collect(base: Path) -> None:
    """Remove every generation except the live one. Never touches the live one; failures are ignored."""
    live = current(base)
    if live is None:
        return
    for p in base.iterdir():
        if _GEN_RE.match(p.name) and p != live:
            shutil.rmtree(p, ignore_errors=True)


def discard(gen: Path) -> None:
    """Throw away an unpublished generation; a no-op if the manifest already points at it."""
    if current(gen.parent) == gen:
        return
    shutil.rmtree(gen, ignore_errors=True)
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_generations.py -q`
Expected: PASS (`6 passed`)

- [ ] **Step 6: Commit**

```bash
git add editz/generations.py tests/test_generations.py
git commit -m "feat: generation folders behind an atomic manifest"
```

---

### Task 6: Proxy stage

**Files:**
- Create: `editz/proxy.py`
- Test: `tests/test_proxy.py`

- [ ] **Step 1: Decisions**

**Three sources, all with proxy time = source time:**
- **LRV present** (`via: "lrv"`): one ffmpeg pass with `v360=input=dfisheye:output=e:ih_fov=F:iv_fov=F:yaw=Y:w=1920:h=960` after arranging the layout (Assumption 1).
- **No LRV, default** (`via: "insv"`, `[proxy] no_lrv = "insv"`): the same ffmpeg pass straight on the `.insv`. A real X5 file stores its two lenses as two square streams (`two_streams` → `hstack` → `v360`), and this takes 11 s for 24 s of footage with VideoToolbox.
- **No LRV, `no_lrv = "sdk"`** (the spec's TEMPLATE stitch): Plan 2a's `ins-stitch-frames` with one single-frame range per kept frame (every n-th, `n = round(fps / sdk_fps)`; `build_shim_job` takes the list), TEMPLATE, FlowState and denoise off. The shim can only write image sequences, so ffmpeg encodes them (2a's `frame_files()` orders the unpadded `<index>.jpg` names). This needs no C++ change or image rebuild and is fully testable with a fake shim. But it costs ~1 s per **source** frame on this Mac (the SDK decodes every frame whatever the stride), which is why it isn't the default. Multi-file recordings (`_00_` + `_10_`) also take this path.

**Encoding:** libx264 `veryfast` CRF 23, a keyframe every second (cheap `-ss` seeks for previews and keyframes), no audio, `+faststart`, `-hwaccel auto` (VideoToolbox) unless `[proxy] hwaccel = "none"`. Progress comes from `-progress pipe:1`.

**Layout auto-detect** (reviewer regression B6): for a 2:1 stream, 5 frames at 10–90% of the clip vote. Black or blank frames (luma std < 4) abstain, and the votes must agree; no usable vote, or disagreement, is an explicit error asking for `[proxy] layout`.

**Freshness** (reviewer regression B4): `meta.json` carries a fingerprint of the inputs (names and sizes), the LRV, `via`, every setting that changes pixels or orientation (width, layout, FOV, yaw, extra v360 options, sdk_fps, CRF, preset) and a code version. A proxy is reused only when the fingerprint matches and its file is non-empty; downstream fingerprints include it.

**Publishing:** each build goes into a new `proxy/<id>/gen-<n>/` and is committed through `generations.py`, so a failed or interrupted rebuild leaves the previous proxy live.

Photos (`.insp`) get no proxy.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_proxy.py`:

```python
import json
import subprocess
from pathlib import Path

import numpy as np
import pytest
from media import SID, dual_fisheye, equirect_clip, needs_ffmpeg, new_project, two_stream_insv, write_probe

from editz.config import Config, ProxyConfig
from editz.ff import gray_frame, video_streams
from editz.ffprobe import probe_file
from editz import generations
from editz.fsutil import read_json
from editz.proxy import (
    ProxyError, ProxyMeta, detect_layout, layout_samples, load_meta, lrv_filter, proxy_fingerprint, proxy_path,
    publish_proxy, run_proxy, sdk_ranges,
)

CFG = Config(proxy=ProxyConfig(width=480))
SDK = Config(proxy=ProxyConfig(width=480, no_lrv="sdk"))


def _streams(*sizes):
    return [{"codec_type": "video", "width": w, "height": h} for w, h in sizes]


def no_samples():
    raise AssertionError("frame samples not expected")


FISHEYE, EQUIRECT, BLANK = (3.0, 120.0, 40.0), (90.0, 120.0, 40.0), (0.0, 0.0, 0.0)


def test_detect_layout():
    assert detect_layout(_streams((1440, 1440), (1440, 1440)), no_samples) == "two_streams"
    assert detect_layout(_streams((736, 1472)), no_samples) == "dfisheye_tb"
    assert detect_layout(_streams((1472, 736)), lambda: [BLANK, FISHEYE, FISHEYE]) == "dfisheye"  # blank abstains
    assert detect_layout(_streams((1472, 736)), lambda: [EQUIRECT] * 5) == "equirect"
    with pytest.raises(ProxyError, match="ambiguous: every sampled frame is black"):
        detect_layout(_streams((1472, 736)), lambda: [BLANK] * 5)
    with pytest.raises(ProxyError, match="ambiguous: sampled frames disagree"):
        detect_layout(_streams((1472, 736)), lambda: [FISHEYE, EQUIRECT])
    with pytest.raises(ProxyError, match="layout"):
        detect_layout(_streams((1440, 1440)), no_samples)


@needs_ffmpeg
def test_black_opening_does_not_misclassify_dual_fisheye_lrv(tmp_path: Path):
    """Reviewer regression B6: a dual-fisheye LRV that opens with 2 s of black."""
    eq = tmp_path / "eq.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=black:s=480x240:r=10:d=2",
                    "-f", "lavfi", "-i", "testsrc2=s=480x240:r=10:d=2", "-filter_complex", "[0][1]concat=n=2:v=1:a=0",
                    "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast", str(eq)], check=True)
    lrv = dual_fisheye(eq, tmp_path / "lrv.mp4")
    assert detect_layout(video_streams(lrv), lambda: layout_samples(lrv, 4.0)) == "dfisheye"


def test_lrv_filter():
    cfg = ProxyConfig(width=1920, fisheye_fov=200, yaw=90, v360_extra="ih_flip=1")
    assert lrv_filter("dfisheye", cfg) == (
        "[0:v:0]v360=input=dfisheye:output=e:ih_fov=200:iv_fov=200:yaw=90:w=1920:h=960:ih_flip=1,format=yuv420p[out]")
    assert lrv_filter("equirect", cfg) == "[0:v:0]scale=1920:960,format=yuv420p[out]"
    assert lrv_filter("two_streams", cfg).startswith("[0:v:0][0:v:1]hstack,v360=input=dfisheye")
    assert "vstack" not in lrv_filter("dfisheye_tb", cfg) and "[t][u]hstack" in lrv_filter("dfisheye_tb", cfg)


def test_sdk_ranges():
    assert sdk_ranges(10, 1) == [(0, 10)]
    assert sdk_ranges(7, 3) == [(0, 1), (3, 4), (6, 7)]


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
def test_layout_override(tmp_path: Path):
    project = new_project(tmp_path, lrv=equirect_clip(tmp_path / "eq.mp4"))
    cfg = Config(proxy=ProxyConfig(width=480, layout="dfisheye"))
    (meta,), _ = run_proxy(project, cfg)
    assert meta.layout == "dfisheye"


@needs_ffmpeg
def test_existing_proxy_skipped_unless_forced(tmp_path: Path):
    project = new_project(tmp_path, lrv=equirect_clip(tmp_path / "eq.mp4"))
    run_proxy(project, CFG)
    assert run_proxy(project, CFG)[0] == []
    assert len(run_proxy(project, CFG, force=True)[0]) == 1


class FakeSdk:
    """Pretends to be ins-stitch-frames: writes one JPG per selected frame, named <idx>.jpg (unpadded)."""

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
        for k, i in enumerate(frames):  # the real shim names frames by unpadded index: 0.jpg, 3.jpg, ...
            (out / f"tmp{k}.jpg").rename(out / f"{i}.jpg")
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
    cfg = Config(proxy=ProxyConfig(width=480, sdk_fps=5.0, no_lrv="sdk"))
    (meta,), _ = run_proxy(project, cfg, stream=fake)
    (job,) = fake.jobs
    assert job["stitch_type"] == "template" and job["output_size"] == [480, 240]
    assert job["flowstate"] is False and job["frame_ranges"][:2] == [[0, 1], [2, 3]] and len(job["frame_ranges"]) == 60
    assert (meta.via, meta.stride, meta.fps, meta.duration_s) == ("sdk", 2, 5.0, 12.0)
    info = probe_file(proxy_path(project, SID))
    assert (info.nb_frames, info.width) == (60, 480)
    assert info.duration_s == pytest.approx(12.0, abs=0.05)
    assert _band_diff(src, proxy_path(project, SID), 6.0) < 3.0
    assert not (proxy_path(project, SID).parent / "work").exists()


def test_sdk_proxy_needs_probe(tmp_path: Path):
    project = new_project(tmp_path)
    with pytest.raises(ProxyError, match="editz probe"):
        run_proxy(project, SDK, stream=lambda c, f: 0)


def test_sdk_failure_reported(tmp_path: Path):
    project = new_project(tmp_path)
    write_probe(project)
    with pytest.raises(ProxyError, match="E_CREATE_OFFSCREEN: no GL"):
        run_proxy(project, SDK, stream=FakeSdk(project, tmp_path / "unused.mp4", ok=False))
    assert generations.current(project.root / "proxy" / SID) is None
    assert list((project.root / "proxy" / SID).iterdir()) == []  # the failed generation was discarded


def test_photos_are_skipped(tmp_path: Path):
    project = new_project(tmp_path, "IMG_20250709_164528_00_005.insp")
    assert run_proxy(project, CFG) == ([], ["IMG_20250709_164528_005"])


def test_load_meta_missing(tmp_path: Path):
    project = new_project(tmp_path)
    with pytest.raises(ProxyError, match="editz proxy trip"):
        load_meta(project, SID)


@needs_ffmpeg
def test_insv_proxy_from_two_lens_streams(tmp_path: Path):
    src = equirect_clip(tmp_path / "eq.mp4")
    project = new_project(tmp_path, insv=two_stream_insv(src, tmp_path / "x5.insv"))
    (meta,), _ = run_proxy(project, CFG)
    assert (meta.via, meta.layout, meta.width, meta.fps) == ("insv", "two_streams", 480, 10.0)
    assert _band_diff(src, proxy_path(project, SID), 6.0) < 5.0


def test_changed_projection_config_rebuilds_proxy(tmp_path: Path, monkeypatch):
    """Reviewer regression B4: a proxy made with other settings (or before fingerprints) is rebuilt."""
    import editz.proxy as proxy_module

    project = new_project(tmp_path)
    meta = ProxyMeta(source=SID, via="sdk", width=480, height=240, fps=10, duration_s=12)
    (tmp_path / "old.mp4").write_bytes(b"old-proxy")
    publish_proxy(project, SID, tmp_path / "old.mp4", meta)
    calls = []

    def fake_sdk(project, source, cfg, probe, out_dir, *rest):
        calls.append(1)
        (out_dir / "proxy.mp4").write_bytes(b"new-proxy")
        return meta

    monkeypatch.setattr(proxy_module, "load_probe", lambda p: object())
    monkeypatch.setattr(proxy_module, "require_probe", lambda p, s: object())
    monkeypatch.setattr(proxy_module, "make_sdk_proxy", fake_sdk)
    cfg = Config(proxy=ProxyConfig(width=960, no_lrv="sdk"))
    run_proxy(project, cfg)  # meta.json has no fingerprint: rebuilt
    expected = proxy_fingerprint(project, project.source(SID), cfg.proxy)
    assert len(calls) == 1 and load_meta(project, SID).fingerprint == expected
    run_proxy(project, cfg)  # now current: skipped
    assert len(calls) == 1
    run_proxy(project, Config(proxy=ProxyConfig(width=480, no_lrv="sdk")))  # width changed: rebuilt
    assert len(calls) == 2


def test_fingerprint_covers_geometry_inputs_and_lrv(tmp_path: Path):
    project = new_project(tmp_path)
    src = project.source(SID)
    base = proxy_fingerprint(project, src, ProxyConfig())
    assert base == proxy_fingerprint(project, src, ProxyConfig())
    for change in ({"yaw": 10}, {"fisheye_fov": 200}, {"width": 960}, {"v360_extra": "ih_flip=1"},
                   {"layout": "dfisheye"}, {"no_lrv": "sdk"}):
        assert proxy_fingerprint(project, src, ProxyConfig(**change)) != base, change
    assert proxy_fingerprint(project, src, ProxyConfig(hwaccel="none")) == base  # decode path, same pixels
    project.host_path(src.files[0]).write_bytes(b"other footage")
    assert proxy_fingerprint(project, src, ProxyConfig()) != base


@needs_ffmpeg
def test_missing_proxy_file_is_rebuilt(tmp_path: Path):
    project = new_project(tmp_path, lrv=equirect_clip(tmp_path / "eq.mp4"))
    run_proxy(project, CFG)
    proxy_path(project, SID).unlink()
    assert len(run_proxy(project, CFG)[0]) == 1


@needs_ffmpeg
def test_failed_rebuild_keeps_the_previous_proxy(tmp_path: Path):
    project = new_project(tmp_path, lrv=equirect_clip(tmp_path / "eq.mp4"))
    run_proxy(project, CFG)
    old = proxy_path(project, SID)
    with pytest.raises(ProxyError, match="ffmpeg failed"):
        run_proxy(project, CFG, force=True, stream=lambda cmd, on_line: 1)
    assert proxy_path(project, SID) == old and old.is_file()
    assert sorted(p.name for p in (project.root / "proxy" / SID).iterdir()) == ["current.json", old.parent.name]
```

- [ ] **Step 3: Run them to verify they fail**

Run: `uv run pytest tests/test_proxy.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.proxy'`

- [ ] **Step 4: Implement `editz/proxy.py`**

Create `editz/proxy.py`:

```python
"""editz proxy: one 2:1 equirect proxy per video source -> proxy/<id>/gen-<n>/{proxy.mp4,meta.json}.

Three ways, all giving proxy time t == source time t:
- "lrv": ffmpeg re-projects the LRV (v360 dual-fisheye -> equirect) on the Mac.
- "insv" (no LRV, default): the same, straight from the .insv, whose two lenses an X5 stores as two square
  HEVC streams (checked on a real X5 file: 24.4 s in 11 s with VideoToolbox, 30 s in software).
- "sdk" (no LRV, `[proxy] no_lrv = "sdk"`): MediaSDK TEMPLATE frames through ins-stitch-frames, every n-th
  frame, encoded by ffmpeg. Calibrated geometry, but ~1 s of CPU per *source* frame under Rosetta (the SDK
  decodes every frame whatever the stride), i.e. ~25x slower than real time for a 25 fps clip.

Proxies are unstabilised camera-frame views, for scouting only (see the coordinate contract in track.py).
meta.json carries a provenance fingerprint (inputs, LRV, every projection/encode setting, code version):
a proxy is reused only when it matches, and downstream fingerprints include it. Each build goes into a
new generation folder that proxy/<id>/current.json points at only once it is complete (generations.py),
so a failed or interrupted rebuild leaves the previous proxy live.
"""
import hashlib
import json
import os
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from editz import generations
from editz.config import Config, ProxyConfig
from editz.ff import BytesRunner, FFmpegError, ffmpeg, gray_frame, run_bytes, run_ffmpeg, video_streams
from editz.ffprobe import probe_file
from editz.fsutil import read_json, write_json
from editz.probe import SourceProbe, load_probe
from editz.proc import run_capture, run_streaming
from editz.project import Project, Source, source_dir
from editz.runtime import build_run_cmd
from editz.sdkrun import CaptureRunner, explain_exit, json_lines, layout_for
from editz.stitch import StitchError, StitchParams, build_shim_job, frame_files, require_probe

Layout = Literal["dfisheye", "dfisheye_tb", "two_streams", "equirect"]
Via = Literal["lrv", "insv", "sdk"]
Streamer = Callable[[list[str], Callable[[str], None]], int]
Progress = Callable[[str, int], None]

BLACK = 24.0  # mean luma (0-255) below which a corner counts as outside the fisheye circles
FLAT = 4.0  # luma std below which a sample frame says nothing about the layout (black/blank frame)
SAMPLE_AT = (0.1, 0.3, 0.5, 0.7, 0.9)  # fractions of the clip sampled for layout detection
PROXY_VERSION = 2


class ProxyError(Exception):
    pass


class ProxyMeta(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str
    via: Via
    layout: Layout | None = None  # layout of the LRV/.insv ffmpeg read (None for SDK proxies)
    width: int
    height: int
    fps: float
    duration_s: float
    stride: int = 1  # SDK proxies: every stride-th source frame
    fingerprint: str = ""  # provenance: see proxy_fingerprint()


def proxy_dir(project: Project, source_id: str) -> Path:
    return source_dir(project.root, "proxy", source_id)


def _live(project: Project, source_id: str) -> Path:
    gen = generations.current(proxy_dir(project, source_id))
    if gen is None or not (gen / "proxy.mp4").is_file() or not (gen / "meta.json").is_file():
        raise ProxyError(f"no proxy for {source_id}; run `editz proxy {project.name}` first")
    return gen


def proxy_path(project: Project, source_id: str) -> Path:
    """The live proxy.mp4 (raises ProxyError if there is none)."""
    return _live(project, source_id) / "proxy.mp4"


def publish_proxy(project: Project, source_id: str, video: Path, meta: ProxyMeta) -> Path:
    """Copy an already-made equirect video in as the live proxy (also used by tests and imports)."""
    base = proxy_dir(project, source_id)
    gen = generations.new(base)
    try:
        shutil.copyfile(video, gen / "proxy.mp4")
        write_json(gen / "meta.json", meta.model_dump(mode="json"))
        generations.commit(base, gen)
    except BaseException:
        generations.discard(gen)
        raise
    return gen / "proxy.mp4"


def proxy_via(source: Source, cfg: ProxyConfig) -> Via:
    if source.lrv:
        return "lrv"
    return "insv" if cfg.no_lrv == "insv" and len(source.files) == 1 else "sdk"


def proxy_fingerprint(project: Project, source: Source, cfg: ProxyConfig) -> str:
    """Hash of what decides the proxy's pixels and orientation: inputs, LRV, settings, code version."""
    sized = lambda name: [name, project.host_path(name).stat().st_size]  # noqa: E731
    via = proxy_via(source, cfg)
    settings = cfg.model_dump(include={"width", "crf", "preset"} | (
        {"layout", "fisheye_fov", "yaw", "v360_extra"} if via != "sdk" else {"sdk_fps"}))
    payload = {"v": PROXY_VERSION, "via": via, "inputs": [sized(n) for n in source.files],
               "lrv": sized(source.lrv) if source.lrv else None, "settings": settings}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]


def load_meta(project: Project, source_id: str) -> ProxyMeta:
    return ProxyMeta.model_validate(read_json(_live(project, source_id) / "meta.json"))


def corner_stats(path: Path, t: float, run: BytesRunner = run_bytes) -> tuple[float, float, float]:
    """(brightest corner patch, mean of the two circle centres, frame luma std) of a 64x32 grey frame."""
    g = gray_frame(path, t, 64, 32, run)
    patches = [g[0:3, 0:4], g[0:3, 60:64], g[29:32, 0:4], g[29:32, 60:64], g[0:3, 30:34], g[29:32, 30:34]]
    inner = (g[12:20, 12:20].mean() + g[12:20, 44:52].mean()) / 2
    return max(float(p.mean()) for p in patches), float(inner), float(g.std())


def layout_samples(path: Path, duration: float, run: BytesRunner = run_bytes) -> list[tuple[float, float, float]]:
    """corner_stats at 10/30/50/70/90% of the clip."""
    return [corner_stats(path, f * duration, run) for f in SAMPLE_AT]


def vote(sample: tuple[float, float, float]) -> Layout | None:
    """One frame's opinion on a 2:1 LRV, or None for a black/blank frame that can't tell."""
    corner, inner, std = sample
    if std < FLAT:
        return None
    return "dfisheye" if corner < BLACK and inner > corner + 8 else "equirect"


def detect_layout(streams: list[dict], samples: Callable[[], list[tuple[float, float, float]]]) -> Layout:
    """Guess the LRV layout from stream count, aspect ratio and (for 2:1) black fisheye corners.

    A 2:1 stream is judged on several frames spread over the clip; black/blank ones abstain, and the rest
    must agree. No usable frame, or disagreement, is an error asking for [proxy] layout.
    """
    hint = "set [proxy] layout in config.toml"
    if not streams:
        raise ProxyError("LRV has no video stream")
    w, h = int(streams[0]["width"]), int(streams[0]["height"])
    if len(streams) >= 2 and (int(streams[1]["width"]), int(streams[1]["height"])) == (w, h):
        return "two_streams"
    ratio = w / h
    if abs(ratio - 2.0) < 0.05:
        votes = [v for v in map(vote, samples()) if v is not None]
        if not votes:
            raise ProxyError(f"LRV layout is ambiguous: every sampled frame is black or blank; {hint}")
        if len(set(votes)) > 1:
            raise ProxyError(f"LRV layout is ambiguous: sampled frames disagree ({', '.join(votes)}); {hint}")
        return votes[0]
    if abs(ratio - 0.5) < 0.05:
        return "dfisheye_tb"
    raise ProxyError(f"cannot tell the LRV layout ({w}x{h}, {len(streams)} video stream(s)); {hint}")


def lrv_filter(layout: Layout, cfg: ProxyConfig) -> str:
    w, h = cfg.width, cfg.width // 2
    v360 = (f"v360=input=dfisheye:output=e:ih_fov={cfg.fisheye_fov:g}:iv_fov={cfg.fisheye_fov:g}:"
            f"yaw={cfg.yaw:g}:w={w}:h={h}")
    if cfg.v360_extra:
        v360 += ":" + cfg.v360_extra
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


def ffmpeg_proxy_cmd(src: Path, out: Path, layout: Layout, cfg: ProxyConfig, fps: float) -> list[str]:
    hw = ["-hwaccel", "auto"] if cfg.hwaccel == "auto" else []
    return ffmpeg(*hw, "-i", str(src), "-filter_complex", lrv_filter(layout, cfg), "-map", "[out]",
                  "-progress", "pipe:1", "-nostats", *_encode_args(cfg, fps, out))


def progress_seconds(line: str) -> float | None:
    """Seconds encoded so far from an ffmpeg `-progress` line (out_time_us=...)."""
    if line.startswith("out_time_us="):
        try:
            return int(line.split("=", 1)[1]) / 1e6
        except ValueError:
            return None
    return None


def make_ffmpeg_proxy(
    project: Project, source: Source, cfg: ProxyConfig, via: Via, out_dir: Path,
    stream: Streamer = run_streaming, capture: CaptureRunner = run_capture, frames: BytesRunner = run_bytes,
    on_progress: Progress = lambda sid, pct: None,
) -> ProxyMeta:
    """Re-project the LRV (via "lrv") or the single .insv (via "insv") with ffmpeg v360."""
    name = source.lrv if via == "lrv" else source.files[0]
    src = project.host_path(name)
    try:
        info = probe_file(src, capture)
        streams = video_streams(src, capture)
    except (ValueError, FFmpegError) as e:
        raise ProxyError(f"{source.id}: cannot read {name}: {e}") from e
    if not info.fps or not info.duration_s:
        raise ProxyError(f"{source.id}: {name} reports no frame rate or duration")
    fps, duration = info.fps, info.duration_s
    layout: Layout = cfg.layout if cfg.layout != "auto" else detect_layout(
        streams, lambda: layout_samples(src, duration, frames))
    out = out_dir / "proxy.mp4"
    part = out.with_suffix(".part.mp4")

    def on_line(line: str) -> None:
        done = progress_seconds(line)
        if done is not None and duration > 0:
            on_progress(source.id, min(100, int(100 * done / duration)))

    code = stream(ffmpeg_proxy_cmd(src, part, layout, cfg, fps), on_line)
    if code != 0:
        part.unlink(missing_ok=True)
        raise ProxyError(f"{source.id}: ffmpeg failed on {name} ({explain_exit(code)})")
    os.replace(part, out)
    on_progress(source.id, 100)
    return ProxyMeta(source=source.id, via=via, layout=layout, width=cfg.width, height=cfg.width // 2,
                     fps=fps, duration_s=duration)


def sdk_ranges(frame_count: int, stride: int) -> list[tuple[int, int]]:
    """Frame ranges selecting every stride-th frame (one range when stride is 1)."""
    if stride == 1:
        return [(0, frame_count)]
    return [(i, i + 1) for i in range(0, frame_count, stride)]


def make_sdk_proxy(
    project: Project, source: Source, cfg: Config, probe: SourceProbe, out_dir: Path,
    stream: Streamer = run_streaming, capture: CaptureRunner = run_capture,
    on_progress: Progress = lambda sid, pct: None,
) -> ProxyMeta:
    stride = max(1, round(probe.fps / cfg.proxy.sdk_fps))
    ranges = sdk_ranges(probe.frame_count, stride)
    expected = sum(end - start for start, end in ranges)
    work = out_dir / "work"
    shutil.rmtree(work, ignore_errors=True)
    frames_dir = work / "frames"
    frames_dir.mkdir(parents=True)
    layout = layout_for(project, [source])
    params = StitchParams(stitch_type="template", output_width=cfg.proxy.width, output_height=cfg.proxy.width // 2,
                          flowstate=False, denoise=False)
    shim_job = build_shim_job(params, [layout.guest(project.host_path(n)) for n in source.files],
                              layout.project_guest(project, frames_dir), ranges)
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
    names = frame_files(frames_dir, "jpg")  # the SDK names frames by unpadded index (0.jpg, 3.jpg, ...)
    if len(names) != expected:
        raise ProxyError(f"{source.id}: expected {expected} frames from the SDK, found {len(names)}")
    for i, name in enumerate(names):
        os.replace(frames_dir / name, frames_dir / f"seq{i:06d}.jpg")
    fps = probe.fps / stride
    out = out_dir / "proxy.mp4"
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


def _current(project: Project, source_id: str, fingerprint: str) -> bool:
    try:
        meta = load_meta(project, source_id)
    except (ProxyError, ValueError):  # none yet, or an older/hand-edited meta.json
        return False
    return meta.fingerprint == fingerprint and proxy_path(project, source_id).stat().st_size > 0


def run_proxy(
    project: Project, cfg: Config, force: bool = False,
    stream: Streamer = run_streaming, capture: CaptureRunner = run_capture, frames: BytesRunner = run_bytes,
    on_progress: Progress = lambda sid, pct: None,
) -> tuple[list[ProxyMeta], list[str]]:
    """Make missing or stale proxies (all with force). Returns (proxies made now, source ids skipped as photos).

    A proxy is stale when its meta.json fingerprint differs from proxy_fingerprint() (new inputs, LRV
    attached, or any projection/encode setting changed)."""
    made: list[ProxyMeta] = []
    photos: list[str] = []
    probe = None
    for source in project.manifest.sources:
        if source.kind == "photo":
            photos.append(source.id)
            continue
        fingerprint = proxy_fingerprint(project, source, cfg.proxy)
        if not force and _current(project, source.id, fingerprint):
            continue
        via = proxy_via(source, cfg.proxy)
        if via == "sdk":
            probe = probe or load_probe(project)
            try:
                sp = require_probe(probe, source)
            except StitchError as e:
                raise ProxyError(str(e)) from e
        base = proxy_dir(project, source.id)
        gen = generations.new(base)
        try:
            if via != "sdk":
                meta = make_ffmpeg_proxy(project, source, cfg.proxy, via, gen, stream, capture, frames, on_progress)
            else:
                meta = make_sdk_proxy(project, source, cfg, sp, gen, stream, capture, on_progress)
            meta = meta.model_copy(update={"fingerprint": fingerprint})
            write_json(gen / "meta.json", meta.model_dump(mode="json"))
            generations.commit(base, gen)
        except BaseException:
            generations.discard(gen)
            raise
        made.append(meta)
    return made, photos
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_proxy.py -q`
Expected: PASS (`18 passed`)

- [ ] **Step 6: Commit**

```bash
git add editz/proxy.py tests/test_proxy.py
git commit -m "feat: equirect proxies from LRV/.insv (v360) or SDK TEMPLATE frames"
```

---

### Task 7: `editz proxy` and `editz preview-view`

**Files:**
- Create: `editz/preview.py`
- Modify: `tests/media.py`
- Modify: `editz/cli.py`
- Test: `tests/test_preview.py`
- Test: `tests/test_cli_proxy.py`

- [ ] **Step 1: Give the test media a way to install a proxy**

In `tests/media.py`, replace:

```python
- new_project: a project with placeholder .insv files (or a real synthetic .insv/LRV).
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
from editz.telemetry import SCHEMAS, timestamp_units
```

with:

```python
from editz.cli import app
from editz.ffprobe import probe_file
from editz.fsutil import write_json
from editz.probe import SourceProbe, load_probe
from editz.project import Project, create_project
from editz.proxy import ProxyMeta, publish_proxy
from editz.telemetry import SCHEMAS, timestamp_units
```

Append to the end of `tests/media.py`:

```python


def install_proxy(project: Project, sid: str, clip: Path) -> None:
    """Use an equirect clip as the source's proxy, as if `editz proxy` had made it from an LRV."""
    info = probe_file(clip)
    publish_proxy(project, sid, clip, ProxyMeta(source=sid, via="lrv", layout="equirect", width=info.width,
                                                height=info.height, fps=info.fps, duration_s=round(info.duration_s, 3)))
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
    assert at_start == project.root / "previews" / SID / f"{SID}_t0.00_y-30_p0_f40_160x90.png"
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
"""editz preview-view: one flat view of a source's proxy at time t -> PNG (an agent tool; proxy space, a hint)."""
from pathlib import Path

from editz.ff import run_ffmpeg
from editz.proc import run_capture
from editz.project import Project, source_dir
from editz.proxy import load_meta, proxy_path
from editz.sdkrun import CaptureRunner
from editz.views import View, view_cmd


class PreviewError(Exception):
    pass


def default_out(project: Project, source_id: str, t: float, view: View) -> Path:
    name = f"{source_id}_t{t:.2f}_y{view.yaw:g}_p{view.pitch:g}_f{view.fov:g}_{view.width}x{view.height}.png"
    return source_dir(project.root, "previews", source_id) / name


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
    insv = ProxyMeta(source=SID, via="insv", layout="two_streams", width=1920, height=960, fps=25, duration_s=24.44)
    monkeypatch.setattr(cli, "run_proxy", lambda project, cfg, force, on_progress: ([insv], []))
    assert "(INSV two_streams)" in runner.invoke(app, ["proxy", "trip"]).output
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
from editz.runtime import build_build_cmd, build_builder_start_cmd, build_cleanup_cmds, build_run_cmd, parse_mount
```

with:

```python
from editz.proxy import ProxyError, run_proxy
from editz.runtime import build_build_cmd, build_builder_start_cmd, build_cleanup_cmds, build_run_cmd, parse_mount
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
        how = f"SDK TEMPLATE, every {m.stride} frame(s)" if m.via == "sdk" else f"{m.via.upper()} {m.layout}"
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
Expected: PASS (`316 passed, 10 skipped`)

- [ ] **Step 11: Commit**

```bash
git add editz/preview.py editz/cli.py tests/media.py tests/test_preview.py tests/test_cli_proxy.py
git commit -m "feat: editz proxy and editz preview-view"
```

---

### Task 8: Telemetry time base and sun elevation

**Files:**
- Create: `editz/timebase.py`
- Create: `editz/sun.py`
- Test: `tests/test_timebase_sun.py`

- [ ] **Step 1: Decisions**

Fixes reviewer findings B1/B2.
- **Units come with provenance** (Task 2). A *verified* unit (X5: µs everywhere) is used as is. A *documented* single unit (`ms`) is used as is; if the sample cadence disagrees it is only flagged. Only *undocumented* (gyro on other cameras) or *contradictory* (`ms|s`, GPS) units are inferred, from **cadence**: the median sample step must give a plausible rate for that stream (gyro 100–5000 Hz, GPS 0.2–50 Hz, …) in exactly one unit, else the unit is unknown and the stream is not used.
- **Coverage is never used:** a 2-hour clip with one minute of ms GPS stays ms (reviewer regression B2).
- **Video t = 0** is `first_timestamp` in its recorded unit, checked against the gyro clock: it must fall between 30 s before the first gyro sample and the last one. If it only fits in another unit (non-verified cameras), that unit is used with a warning; if it fits in none, the telemetry is **unaligned** and its per-second signals are dropped (scored like missing signals, Task 10).
- **No re-anchoring:** samples before t = 0 come out negative (the X5's 0.209 s gyro pre-roll), and a stream that starts late keeps its offset (reviewer regression B1: `[5.1e6, 6.1e6, 7.1e6]` µs against origin 5.0 s → `[0.1, 1.1, 2.1]`).
- `is_epoch()` recognises UTC GPS timestamps (2001–2096), which can't be placed on the camera clock.
- `sun_elevation` uses the Astronomical Almanac's low-precision formulas (≈ 0.01°, no refraction), so no dependency is needed.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_timebase_sun.py`:

```python
from datetime import UTC, datetime

import numpy as np
import pytest

from editz.sun import sun_elevation
from editz.timebase import cadence_unit, is_epoch, origin_seconds, stream_clock, to_seconds


def test_documented_unit_wins_and_is_never_replaced_by_coverage():
    # A 2-hour recording with only its first minute of ms GPS: still ms (reviewer regression B2).
    assert stream_clock(np.array([0, 60_000]), "ms", "gps").unit == "ms"
    c = stream_clock(np.array([0, 1, 2, 3]), "ms", "exposure")  # cadence says s: flagged, not obeyed
    assert (c.unit, c.how) == ("ms", "declared") and "keeping the documented ms" in c.warning


def test_cadence_resolves_undocumented_or_contradictory_units():
    gyro_us = np.arange(0, 2_000_000, 1000)  # 1 kHz in microseconds
    assert stream_clock(gyro_us, "undocumented", "gyro").unit == "us"
    assert stream_clock(np.arange(0, 10_000, 100), "ms|s", "gps").unit == "ms"  # 10 Hz in ms
    assert stream_clock(np.arange(0, 60, 1), "ms|s", "gps").unit == "s"  # 1 Hz in s
    unknown = stream_clock(np.array([0, 5]), "ms|s", "gps")  # too sparse to tell
    assert unknown.unit is None and "not used" in unknown.warning
    assert cadence_unit(np.array([0, 1000]), (100, 5000)) is None


def test_late_samples_keep_their_offset_from_video_start():
    # Video starts at 5e6 us; the stream's first sample arrives 0.1 s later (reviewer regression B1).
    assert to_seconds(np.array([5_100_000, 6_100_000, 7_100_000]), "us", 5.0).tolist() == pytest.approx([0.1, 1.1, 2.1])


def test_origin_is_ms_and_validated_against_the_gyro_clock():
    gyro_s = np.array([4.0, 5.0, 16.0])  # 1 s pre-roll before the video starts at 5.0 s
    assert origin_seconds(5_000, "ms", gyro_s) == (5.0, None)
    assert origin_seconds(5_000, "ms", gyro_s + 20) == (5.0, None)  # gyro starts 15 s late: still aligned
    origin, warning = origin_seconds(5_000_000, "ms", gyro_s)  # only fits as us
    assert origin == pytest.approx(5.0) and "as us" in warning
    assert origin_seconds(99_000_000, "ms", gyro_s)[0] is None  # fits nowhere: unaligned
    assert origin_seconds(None, "ms", gyro_s)[0] is None
    assert origin_seconds(5_000, "ms", None) == (5.0, None)  # no gyro to check against


def test_is_epoch():
    assert is_epoch(np.array([1_792_000_000.0]))
    assert not is_epoch(np.array([5.0, 6.0])) and not is_epoch(np.array([]))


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
"""Telemetry timestamps -> seconds of video time, with explicit units and explicit alignment.

Units come with provenance from Plan 2a's telemetry stage (parquet `timestamp_unit`/`unit_source`,
summary.json `first_timestamp_unit[_source]`): verified for a known camera (X5: microseconds everywhere),
else what the SDK headers document. Only where the headers are silent (gyro) or contradictory
(gps "ms|s") is the unit inferred, from sample cadence, and only when exactly one unit gives a plausible
rate for that stream; otherwise the stream is not used. Coverage of the clip is never used to pick a
unit (a sparse stream would flip units). A documented or verified unit is never overridden, only flagged.

Video t = 0 is summary.json's `first_timestamp`. It is checked against the gyro clock: it must fall
between 30 s before the first gyro sample and the last one. If it only fits in another unit, that unit is
used with a warning; if it fits in none, the telemetry is **unaligned** and its per-second signals are
dropped. Samples are never re-anchored: pre-roll samples get negative times (and fall outside the clip),
and a stream that starts after t = 0 keeps its offset (a late GPS fix, a gyro that starts late).
"""
from dataclasses import dataclass

import numpy as np

UNITS = {"us": 1e-6, "ms": 1e-3, "s": 1.0}
EXPECTED_HZ = {"gyro": (100.0, 5000.0), "gps": (0.2, 50.0), "exposure": (0.5, 500.0), "timelapse": (0.001, 500.0)}
ORIGIN_SLACK_S = 30.0  # the first gyro sample may come at most this long after video t = 0
EPOCH_RANGE = (1.0e9, 4.0e9)  # 2001-09-09 .. 2096-10-02 in seconds


@dataclass(frozen=True)
class StreamClock:
    unit: str | None  # "us" | "ms" | "s", or None when it can't be told
    how: str  # "verified" | "declared" | "cadence" | "unknown"
    warning: str | None = None


def cadence_unit(ts: np.ndarray, hz: tuple[float, float]) -> str | None:
    """The only unit in which the median sample step gives a rate inside hz, or None."""
    steps = np.diff(np.sort(np.asarray(ts, dtype=np.float64)))
    steps = steps[steps > 0]
    if len(steps) < 2:
        return None
    step = float(np.median(steps))
    fits = [u for u, f in UNITS.items() if hz[0] <= 1 / (step * f) <= hz[1]]
    return fits[0] if len(fits) == 1 else None


def stream_clock(ts: np.ndarray, declared: str, stream: str, verified: bool = False) -> StreamClock:
    """Resolve a stream's timestamp unit from its declared unit ("us", "ms", "ms|s", "undocumented", ...)."""
    choices = [u for u in declared.split("|") if u in UNITS]
    if verified and len(choices) == 1:
        return StreamClock(choices[0], "verified")
    cadence = cadence_unit(ts, EXPECTED_HZ.get(stream, (0.001, 1e6)))
    if len(choices) == 1:
        if cadence is None or cadence == choices[0]:
            return StreamClock(choices[0], "declared")
        return StreamClock(choices[0], "declared",
                           f"{stream}: sample cadence suggests {cadence}; keeping the documented {choices[0]}")
    allowed = choices or list(UNITS)
    if cadence in allowed:
        return StreamClock(cadence, "cadence", f"{stream}: unit is {declared}; {cadence} inferred from sample cadence")
    return StreamClock(None, "unknown", f"{stream}: cannot tell the timestamp unit ({declared}); stream not used")


def origin_seconds(
    first_ts: int | None, first_unit: str, gyro_s: np.ndarray | None
) -> tuple[float | None, str | None]:
    """(video t = 0 on the camera clock in seconds, or None if unaligned; warning)."""
    if first_ts is None:
        return None, "summary.json has no first_timestamp: telemetry unaligned"
    if gyro_s is None or len(gyro_s) == 0:
        return first_ts * UNITS[first_unit], None
    lo, hi = float(gyro_s.min()) - ORIGIN_SLACK_S, float(gyro_s.max())
    for unit in [first_unit] + [u for u in UNITS if u != first_unit]:
        origin = first_ts * UNITS[unit]
        if lo <= origin <= hi:
            warning = None if unit == first_unit else (
                f"first_timestamp only fits the gyro clock as {unit} (metaData.h documents {first_unit})")
            return origin, warning
    return None, "first_timestamp does not fit the gyro clock in any unit: telemetry unaligned"


def to_seconds(ts: np.ndarray, unit: str, origin_s: float) -> np.ndarray:
    """Video-relative seconds; samples before t = 0 come out negative (pre-roll), late samples keep their offset."""
    return np.asarray(ts, dtype=np.float64) * UNITS[unit] - origin_s


def is_epoch(seconds: np.ndarray) -> bool:
    """True when timestamps (already in seconds) read as Unix time, i.e. UTC rather than the camera clock."""
    return len(seconds) > 0 and EPOCH_RANGE[0] <= float(np.median(seconds)) <= EPOCH_RANGE[1]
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
Expected: PASS (`10 passed`)

- [ ] **Step 7: Commit**

```bash
git add editz/timebase.py editz/sun.py tests/test_timebase_sun.py
git commit -m "feat: telemetry time base and sun elevation"
```

---

### Task 9: Per-second signals

**Files:**
- Create: `editz/signals.py`
- Test: `tests/test_signals.py`

- [ ] **Step 1: Decisions**

Every signal is one value per second of the clip (bins `[k, k+1)`).
- **Gyro energy:** RMS of |ω| (rad/s) in the second, only when the gyro is aligned (Task 8). `gyro_var` is the variance of |ω| over the clip, for the content type; it needs no alignment.
- **GPS speed peak:** the fastest speed between consecutive fixes in the second (haversine distance / Δt; fixes at 0,0 and jumps above 100 m/s are dropped), only when GPS is on the camera clock and aligned. Hemisphere letters sign the coordinates (`S`, `W` negative). `median_speed` (content type) needs no alignment.
- **UTC GPS** gives `utc_mid`, the time of the clip's middle fix, for the sun. Its per-second speed is left out with a note: there is no reliable link from UTC to video time.
- **Scene change:** the peak `scdet` score in the second, divided by `[candidates] scene_full` (25) and capped at 1.
- **Look appeal** (0..1) = 0.4·exposure (mean luma near 45%) + 0.3·contrast (`YHIGH − YLOW` over 60% of range) + 0.3·colour (`SATAVG` / 64), averaged over the second.
- **Warmth** = mean (V − U)/255, and **luma**; both feed the golden-hour fallback.
- **Frame statistics** come from one ffmpeg pass at `[candidates] analysis_fps` (5) over the horizon band (`crop=iw:ih/2:0:ih/4`, pitch ±45°), downscaled to 256×64, cached by the proxy's size, mtime and the fps.
- **Notes:** every unit, alignment and conversion decision is recorded in `Telemetry.notes` and shown to the user.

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


def _tel(tmp_path: Path, **kw):
    tmp_path.mkdir(parents=True, exist_ok=True)
    project = new_project(tmp_path)
    write_telemetry(project, **kw)
    return load_telemetry(project.telemetry_dir / SID, 12.0)


def test_load_telemetry_camera_clock(tmp_path: Path):
    tel = _tel(tmp_path, speed_mps=5.0)
    assert len(tel.gyro_rms) == 12
    assert tel.gyro_rms[9] > 3.0 > 0.2 > tel.gyro_rms[3]  # the burst is at 9-10 s
    assert tel.gyro_var > 0.5
    assert tel.median_speed == pytest.approx(5.0, rel=0.02)
    assert tel.speed[5] == pytest.approx(5.0, rel=0.05)
    assert tel.fix == pytest.approx((27.7172, 85.3240))
    assert tel.utc_mid is None
    assert not any(n.startswith("gyro") for n in tel.notes)  # X5: verified units, nothing inferred


def test_utc_gps_gives_time_and_median_speed_but_no_placed_speed(tmp_path: Path):
    tel = _tel(tmp_path, speed_mps=5.0, gps_epoch_ms=1_791_800_000_000)
    assert tel.speed is None and tel.median_speed == pytest.approx(5.0, rel=0.02)
    assert tel.utc_mid == pytest.approx(1_791_800_006.0, abs=0.1)
    assert any("UTC" in n for n in tel.notes)
    assert tel.gyro_rms is not None  # gyro stays aligned


def test_pre_roll_and_late_start_keep_video_time(tmp_path: Path):
    for gyro_from in (-2.0, 0.5):  # gyro recorded 2 s before the video starts / starting 0.5 s after it
        tel = _tel(tmp_path / str(gyro_from), gyro_from_s=gyro_from)
        assert tel.gyro_rms[9] > 3.0 > 0.3 > tel.gyro_rms[8]  # the burst is still at 9-10 s


def test_delayed_gps_fix_is_not_shifted_to_zero(tmp_path: Path):
    tel = _tel(tmp_path, speed_mps=5.0, gps_from_s=3.0)
    assert tel.speed[:2].tolist() == [0.0, 0.0]
    assert tel.speed[5] == pytest.approx(5.0, rel=0.05)


def test_other_camera_falls_back_to_documented_units_and_cadence(tmp_path: Path):
    # Not an X5: the headers' "ms" first_timestamp doesn't fit the (us) gyro clock, gyro unit from cadence.
    tel = _tel(tmp_path, camera="Insta360 X4")
    assert tel.gyro_rms[9] > 3.0
    assert "gyro: unit is undocumented; us inferred from sample cadence" in tel.notes
    assert any("only fits the gyro clock as us" in n for n in tel.notes)


def test_real_x5_layout_with_pre_roll(tmp_path: Path):
    # The verified X5 file: gyro starts 0.209 s before first_timestamp, all on one us clock.
    tel = _tel(tmp_path, gyro_from_s=-0.209, origin_us=2_033_409)
    assert len(tel.gyro_rms) == 12 and tel.gyro_rms[9] > 3.0 > 0.3 > tel.gyro_rms[8]


def test_unaligned_telemetry_drops_per_second_signals(tmp_path: Path):
    tel = _tel(tmp_path, speed_mps=5.0, first_timestamp=99_999_999_999)
    assert tel.gyro_rms is None and tel.speed is None
    assert tel.gyro_var > 0.5 and tel.median_speed == pytest.approx(5.0, rel=0.02)  # still fine for the type
    assert any("unaligned" in n for n in tel.notes)


def test_load_telemetry_degrades_gracefully(tmp_path: Path):
    project = new_project(tmp_path)
    assert load_telemetry(project.telemetry_dir / SID, 12.0).gyro_rms is None  # no telemetry at all
    write_telemetry(project, speed_mps=None, burst=None)
    tel = load_telemetry(project.telemetry_dir / SID, 12.0)
    assert tel.speed is None and tel.fix is None and tel.utc_mid is None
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
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq

from editz.ff import ffmpeg, run_ffmpeg
from editz.fsutil import read_json, write_json
from editz.proc import run_capture
from editz.sdkrun import CaptureRunner
from editz.telemetry import timestamp_units
from editz.timebase import UNITS, is_epoch, origin_seconds, stream_clock, to_seconds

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
    gyro_rms: np.ndarray | None = None  # per second of video, rad/s; None if missing or unaligned
    gyro_var: float | None = None  # variance of |angular speed| (rad/s)^2; needs no alignment
    speed: np.ndarray | None = None  # per-second peak, m/s; None if missing or unaligned
    median_speed: float | None = None  # m/s; needs no alignment
    fix: tuple[float, float] | None = None  # first valid (lat, lon), signed degrees
    utc_mid: float | None = None  # Unix time of the middle GPS fix, when GPS timestamps are UTC
    notes: list[str] = field(default_factory=list)  # unit/alignment warnings, shown to the user


def _signed(values: np.ndarray, hemi: list[str], negative: str) -> np.ndarray:
    sign = np.array([-1.0 if h == negative else 1.0 for h in hemi])
    named = np.array([h in ("N", "S", "E", "W") for h in hemi])
    return np.where(named, np.abs(values) * sign, values)


def haversine_m(lat1, lon1, lat2, lon2) -> np.ndarray:
    p1, p2 = np.radians(lat1), np.radians(lat2)
    dp, dl = p2 - p1, np.radians(np.asarray(lon2) - np.asarray(lon1))
    a = np.sin(dp / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_M * np.arcsin(np.sqrt(np.clip(a, 0, 1)))


def declared_unit(path: Path, stream: str, camera_type: str) -> tuple[str, bool]:
    """(unit, verified) from the parquet's metadata; files without it get the camera's table."""
    meta = pq.read_schema(path).metadata or {}
    unit, source = meta.get(b"timestamp_unit"), meta.get(b"unit_source")
    if unit and source:
        return unit.decode(), source.decode().startswith("verified")
    unit, source = timestamp_units(camera_type)[stream]
    return unit, source.startswith("verified")


def _declared(path: Path, stream: str, camera: str) -> tuple[str, str, bool]:
    unit, verified = declared_unit(path, stream, camera)
    return unit, stream, verified


def _speeds(lat: np.ndarray, lon: np.ndarray, t: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(midpoint times, m/s) between consecutive fixes; glitches dropped."""
    dist = haversine_m(lat[:-1], lon[:-1], lat[1:], lon[1:])
    dt = np.diff(t)
    with np.errstate(divide="ignore", invalid="ignore"):
        v = np.where(dt > 0, dist / np.where(dt > 0, dt, 1), np.nan)
    ok = np.isfinite(v) & (v < MAX_SPEED_MPS)
    return ((t[:-1] + t[1:]) / 2)[ok], v[ok]


def load_telemetry(tel_dir: Path, duration_s: float) -> Telemetry:
    """Read Plan 2a's telemetry/<id>/ folder. Missing, unknown-unit or unaligned parts stay None, with a note."""
    out = Telemetry()
    summary_file = tel_dir / "summary.json"
    if not summary_file.exists():
        return out
    summary = read_json(summary_file)
    camera = summary.get("camera_type", "")
    first = summary.get("first_timestamp")
    first_unit = summary.get("first_timestamp_unit") or timestamp_units(camera)["first_timestamp"][0]
    n = n_seconds(duration_s)
    gyro_s = None
    origin, note = None, None
    gyro_path = tel_dir / "gyro.parquet"
    gyro = pq.read_table(gyro_path).to_pydict() if gyro_path.exists() else None
    if gyro and len(gyro["timestamp"]) >= 2:
        ts = np.array(gyro["timestamp"])
        clock = stream_clock(ts, *_declared(gyro_path, "gyro", camera))
        out.notes += [clock.warning] if clock.warning else []
        if clock.unit:
            gyro_s = ts * UNITS[clock.unit]
            w = np.sqrt(np.array(gyro["gx"]) ** 2 + np.array(gyro["gy"]) ** 2 + np.array(gyro["gz"]) ** 2)
            if np.percentile(w, 99) > DEG_PER_S_HINT:
                w = np.radians(w)
                out.notes.append("gyro: values look like deg/s; converted to rad/s")
            origin, note = origin_seconds(first, first_unit, gyro_s)
            if origin is not None:
                t = to_seconds(ts, clock.unit, origin)
                inside = (t >= 0) & (t < duration_s)
                out.gyro_rms = per_second(t, w, n, "rms")
                out.gyro_var = float(np.var(w[inside])) if inside.any() else float(np.var(w))
            else:
                out.gyro_var = float(np.var(w))
    if gyro_s is None:
        origin, note = origin_seconds(first, first_unit, None)
    out.notes += [note] if note else []
    gps_path = tel_dir / "gps.parquet"
    gps = pq.read_table(gps_path).to_pydict() if gps_path.exists() else None
    if gps and gps["timestamp"]:
        lat = _signed(np.array(gps["latitude"]), gps["north_south"], "S")
        lon = _signed(np.array(gps["longitude"]), gps["east_west"], "W")
        ts = np.array(gps["timestamp"], dtype=np.float64)
        valid = (lat != 0) | (lon != 0)
        lat, lon, ts = lat[valid], lon[valid], ts[valid]
        if len(ts):
            out.fix = (float(lat[0]), float(lon[0]))
            clock = stream_clock(ts, *_declared(gps_path, "gps", camera))
            out.notes += [clock.warning] if clock.warning else []
            if clock.unit:
                secs = ts * UNITS[clock.unit]
                if len(ts) >= 2:
                    mid, v = _speeds(lat, lon, secs)
                    out.median_speed = float(np.median(v)) if len(v) else None
                if is_epoch(secs):
                    out.utc_mid = float(np.median(secs))
                    out.notes.append("gps: timestamps are UTC, not the camera clock; speed peaks not placed in time")
                elif origin is not None and len(ts) >= 2 and len(v):
                    out.speed = per_second(mid - origin, v, n, "max")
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
Expected: PASS (`15 passed`)

- [ ] **Step 6: Commit**

```bash
git add editz/signals.py tests/test_signals.py
git commit -m "feat: per-second gyro, GPS speed, scene and look signals"
```

---

### Task 10: Scoring maths

**Files:**
- Create: `editz/scoring.py`
- Test: `tests/test_scoring.py`

- [ ] **Step 1: Decisions**

- The spec's formula, per second: `score = w_gyro·gyro + w_speed·speed + w_scene·scene + w_look·look`, with the spec's defaults (travel 0.15/0.15/0.30/0.40, action 0.35/0.25/0.20/0.20) from `[candidates.travel|action]`.
- **Content type** per source (spec: "sustained speed or gyro variance above a threshold means action"): median GPS speed ≥ `action_speed_mps` (3 m/s, faster than walking) or gyro variance ≥ `action_gyro_var` (0.5 (rad/s)², i.e. a 0.7 rad/s ≈ 40°/s spread). `content_type = "travel" | "action"` in config overrides.
- **Missing or unaligned signals** (no telemetry, no GPS fix, unknown units, UTC-only GPS, `first_timestamp` that fits no clock) are dropped and the remaining weights rescaled to sum to 1, so such a clip isn't penalised against one with aligned telemetry. This is a deviation from a literal reading of the formula, recorded in the self-review.
- **Normalisation** to 0..1 happens in Task 11: gyro by the project-wide 95th percentile (unit-free, with a floor of `gyro_floor` = 1 rad/s so calm footage doesn't stretch noise to full scale), speed by `speed_full_mps` (20 m/s), scene by `scene_full`; look is already 0..1.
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

### Task 11: Candidates stage

**Files:**
- Create: `editz/candidates.py`
- Test: `tests/test_candidates.py`

- [ ] **Step 1: Decisions**

**Ranking and ids:**
- All video sources are scored and their windows pooled. Windows are sorted by peak score (ties: source id, then start), and the top `[candidates] top_n` (40, the spec's Scout budget) are kept and ranked 1..N.
- A candidate id is `<source>-<peak ms, 7 digits>`: unique per source and stable across re-runs.

**Keyframes (4–6 per candidate, for Scout; proxy-space hints):**
- k1–k4 are `direction` views at the peak: yaw 0/90/180/−90, 100° wide, 640×360. Four 100° views cover the whole horizon with 10° overlap, so Scout chooses the best yaw itself.
- k5 (and k6 for windows ≥ 4 s) are `moment` views at 15% and 85% through the window, facing the **active yaw**: the 45° sector with the most change between peak ± 0.25 s, or with the most detail on a static shot.

**Golden hour:** Assumption 5.

**Freshness** (reviewer regression B3): `candidates.json` stores `candidates_fingerprint()`, a hash of:
- video source ids, files and LRVs;
- each proxy's fingerprint and file stat;
- each source's telemetry files (stats);
- the whole `[candidates]` config;
- a schema version.

`current_candidates()` reuses the file only when that matches **and** every referenced keyframe exists. Adding a clip, rebuilding a proxy, re-extracting telemetry or changing a weight therefore all recompute.

**Per-source cache:** signals live in `analysis/<id>/signals.json` under their own fingerprint (proxy, telemetry, duration, analysis fps, scene scale). Re-scoring after adding a clip or changing weights decodes nothing that didn't change.

**Publishing** (reviewer regressions B3b/B3c): keyframes and `candidates.json` go into a new `candidates/gen-<n>/`. The generation is validated (every keyframe exists, non-empty), then committed through `generations.py`. A failed render, a failed write or a failed manifest switch leaves the previous result live with all its keyframes.

**Paths:** keyframe paths are recorded relative to the project folder from the unresolved generation path. `source_dir()` resolves symlinks, and `/tmp` is one on macOS.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_candidates.py`:

```python
from pathlib import Path

import numpy as np
import pytest
from media import equirect_clip, install_proxy, moving_box_clip, needs_ffmpeg, new_project, write_telemetry

import editz.generations as generations
from editz.candidates import (
    CandidatesError, active_yaw, candidates_fingerprint, current_candidates, golden_hour, load_candidates,
    moment_times, run_candidates,
)
from editz.ff import FFmpegError
from editz.config import CandidatesConfig, Config
from editz.ffprobe import probe_file
from editz.project import load_project
from editz.scoring import Window
from editz.signals import FrameSeries, Telemetry

SUNSET_KTM_MS = 1_791_805_500_000  # 2026-10-12 11:45 UTC: the sun is ~1 degree up in Kathmandu


def _fs(warmth: float, luma: float) -> FrameSeries:
    z = np.zeros(10)
    return FrameSeries(scene=z, look=z, warmth=np.full(10, warmth), luma=np.full(10, luma))


def test_golden_hour_from_sun_when_gps_has_time():
    tel = Telemetry(fix=(27.7172, 85.3240), utc_mid=SUNSET_KTM_MS / 1000)
    assert golden_hour(tel, _fs(0, 0.5), Window(0, 4, 2, 1), CandidatesConfig()) == (True, "sun", 0.94)
    noon = Telemetry(fix=(27.7172, 85.3240), utc_mid=SUNSET_KTM_MS / 1000 - 5.5 * 3600)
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
    assert (project.root / "analysis" / sid / "signals.json").exists()
    assert (project.root / "analysis" / sid / "scores.json").exists()
    assert result.fingerprint == candidates_fingerprint(project, Config())
    assert current_candidates(project, Config()) == result
    (project.root / c.keyframes[0].path).unlink()  # a referenced keyframe went missing: not current
    assert current_candidates(project, Config()) is None


@needs_ffmpeg
def test_candidates_action_with_gps_sun(tmp_path: Path):
    project, (sid,) = _project(tmp_path)
    write_telemetry(project, sid, gps_epoch_ms=SUNSET_KTM_MS)  # gyro burst at 9-10 s, GPS on UTC
    result = run_candidates(project, Config())
    src = result.sources[0]
    assert src.content_type == "action"
    # UTC GPS can't be placed on the video timeline: speed is dropped and the action weights rescaled
    assert src.weights == pytest.approx({"gyro": 0.4667, "scene": 0.2667, "look": 0.2667})
    assert any("UTC" in n for n in src.notes)
    c = result.candidates[0]
    assert set(c.signals) == {"gyro", "scene", "look"}
    assert c.out_s >= 9.5  # the gyro burst pulls the window towards 9-10 s
    assert (c.golden_hour, c.golden_basis) == (True, "sun")
    assert c.sun_elevation == pytest.approx(1.0, abs=0.3)


@needs_ffmpeg
def test_candidates_use_camera_clock_gps_speed(tmp_path: Path):
    project, (sid,) = _project(tmp_path)
    write_telemetry(project, sid, burst=None, speed_mps=1.0)  # GPS on the camera clock: aligned
    result = run_candidates(project, Config())
    assert result.sources[0].weights == {"gyro": 0.15, "speed": 0.15, "scene": 0.3, "look": 0.4}
    assert set(result.candidates[0].signals) == {"gyro", "speed", "scene", "look"}


@needs_ffmpeg
def test_candidates_ranked_across_sources_and_capped(tmp_path: Path):
    project, sids = _project(tmp_path, n_sources=2)
    result = run_candidates(project, Config())
    assert [(c.rank, c.source) for c in result.candidates] == [(1, sids[0]), (2, sids[1])]
    capped = run_candidates(project, Config(candidates=CandidatesConfig(top_n=1)))
    assert len(capped.candidates) == 1
    assert not (project.root / result.candidates[1].keyframes[0].path).exists()  # old generation removed


def test_candidates_need_proxies(tmp_path: Path):
    project = new_project(tmp_path)
    with pytest.raises(CandidatesError, match="editz proxy"):
        run_candidates(project, Config())
    with pytest.raises(CandidatesError, match="editz candidates trip"):
        load_candidates(project)


@needs_ffmpeg
def test_failed_regeneration_keeps_the_previous_result(tmp_path: Path):
    """Reviewer regression B3b: a forced rebuild that fails part-way leaves the old result intact."""
    project, _ = _project(tmp_path)
    old = run_candidates(project, Config())
    old_paths = [project.root / k.path for c in old.candidates for k in c.keyframes]
    assert old_paths and all(p.is_file() for p in old_paths)
    with pytest.raises(FFmpegError):
        run_candidates(project, Config(), run=lambda cmd, timeout: (1, "", "injected render failure"))
    assert all(p.is_file() for p in old_paths)
    assert load_candidates(project) == old
    assert [p.name for p in (project.root / "candidates").iterdir() if p.name.startswith("gen-")] == ["gen-1"]


@needs_ffmpeg
def test_failed_commit_keeps_the_previous_result(tmp_path: Path, monkeypatch):
    """Reviewer regression B3c: even a failure at the very last step (the manifest write) leaves the old
    candidates.json live with every keyframe it references."""
    project, _ = _project(tmp_path)
    old = run_candidates(project, Config())
    real = generations.write_json

    def fail_manifest(path, data):
        if path.name == "current.json":
            raise OSError("injected manifest failure")
        return real(path, data)

    monkeypatch.setattr(generations, "write_json", fail_manifest)
    with pytest.raises(OSError, match="injected"):
        run_candidates(project, Config(candidates=CandidatesConfig(top_n=1)))
    monkeypatch.undo()
    assert load_candidates(project) == old
    assert all((project.root / k.path).is_file() for c in old.candidates for k in c.keyframes)


@needs_ffmpeg
def test_signals_cached_per_source(tmp_path: Path):
    project, (sid,) = _project(tmp_path)
    run_candidates(project, Config())
    cache = project.root / "analysis" / sid / "signals.json"
    before = cache.stat().st_mtime_ns
    run_candidates(project, Config(candidates=CandidatesConfig(top_n=1)))  # scoring config only: cache reused
    assert cache.stat().st_mtime_ns == before
    write_telemetry(project, sid)  # new telemetry: recomputed
    run_candidates(project, Config())
    assert cache.stat().st_mtime_ns != before


@needs_ffmpeg
def test_project_behind_a_symlink(tmp_path: Path):
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")  # like /tmp -> /private/tmp on macOS
    _project(tmp_path / "link")
    project = load_project(tmp_path / "link" / "projects", "trip")  # by name, as the CLI does: root not resolved
    result = run_candidates(project, Config())
    k = result.candidates[0].keyframes[0]
    assert k.path.startswith("candidates/gen-1/keyframes/") and (project.root / k.path).is_file()
```

- [ ] **Step 3: Run them to verify they fail**

Run: `uv run pytest tests/test_candidates.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.candidates'`

- [ ] **Step 4: Implement `editz/candidates.py`**

Create `editz/candidates.py`:

```python
"""editz candidates: rank 2-8 s windows across every source -> candidates/gen-<n>/{candidates.json,keyframes/}.

Per source: per-second signals (signals.py), content type and weights (scoring.py), smoothing and
peak-picking. Then the top [candidates] top_n windows across all sources get a golden-hour flag, the
yaw with the most motion, and 4-6 flat keyframes for Scout:
  k1-k4  "direction": at the peak, yaw 0/90/180/-90, 100 deg wide (4 x 100 > 360: the whole horizon,
         with overlap), so Scout can pick the best yaw without guessing where the action is;
  k5(-k6) "moment": early and late in the window (one, late, for windows under 4 s) at the most-active
         yaw, so Scout sees how the moment develops where it happens.
All yaw/pitch here are proxy-space scouting hints (see the coordinate contract in track.py).

Freshness: candidates.json records a fingerprint of everything it depends on (source ids and files,
proxy fingerprints, telemetry, [candidates] config, schema version). It is reused only when that matches
and every keyframe it references exists. Per-source signals are cached separately in
analysis/<id>/signals.json under their own fingerprint, so adding one clip doesn't re-decode the others.
candidates.json and its keyframes are written into a new generation folder; candidates/current.json is
repointed (the only commit point, generations.py) after everything rendered, so a failed or interrupted
run leaves the previous result live. Always read through load_candidates()/candidates_path().
"""
import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, ValidationError

from editz import generations
from editz.config import CandidatesConfig, Config
from editz.ff import BytesRunner, ffmpeg, gray_frame, run_bytes, run_ffmpeg
from editz.fsutil import read_json, write_json
from editz.proc import run_capture
from editz.project import Project, Source, source_dir
from editz.proxy import ProxyError, load_meta, proxy_path
from editz.scoring import (
    Window, classify, combine, effective_weights, pick_windows, robust_scale, smooth, window_means,
)
from editz.sdkrun import CaptureRunner
from editz.signals import FrameSeries, Telemetry, frame_series, frame_stats, load_telemetry, n_seconds
from editz.sun import sun_elevation
from editz.views import View, wrap_yaw

CANDIDATES_VERSION = 2
SIGNALS_VERSION = 2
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
    notes: list[str] = []  # telemetry unit/alignment warnings


class CandidatesFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[2] = 2
    fingerprint: str = ""  # candidates_fingerprint() of the inputs this was computed from
    sources: list[SourceAnalysis] = []
    candidates: list[Candidate] = []


def candidates_dir(project: Project) -> Path:
    return project.root / "candidates"


def candidates_path(project: Project) -> Path:
    """The live candidates.json (raises CandidatesError if nothing was committed yet)."""
    gen = generations.current(candidates_dir(project))
    if gen is None or not (gen / "candidates.json").is_file():
        raise CandidatesError(f"no candidates yet; run `editz candidates {project.name}`")
    return gen / "candidates.json"


def load_candidates(project: Project) -> CandidatesFile:
    path = candidates_path(project)
    try:
        return CandidatesFile.model_validate(read_json(path))
    except (ValueError, ValidationError) as e:
        raise CandidatesError(f"{path} is unreadable or from an older editz ({e}); re-run `editz candidates`") from e


def _digest(payload) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _stat(path: Path) -> list | None:
    return [path.name, path.stat().st_size, path.stat().st_mtime_ns] if path.exists() else None


def telemetry_fingerprint(project: Project, source_id: str) -> str | None:
    tel = source_dir(project.root, "telemetry", source_id)
    if not (tel / "summary.json").exists():
        return None
    return _digest([_stat(tel / name) for name in sorted(os.listdir(tel)) if not name.startswith(".")])


def _proxy_fingerprint(project: Project, source_id: str) -> str | None:
    try:
        meta = load_meta(project, source_id)
    except (ProxyError, ValueError):
        return None
    return _digest([meta.fingerprint, _stat(proxy_path(project, source_id))])


def _videos(project: Project) -> list[Source]:
    return [s for s in project.manifest.sources if s.kind == "video"]


def candidates_fingerprint(project: Project, cfg: Config) -> str:
    """Everything candidates.json depends on. Missing proxies/telemetry count as None (and so as a change)."""
    return _digest({
        "v": CANDIDATES_VERSION,
        "config": cfg.candidates.model_dump(mode="json"),
        "sources": [{"id": s.id, "files": s.files, "lrv": s.lrv, "proxy": _proxy_fingerprint(project, s.id),
                     "telemetry": telemetry_fingerprint(project, s.id)} for s in _videos(project)],
    })


def current_candidates(project: Project, cfg: Config) -> CandidatesFile | None:
    """The existing candidates.json if it is up to date and every keyframe it references exists, else None."""
    try:
        result = load_candidates(project)
    except CandidatesError:
        return None
    if result.fingerprint != candidates_fingerprint(project, cfg):
        return None
    for c in result.candidates:
        for k in c.keyframes:
            path = project.root / k.path
            if not path.is_file() or path.stat().st_size == 0:
                return None
    return result


def golden_hour(tel: Telemetry, fs: FrameSeries, w: Window, cfg: CandidatesConfig) -> tuple[bool, str, float | None]:
    """Sun elevation at the GPS fix when GPS gives UTC time, else warm light at moderate exposure.

    UTC GPS timestamps can't be placed on the video timeline (see timebase.py), so the sun is taken at the
    clip's middle fix; it moves ~0.25 degrees a minute, so this is fine for clips up to tens of minutes.
    """
    if tel.fix is not None and tel.utc_mid is not None:
        elev = sun_elevation(tel.fix[0], tel.fix[1], datetime.fromtimestamp(tel.utc_mid, UTC))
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
    project: Project, gen: Path, proxy: Path, cand_id: str, w: Window, yaw: float, cfg: CandidatesConfig,
    run: CaptureRunner = run_capture,
) -> list[Keyframe]:
    """Render into <gen>/keyframes/<cand_id>/; paths are recorded relative to the project folder."""
    out_dir = source_dir(gen, "keyframes", cand_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    size = (cfg.keyframe_width, cfg.keyframe_height)
    # gen is project.root/candidates/gen-<n> (source_dir resolves symlinks, so don't derive paths from out_dir)
    rel = lambda name: str((gen / "keyframes" / cand_id / name).relative_to(project.root))  # noqa: E731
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


def _arr(x) -> list | None:
    return None if x is None else np.asarray(x, dtype=np.float64).tolist()


def source_signals(
    project: Project, source: Source, duration_s: float, cfg: CandidatesConfig, run: CaptureRunner = run_capture
) -> tuple[Telemetry, FrameSeries]:
    """Per-source signals, cached in analysis/<id>/signals.json under their own fingerprint."""
    out = source_dir(project.root, "analysis", source.id)
    key = _digest({"v": SIGNALS_VERSION, "proxy": _proxy_fingerprint(project, source.id),
                   "telemetry": telemetry_fingerprint(project, source.id), "duration_s": duration_s,
                   "analysis_fps": cfg.analysis_fps, "scene_full": cfg.scene_full})
    cache = out / "signals.json"
    if cache.exists():
        data = read_json(cache)
        if data.get("key") == key:
            tel = data["telemetry"]
            opt = lambda v: None if v is None else np.array(v)  # noqa: E731
            return (Telemetry(gyro_rms=opt(tel["gyro_rms"]), gyro_var=tel["gyro_var"], speed=opt(tel["speed"]),
                              median_speed=tel["median_speed"], fix=tuple(tel["fix"]) if tel["fix"] else None,
                              utc_mid=tel["utc_mid"], notes=tel["notes"]),
                    FrameSeries(**{k: np.array(v) for k, v in data["frames"].items()}))
    tel = load_telemetry(source_dir(project.root, "telemetry", source.id), duration_s)
    stats = frame_stats(proxy_path(project, source.id), cfg.analysis_fps, out / "frames.json", run)
    fs = frame_series(stats, n_seconds(duration_s), cfg.scene_full)
    write_json(cache, {
        "key": key,
        "telemetry": {"gyro_rms": _arr(tel.gyro_rms), "gyro_var": tel.gyro_var, "speed": _arr(tel.speed),
                      "median_speed": tel.median_speed, "fix": list(tel.fix) if tel.fix else None,
                      "utc_mid": tel.utc_mid, "notes": tel.notes},
        "frames": {k: _arr(getattr(fs, k)) for k in ("scene", "look", "warmth", "luma")},
    })
    return tel, fs


def publish_candidates(project: Project, result: CandidatesFile) -> Path:
    """Commit a CandidatesFile whose keyframes already exist (e.g. hand-edited, or in tests) as a new generation."""
    _validate(project, result)
    base = candidates_dir(project)
    gen = generations.new(base)
    try:
        write_json(gen / "candidates.json", result.model_dump(mode="json"))
        generations.commit(base, gen)
    except BaseException:
        generations.discard(gen)
        raise
    return gen / "candidates.json"


def _validate(project: Project, result: CandidatesFile) -> None:
    for c in result.candidates:
        for k in c.keyframes:
            path = project.root / k.path
            if not path.is_file() or path.stat().st_size == 0:
                raise CandidatesError(f"keyframe {k.path} was not rendered")


def run_candidates(
    project: Project, cfg: Config, run: CaptureRunner = run_capture, frames: BytesRunner = run_bytes
) -> CandidatesFile:
    c = cfg.candidates
    videos = _videos(project)
    if not videos:
        raise CandidatesError("no video sources in the project")
    fingerprint = candidates_fingerprint(project, cfg)
    loaded = []
    for source in videos:
        try:
            meta = load_meta(project, source.id)
        except ProxyError as e:
            raise CandidatesError(str(e)) from e
        tel, fs = source_signals(project, source, meta.duration_s, c, run)
        loaded.append((source, meta, tel, fs))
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
        write_json(source_dir(project.root, "analysis", source.id) / "scores.json", {
            "weights": weights, "content_type": kind,
            **{k: np.round(v, 4).tolist() for k, v in signals.items()},
            "score": np.round(raw, 4).tolist(), "smoothed": np.round(smoothed, 4).tolist(),
        })
        analyses.append(SourceAnalysis(id=source.id, content_type=kind, reason=reason, duration_s=meta.duration_s,
                                       weights={k: round(v, 4) for k, v in weights.items()}, windows=len(windows),
                                       notes=tel.notes))
        pool += [(source.id, w, kind, window_means(signals, w), tel, fs) for w in windows]

    pool.sort(key=lambda p: (-p[1].score, p[0], p[1].in_s))
    base = candidates_dir(project)
    gen = generations.new(base)
    try:
        candidates: list[Candidate] = []
        for rank, (sid, w, kind, means, tel, fs) in enumerate(pool[: c.top_n], start=1):
            cand_id = f"{sid}-{round(w.peak_s * 1000):07d}"  # one peak per second bin: unique per source
            proxy = proxy_path(project, sid)
            yaw = active_yaw(proxy, max(0.0, w.peak_s - 0.25), min(durations[sid] - 0.05, w.peak_s + 0.25), frames)
            golden, basis, elev = golden_hour(tel, fs, w, c)
            candidates.append(Candidate(
                id=cand_id, rank=rank, source=sid, in_s=w.in_s, out_s=w.out_s, peak_s=w.peak_s, score=w.score,
                content_type=kind, signals=means, golden_hour=golden, golden_basis=basis, sun_elevation=elev,
                active_yaw=yaw, keyframes=render_keyframes(project, gen, proxy, cand_id, w, yaw, c, run),
            ))
        result = CandidatesFile(fingerprint=fingerprint, sources=analyses, candidates=candidates)
        _validate(project, result)
        write_json(gen / "candidates.json", result.model_dump(mode="json"))
        generations.commit(base, gen)
    except BaseException:
        generations.discard(gen)
        raise
    return result
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_candidates.py -q`
Expected: PASS (`13 passed`)

- [ ] **Step 6: Commit**

```bash
git add editz/candidates.py tests/test_candidates.py
git commit -m "feat: fingerprinted, generation-published candidates with keyframes"
```

---

### Task 12: `editz candidates`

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
from editz.candidates import (
    Candidate, CandidatesError, CandidatesFile, SourceAnalysis, candidates_fingerprint, publish_candidates,
)
from editz.cli import app
from editz.project import add_sources, load_project
from editz.status import read_status

runner = CliRunner()


def _cands(fingerprint: str = "") -> CandidatesFile:
    c = Candidate(id=f"{SID}-0005500", rank=1, source=SID, in_s=4, out_s=8, peak_s=5.5, score=0.7,
                  content_type="travel", signals={"look": 0.9}, golden_hour=True, golden_basis="frames",
                  active_yaw=-22.5, keyframes=[])
    s = SourceAnalysis(id=SID, content_type="travel", reason="slow", duration_s=12, weights={"look": 1.0}, windows=1)
    return CandidatesFile(fingerprint=fingerprint, sources=[s], candidates=[c])


def test_candidates_runs_then_skips(tmp_path: Path, monkeypatch):
    root = cli_new(tmp_path)
    calls = []

    def fake(project, cfg):
        calls.append([s.id for s in project.manifest.sources])
        result = _cands(candidates_fingerprint(project, cfg))
        publish_candidates(project, result)
        return result

    monkeypatch.setattr(cli, "run_candidates", fake)
    result = runner.invoke(app, ["candidates", "trip"])
    assert result.exit_code == 0, result.output
    assert f"#1 {SID}-0005500  4-8 s  score 0.700  yaw -22.5  golden hour" in result.output
    assert read_status(root, "candidates").status == "ok"
    result = runner.invoke(app, ["candidates", "trip"])
    assert result.exit_code == 0 and len(calls) == 1
    assert read_status(root, "candidates").status == "skipped"
    assert runner.invoke(app, ["candidates", "trip", "--force"]).exit_code == 0 and len(calls) == 2


def test_adding_a_source_invalidates_candidates(tmp_path: Path, monkeypatch):
    """Reviewer regression B3: after `editz add`, candidates are recomputed with the new clip."""
    root = cli_new(tmp_path)
    calls = []

    def fake(project, cfg):
        calls.append([s.id for s in project.manifest.sources])
        result = _cands(candidates_fingerprint(project, cfg))
        publish_candidates(project, result)
        return result

    monkeypatch.setattr(cli, "run_candidates", fake)
    assert runner.invoke(app, ["candidates", "trip"]).exit_code == 0
    (tmp_path / "more").mkdir()
    (tmp_path / "more" / "VID_20261013_080000_00_001.insv").write_bytes(b"y")
    add_sources(load_project(root.parent, "trip"), [tmp_path / "more"])
    result = runner.invoke(app, ["candidates", "trip"])
    assert result.exit_code == 0, result.output
    assert calls == [[SID], [SID, "VID_20261013_080000_001"]]


def test_changed_config_invalidates_candidates(tmp_path: Path, monkeypatch):
    cli_new(tmp_path)
    calls = []

    def fake(project, cfg):
        calls.append(1)
        result = _cands(candidates_fingerprint(project, cfg))
        publish_candidates(project, result)
        return result

    monkeypatch.setattr(cli, "run_candidates", fake)
    assert runner.invoke(app, ["candidates", "trip"]).exit_code == 0
    cfg = tmp_path / "config.toml"
    cfg.write_text("[candidates]\ntop_n = 5\n")
    monkeypatch.setenv("EDITZ_CONFIG", str(cfg))
    assert runner.invoke(app, ["candidates", "trip"]).exit_code == 0 and len(calls) == 2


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
from editz.candidates import CandidatesError, candidates_path, current_candidates, run_candidates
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
            result = None if force else current_candidates(project, cfg)
            if result is not None:
                run.skip("candidates.json is up to date (use --force to redo)")
            else:
                result = run_candidates(project, cfg)
    except (CandidatesError, ProjectError, ProxyError, FFmpegError) as e:
        raise _fail(str(e)) from e
    for s in result.sources:
        typer.echo(f"{s.id}: {s.content_type} ({s.reason}); {s.windows} window(s)")
        for note in s.notes:
            typer.echo(f"  ! {s.id}: {note}", err=True)
    for c in result.candidates[:10]:
        golden = "  golden hour" if c.golden_hour else ""
        typer.echo(f"#{c.rank} {c.id}  {c.in_s:g}-{c.out_s:g} s  score {c.score:.3f}  yaw {c.active_yaw:g}{golden}")
    typer.echo(f"{len(result.candidates)} candidate(s) -> {candidates_path(project)}")
```

- [ ] **Step 5: Run the suite**

Run: `uv run pytest -q`
Expected: PASS (`370 passed, 10 skipped`)

- [ ] **Step 6: Commit**

```bash
git add editz/cli.py tests/test_cli_candidates.py
git commit -m "feat: editz candidates (recomputes when inputs change)"
```

---

### Task 13: Beat analysis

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

### Task 14: Music catalog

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

### Task 15: Jamendo fetch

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

### Task 16: `editz music scan|fetch|add` and `editz beats`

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
from editz.candidates import CandidatesError, candidates_path, current_candidates, run_candidates
from editz.config import Config, SdkConfig, find_config_path, load_config, projects_root
```

with:

```python
from editz.beats import BeatsError, beats_for
from editz.candidates import CandidatesError, candidates_path, current_candidates, run_candidates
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
Expected: PASS (`390 passed, 10 skipped`)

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

### Task 17: Subject tracking core

**Files:**
- Create: `editz/track.py`
- Test: `tests/test_track.py`

- [ ] **Step 1: Decisions**

**Inputs and spaces (the coordinate contract at the top of this plan):**
- `proxy_input(project, id)` reads the live proxy: `space: "proxy"`, stabilization `{"by": "proxy (<via>)", "flowstate": false}`.
- `stitched_input(project, key)` reads a Plan 2a `stitched/<key>/` entry that `cached_result()` accepts: `space: "stitched"`.
  - SDK frames (`kind: "frames"`): each file's source time comes from `result.json`'s `frame_map` (frame / fps), so multi-range entries are handled and nothing is invented in the gaps. For each sample time, the nearest frame within half a sample is used, and the picks are fed through numbered symlinks to ffmpeg's image2 demuxer (the concat demuxer jitters image durations). The stabilization comes from the entry's `job.json` params: stitch type, FlowState, direction lock.
  - Imported Studio clips (`kind: "video"`) are read directly and marked `import-stitched`.
  - Times are source seconds: the entry's `frame_range[0] / fps` is its t0.

**Views:** each sampled frame (`[track] fps` = 5) becomes 4 square flat views (yaw 0/90/180/−90 at 100°, `view_size` 640, YOLO's native size), rendered in **one** ffmpeg pass (`split=4` → `v360` ×4 → `hstack`) and streamed as raw BGR.

**Detections:**
- Detections map back to yaw/pitch exactly (`flat_to_angles`); angular width and height are measured edge to edge through the box centre.
- An object seen in two overlapping views is kept once: preferably the copy not cut by a view border, then the most confident.

**Tracking:**
- Tracking runs in an equirect "canvas" (3600×1800, 0.1° per pixel), so a track continues across view borders.
- The canvas seam is at yaw ±180°, so a subject crossing it gets a new id (documented limitation).
- Only `[track] classes` are kept. `primary` = the track with ≥ 3 samples maximising samples × mean confidence × √(mean angular area).

**Testing:** `Detector` and `Tracker` are protocols. Unit tests use a bright-blob detector and a nearest-neighbour tracker on a synthetic moving box, through both a proxy and a fake stitched entry, so the geometry and time bases are tested for real without YOLO.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_track.py`:

```python
from pathlib import Path

import subprocess

import numpy as np
import pytest
from media import SID, install_proxy, moving_box_clip, needs_ffmpeg, new_project, write_probe

from editz.config import Config, TrackConfig
from editz.fsutil import read_json, write_json
from editz.proxy import ProxyMeta, publish_proxy
from editz.stitch import StitchParams
from editz.track import (
    SubjectTrack, TrackError, TrackSample, merge_views, primary_track, proxy_input, run_track, stitched_input,
    to_canvas, views_for,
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
    result, path = run_track(project, proxy_input(project, SID), CFG, detector=BrightBlobDetector(),
                             tracker=NearestTracker())
    assert path == project.root / "tracks" / SID / "proxy-proxy_0.00-4.00.json"
    assert read_json(path)["primary"] == result.primary == 1
    assert (result.space, result.stabilization["flowstate"]) == ("proxy", False)
    (track,) = result.tracks
    assert track.label == "box" and len(track.samples) == 20
    for s in track.samples:
        assert s.yaw == pytest.approx(-30 + 60 * s.t / 4, abs=2.0)
        assert s.pitch == pytest.approx(0, abs=1.0)
        assert s.w_deg == pytest.approx(15, abs=3)  # the box is 1/24 of 360 degrees wide


@needs_ffmpeg
def test_track_across_view_overlap_and_subrange(tmp_path: Path):
    project = _project(tmp_path, yaw_from=30, yaw_to=60)  # crosses the 40-50 deg overlap of views 0 and 90
    result, _ = run_track(project, proxy_input(project, SID), CFG, from_s=1.0, to_s=3.0,
                          detector=BrightBlobDetector(), tracker=NearestTracker())
    (track,) = result.tracks
    assert [s.t for s in track.samples] == [1.0, 1.2, 1.4, 1.6, 1.8, 2.0, 2.2, 2.4, 2.6, 2.8]
    assert all(s.yaw == pytest.approx(30 + 30 * s.t / 4, abs=2.0) for s in track.samples)


def test_track_rejects_bad_range(tmp_path: Path):
    project = new_project(tmp_path)
    (tmp_path / "empty.mp4").write_bytes(b"")
    publish_proxy(project, SID, tmp_path / "empty.mp4", ProxyMeta(source=SID, via="lrv", layout="equirect", width=960,
                                                                  height=480, fps=10.0, duration_s=4.0))
    with pytest.raises(TrackError, match="bad range"):
        run_track(project, proxy_input(project, SID), CFG, from_s=3.0, to_s=2.0, detector=BrightBlobDetector(),
                  tracker=NearestTracker())


KEY = "00000000000000aa"


def _stitched_entry(tmp_path: Path, kind: str, ranges: tuple = ((10, 30),)):
    """A Plan 2a stitched/<key>/ entry for source frames `ranges` (default 10-30: 1-3 s) of the moving box,
    stitched with the spec defaults (DYNAMICSTITCH + FlowState), as Plan 2a's result.json describes it."""
    project = new_project(tmp_path)
    write_probe(project, fps=10.0, duration_s=4.0)
    clip = moving_box_clip(tmp_path / "box.mp4")
    entry = project.root / "stitched" / KEY
    (entry / "frames").mkdir(parents=True)
    params = StitchParams(output_width=960, output_height=480)  # spec defaults: dynamicstitch + FlowState
    indices = [i for a, b in ranges for i in range(a, b)]
    write_json(entry / "job.json", {"job": {"source": SID, "frame_ranges": [list(r) for r in ranges],
                                            "params": params.model_dump(mode="json")},
                                    "frames": [list(r) for r in ranges], "key": KEY})
    result = {"ok": True, "key": KEY, "source": SID, "frame_range": [ranges[0][0], ranges[-1][1]],
              "frame_ranges": [list(r) for r in ranges], "frames": len(indices)}
    if kind == "frames":  # the real shim names frames by unpadded source index
        for i in indices:
            subprocess.run(["ffmpeg", "-v", "error", "-i", str(clip), "-vf", f"select='eq(n,{i})'", "-frames:v", "1",
                            str(entry / "frames" / f"{i}.jpg")], check=True)
        result |= {"kind": "frames", "files": [f"{i}.jpg" for i in indices],
                   "frame_map": [{"file": f"{i}.jpg", "frame": i} for i in indices], "mapping": "by-name"}
    else:
        subprocess.run(["ffmpeg", "-v", "error", "-ss", "1", "-t", "2", "-i", str(clip), "-c:v", "libx264",
                        "-preset", "ultrafast", str(entry / "clip.mp4")], check=True)
        result |= {"kind": "video", "imported": True, "file": "clip.mp4"}
    write_json(entry / "result.json", result)
    return project


@needs_ffmpeg
def test_track_on_stitched_frames_records_space_and_stabilization(tmp_path: Path):
    project = _stitched_entry(tmp_path, "frames")
    inp = stitched_input(project, KEY)
    assert (inp.space, inp.t0, inp.duration_s) == ("stitched", 1.0, 2.0)
    result, path = run_track(project, inp, CFG, detector=BrightBlobDetector(), tracker=NearestTracker())
    assert path == project.root / "tracks" / SID / f"stitched-{KEY}_1.00-3.00.json"
    assert result.space == "stitched" and result.input == KEY
    assert result.stabilization == {"by": "mediasdk", "stitch_type": "dynamicstitch", "flowstate": True,
                                    "direction_lock": False}
    (track,) = result.tracks
    assert [s.t for s in track.samples][:3] == [1.0, 1.2, 1.4] and len(track.samples) == 10  # source seconds
    assert all(s.yaw == pytest.approx(-30 + 60 * s.t / 4, abs=2.0) for s in track.samples)


@needs_ffmpeg
def test_track_on_imported_clip(tmp_path: Path):
    project = _stitched_entry(tmp_path, "video")
    result, _ = run_track(project, stitched_input(project, KEY), CFG, from_s=1.5, detector=BrightBlobDetector(),
                          tracker=NearestTracker())
    assert result.space == "stitched" and result.stabilization["by"].startswith("import-stitched")
    (track,) = result.tracks
    assert track.samples[0].t == 1.5
    assert all(s.yaw == pytest.approx(-30 + 60 * s.t / 4, abs=2.0) for s in track.samples)


@needs_ffmpeg
def test_track_on_a_multi_range_stitched_entry(tmp_path: Path):
    project = _stitched_entry(tmp_path, "frames", ranges=((10, 15), (25, 30)))  # 1.0-1.5 s and 2.5-3.0 s
    result, _ = run_track(project, stitched_input(project, KEY), CFG, detector=BrightBlobDetector(),
                          tracker=NearestTracker())
    samples = [s for tr in result.tracks for s in tr.samples]
    # sample times 2.4 and 2.6 take the frames at 2.5 and 2.6 (within half a sample); nothing comes from the gap
    assert sorted(s.t for s in samples) == [1.0, 1.2, 1.4, 2.5, 2.6, 2.8]
    assert all(s.yaw == pytest.approx(-30 + 60 * s.t / 4, abs=2.0) for s in samples)


def test_stitched_input_needs_a_usable_entry(tmp_path: Path):
    project = new_project(tmp_path)
    with pytest.raises(TrackError, match="no usable stitched entry"):
        stitched_input(project, KEY)
```

- [ ] **Step 3: Run them to verify they fail**

Run: `uv run pytest tests/test_track.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.track'`

- [ ] **Step 4: Implement `editz/track.py`**

Create `editz/track.py`:

```python
"""editz track: YOLO + ByteTrack on flat views -> subject yaw/pitch over time (agent tool).

COORDINATE CONTRACT (decided for Plans 2b/2d/3). Yaw/pitch measured on a proxy (`space: "proxy"`) are
in the unstabilised camera frame: they are SCOUTING HINTS only (Scout, candidate keyframes, rough
Cameraman intent). Final frames are stitched by MediaSDK with FlowState (horizon levelling, smoothed
heading), so angles do not carry over. Authoritative camera paths are computed by the Cameraman on
low-res samples of the FINAL stitched range: `editz track --stitched <key>` reads a `stitched/<key>/`
entry (frames or an imported clip) and writes `space: "stitched"` plus the stabilisation that produced
those frames. Plan 2d's reframe must only consume `space: "stitched"` angles. Times are always source
seconds.

Each sampled frame is rendered as 4 square flat views (yaw 0/90/180/-90, 100 deg wide, so neighbours
overlap by 10 deg) in one ffmpeg pass. Detections are mapped back to yaw/pitch with the exact v360
projection (views.flat_to_angles); the same object seen in two overlapping views is kept once. The
tracker runs in an equirect "canvas" (0.1 deg per pixel), so one track can cross view borders. Its
seam is at yaw +-180, behind the camera's forward direction: a subject crossing it gets a new id.
"""
import bisect
import math
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Literal, Protocol

import numpy as np
from pydantic import BaseModel, ConfigDict

from editz.config import Config, TrackConfig, models_root
from editz.ff import ffmpeg, iter_raw_frames
from editz.fsutil import read_json, write_json
from editz.probe import load_probe
from editz.project import Project, source_dir
from editz.stitch import StitchError, cached_result, frame_files, require_probe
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


class TrackInput(BaseModel):
    """What `editz track` reads: a proxy or a stitched/<key>/ entry, and in which coordinate space."""

    model_config = ConfigDict(extra="forbid")

    space: Literal["proxy", "stitched"]
    source: str
    ref: str  # "proxy" or the stitched cache key
    args: list[str] = []  # ffmpeg input arguments (a video: the proxy or an imported clip)
    frames: list[tuple[float, str]] = []  # or still frames: (source time, file), from result.json's frame_map
    links_dir: str | None = None  # where frame inputs get their numbered symlinks
    t0: float  # source time of the input's first frame, seconds
    duration_s: float
    stabilization: dict  # how the pixels were made (FlowState etc.), recorded in the output
    fingerprint: str  # proxy fingerprint or stitched key


class TrackFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[2] = 2
    space: Literal["proxy", "stitched"]
    input: str  # "proxy" or the stitched key
    input_fingerprint: str
    stabilization: dict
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


def proxy_input(project: Project, source_id: str) -> TrackInput:
    project.source(source_id)
    meta = load_meta(project, source_id)
    return TrackInput(
        space="proxy", source=source_id, ref="proxy", args=["-i", str(proxy_path(project, source_id))],
        t0=0.0, duration_s=meta.duration_s, fingerprint=meta.fingerprint,
        stabilization={"by": f"proxy ({meta.via})", "flowstate": False, "note": "camera frame, unstabilised"},
    )


def stitched_input(project: Project, key: str) -> TrackInput:
    """A stitched/<key>/ cache entry (Plan 2a): SDK frames (kind "frames") or an imported clip (kind "video")."""
    entry = source_dir(project.root, "stitched", key)
    result = cached_result(project, key)
    if result is None:
        raise TrackError(f"no usable stitched entry {key}; run `editz stitch-frames` (or import-stitched)")
    sid = result["source"]
    try:
        fps = require_probe(load_probe(project), project.source(sid)).fps
    except StitchError as e:
        raise TrackError(str(e)) from e
    start, end = result["frame_range"]
    job = read_json(entry / "job.json")["job"] if (entry / "job.json").exists() else None
    params = (job or {}).get("params", {})
    common = {"space": "stitched", "source": sid, "ref": key, "fingerprint": key}
    if result.get("kind") == "video":
        return TrackInput(**common, args=["-i", str(entry / result["file"])], t0=start / fps,
                          duration_s=(end - start) / fps,
                          stabilization={"by": "import-stitched (Insta360 Studio export)",
                                         "flowstate": params.get("flowstate")})
    fmap = result.get("frame_map") or [
        {"file": f, "frame": start + i}
        for i, f in enumerate(result.get("files") or frame_files(entry / "frames", params.get("image_type", "jpg")))]
    frames = sorted((m["frame"] / fps, str(entry / "frames" / m["file"])) for m in fmap)
    return TrackInput(**common, frames=frames, t0=frames[0][0], duration_s=frames[-1][0] - frames[0][0] + 1 / fps,
                      links_dir=str(source_dir(project.root, "tracks", sid) / "inputs" / key),
                      stabilization={"by": "mediasdk", "stitch_type": params.get("stitch_type"),
                                     "flowstate": params.get("flowstate"),
                                     "direction_lock": params.get("direction_lock")})


def sample_frames(frames: list[tuple[float, str]], from_s: float, to_s: float, fps: float) -> list[tuple[float, str]]:
    """The frame nearest each sample time from_s + k/fps (within half a sample); gaps between ranges are skipped."""
    times = [f[0] for f in frames]
    picked: list[tuple[float, str]] = []
    k = 0
    while (t := from_s + k / fps) < to_s - 1e-9:
        i = bisect.bisect_left(times, t)
        near = min((c for c in (i - 1, i) if 0 <= c < len(frames)), key=lambda c: abs(times[c] - t))
        if abs(times[near] - t) <= 0.5 / fps + 1e-9 and (not picked or picked[-1] != frames[near]):
            picked.append(frames[near])
        k += 1
    return picked


def _graph(n: int, fps: float, views: list[View]) -> str:
    graph = f"[0:v]fps={fps:g},split={n}" + "".join(f"[s{i}]" for i in range(n)) + ";"
    graph += "".join(f"[s{i}]{v.v360()}[o{i}];" for i, v in enumerate(views))
    return graph + "".join(f"[o{i}]" for i in range(n)) + f"hstack=inputs={n},format=bgr24[out]"


def frames_cmd(inp: TrackInput, from_s: float, to_s: float, fps: float, views: list[View]) -> tuple[list[str], list[float]]:
    """(ffmpeg argv giving the 4 views side by side as raw BGR, the source time of each output frame)."""
    out = ["-filter_complex", _graph(len(views), fps, views), "-map", "[out]", "-f", "rawvideo", "-"]
    if not inp.frames:
        n = max(0, math.ceil((to_s - from_s) * fps - 1e-9))
        times = [round(from_s + k / fps, 3) for k in range(n)]
        return ffmpeg("-ss", f"{from_s - inp.t0:.3f}", "-t", f"{to_s - from_s:.3f}", *inp.args, *out), times
    picked = sample_frames(inp.frames, from_s, to_s, fps)
    links = Path(inp.links_dir)
    shutil.rmtree(links, ignore_errors=True)
    links.mkdir(parents=True)
    ext = Path(picked[0][1]).suffix if picked else ".jpg"
    for i, (_, path) in enumerate(picked):  # numbered symlinks: image2 reads them at exactly `fps`
        (links / f"{i:06d}{ext}").symlink_to(path)
    return ffmpeg("-framerate", f"{fps:g}", "-i", str(links / f"%06d{ext}"), *out), [round(p[0], 3) for p in picked]


def iter_view_frames(
    inp: TrackInput, from_s: float, to_s: float, fps: float, views: list[View], reader: Reader = iter_raw_frames
) -> Iterator[tuple[float, list[np.ndarray]]]:
    s = views[0].width
    cmd, times = frames_cmd(inp, from_s, to_s, fps, views)
    if not times:
        return
    for t, chunk in zip(times, reader(cmd, len(views) * s * s * 3)):
        strip = np.frombuffer(chunk, dtype=np.uint8).reshape(s, len(views) * s, 3)
        yield t, [strip[:, i * s:(i + 1) * s] for i in range(len(views))]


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


def track_path(project: Project, inp: TrackInput, from_s: float, to_s: float) -> Path:
    return source_dir(project.root, "tracks", inp.source) / f"{inp.space}-{inp.ref}_{from_s:.2f}-{to_s:.2f}.json"


def run_track(
    project: Project, inp: TrackInput, cfg: Config, from_s: float | None = None, to_s: float | None = None,
    detector: Detector | None = None, tracker: Tracker | None = None, reader: Reader = iter_raw_frames,
) -> tuple[TrackFile, Path]:
    """Track subjects in [from_s, to_s) source seconds of the input (default: all of it)."""
    end = inp.t0 + inp.duration_s
    a = inp.t0 if from_s is None else from_s
    b = end if to_s is None else min(to_s, end)
    if not inp.t0 <= a < b:
        raise TrackError(f"bad range {a:g}-{b:g}s for {inp.source} {inp.space} ({inp.t0:g}-{end:g}s)")
    tc = cfg.track
    if detector is None or tracker is None:
        from editz.vision import ByteTracker, YoloDetector  # needs the `vision` extra

        detector = detector or YoloDetector(models_root(cfg) / tc.model, tc.conf, tc.view_size)
        tracker = tracker or ByteTracker(tc.fps)
    views = views_for(tc)
    tracks = track_subjects(iter_view_frames(inp, a, b, tc.fps, views, reader), views, detector, tracker, tc.classes)
    result = TrackFile(
        space=inp.space, input=inp.ref, input_fingerprint=inp.fingerprint, stabilization=inp.stabilization,
        source=inp.source, from_s=a, to_s=b, fps=tc.fps, model=tc.model,
        views=[{"yaw": v.yaw, "pitch": v.pitch, "fov": v.fov, "size": v.width} for v in views],
        tracks=tracks, primary=primary_track(tracks),
    )
    path = track_path(project, inp, a, b)
    write_json(path, result.model_dump(mode="json"))
    return result, path
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_track.py -q`
Expected: PASS (`11 passed`)

- [ ] **Step 6: Commit**

```bash
git add editz/track.py tests/test_track.py
git commit -m "feat: subject tracking on proxy or stitched frames, with coordinate space"
```

---

### Task 18: Vision extra and `editz track`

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
from editz.track import SubjectTrack, TrackFile, TrackInput, TrackSample
from editz.vision import VisionMissing

runner = CliRunner()


def _input(space: str, ref: str) -> TrackInput:
    return TrackInput(space=space, source=SID, ref=ref, args=[], t0=0.0, duration_s=4.0, stabilization={},
                      fingerprint=ref)


def _patch_inputs(monkeypatch):
    monkeypatch.setattr(cli, "proxy_input", lambda project, sid: _input("proxy", "proxy"))
    monkeypatch.setattr(cli, "stitched_input", lambda project, key: _input("stitched", key))


def test_track_prints_primary(tmp_path: Path, monkeypatch):
    cli_new(tmp_path)
    _patch_inputs(monkeypatch)
    samples = [TrackSample(t=t, yaw=y, pitch=0, w_deg=10, h_deg=20, conf=0.9) for t, y in ((0, -10), (0.2, 5), (0.4, 12))]
    seen = {}

    def fake(project, inp, cfg, from_s, to_s):
        seen.update(space=inp.space, ref=inp.ref, from_s=from_s, to_s=to_s)
        tf = TrackFile(space=inp.space, input=inp.ref, input_fingerprint=inp.ref, stabilization={}, source=SID,
                       from_s=0, to_s=1, fps=5, model="yolo26n.pt", views=[], primary=7,
                       tracks=[SubjectTrack(id=7, label="person", score=3.0, samples=samples)])
        return tf, tmp_path / "t.json"

    monkeypatch.setattr(cli, "run_track", fake)
    result = runner.invoke(app, ["track", "trip", SID, "--from", "1.5", "--to", "4"])
    assert result.exit_code == 0, result.output
    assert seen == {"space": "proxy", "ref": "proxy", "from_s": 1.5, "to_s": 4.0}
    assert "primary #7 person: 3 samples, yaw -10..12 (proxy)" in result.output
    result = runner.invoke(app, ["track", "trip", "--stitched", "0123456789abcdef"])
    assert result.exit_code == 0, result.output
    assert seen["space"] == "stitched" and seen["ref"] == "0123456789abcdef"
    assert "(stitched)" in result.output


def test_track_needs_exactly_one_input(tmp_path: Path):
    cli_new(tmp_path)
    for args in (["track", "trip"], ["track", "trip", SID, "--stitched", "abc"]):
        result = runner.invoke(app, args)
        assert result.exit_code == 1 and "either a source id" in result.output


def test_track_without_vision_extra(tmp_path: Path, monkeypatch):
    cli_new(tmp_path)
    _patch_inputs(monkeypatch)

    def missing(project, inp, cfg, from_s, to_s):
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
from editz.track import TrackError, proxy_input, run_track, stitched_input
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
    source_id: Annotated[str | None, typer.Argument(help="Source id: track on its proxy (scouting hints).")] = None,
    stitched: Annotated[str | None, typer.Option(help="stitched/<key>: track on final stitched frames.")] = None,
    from_s: Annotated[float | None, typer.Option("--from", min=0, help="Start, source seconds.")] = None,
    to_s: Annotated[float | None, typer.Option("--to", min=0, help="End, source seconds.")] = None,
) -> None:
    """Track subjects (YOLO + ByteTrack) on flat views of a proxy or a stitched range -> tracks/<id>/*.json.

    Proxy angles are camera-frame scouting hints; camera paths must come from --stitched (FlowState) frames.
    """
    cfg, project = _project(project_name)
    if (source_id is None) == (stitched is None):
        raise _fail("give either a source id (proxy) or --stitched <key>, not both")
    try:
        inp = proxy_input(project, source_id) if stitched is None else stitched_input(project, stitched)
        result, path = run_track(project, inp, cfg, from_s, to_s)
    except (TrackError, ProxyError, ProjectError, FFmpegError, VisionMissing) as e:
        raise _fail(str(e)) from e
    typer.echo(str(path))
    main = next((t for t in result.tracks if t.id == result.primary), None)
    if main is None:
        typer.echo(f"no subject followed for 3+ samples in {result.from_s:g}-{result.to_s:g} s ({result.space})")
    else:
        yaws = [s.yaw for s in main.samples]
        typer.echo(f"primary #{main.id} {main.label}: {len(main.samples)} samples, yaw {min(yaws):g}..{max(yaws):g} "
                   f"({result.space})")
```

- [ ] **Step 8: Run the suite**

Run: `uv run pytest -q`
Expected: PASS (`404 passed, 10 skipped`)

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
from editz.project import create_project
from editz.proxy import ProxyMeta, publish_proxy
from editz.track import proxy_input, run_track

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
    proxy = tmp_path / "bus360.mp4"
    # ultralytics' bus.jpg (810x1080) projected onto the sphere around yaw 40, 3 s long
    subprocess.run(["ffmpeg", "-v", "error", "-loop", "1", "-i", str(bus), "-t", "3", "-r", "10",
                    "-vf", "v360=flat:e:ih_fov=60:iv_fov=75.2:yaw=-40:w=1920:h=960,format=yuv420p", "-c:v", "libx264",
                    "-preset", "ultrafast", str(proxy)], check=True)
    publish_proxy(project, SID, proxy, ProxyMeta(source=SID, via="lrv", layout="equirect", width=1920, height=960,
                                                 fps=10.0, duration_s=3.0))
    result, _ = run_track(project, proxy_input(project, SID), Config(paths=PathsConfig(models_dir=REPO_MODELS)))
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

### Task 19: `editz doctor` checks the analysis tools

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
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
```

with:

```python
import importlib.util
import re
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
Expected: PASS (`13 passed`)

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
Expected: PASS (`406 passed, 11 skipped`)

- [ ] **Step 7: Commit**

```bash
git add editz/doctor.py editz/cli.py tests/test_doctor.py
git commit -m "feat: doctor checks librosa and the vision extra"
```

---

### Task 20: End-to-end check, real-sample check and wrap-up

**Files:**
- Create: `tests/test_real_sample.py`
- Modify: `docs/spike/2026-10-18-results.md`

- [ ] **Step 1: Full unit suite**

Run: `uv run pytest -q`
Expected: PASS (`406 passed, 11 skipped`)

- [ ] **Step 2: Walk a synthetic clip through the CLI**

This makes a fake card holding one synthetic two-stream `.insv` (the X5 container layout, made from the 12 s test pattern) and runs the new stages on it through the real CLI, with projects and music in `/tmp`.

Run:

```bash
mkdir -p /tmp/editz-e2e/card
uv run python -c "
import sys; sys.path.insert(0, 'tests')
from pathlib import Path
from media import VIDEO, equirect_clip, two_stream_insv
d = Path('/tmp/editz-e2e')
two_stream_insv(equirect_clip(d / 'eq.mp4', width=960), d / 'card' / VIDEO)
"
printf '[paths]\nprojects_dir = "/tmp/editz-e2e/projects"\nmusic_dir = "/tmp/editz-e2e/music"\n[proxy]\nwidth = 960\n' > /tmp/editz-e2e/config.toml
export EDITZ_CONFIG=/tmp/editz-e2e/config.toml
uv run editz new trip /tmp/editz-e2e/card
uv run editz proxy trip
uv run editz proxy trip
uv run editz preview-view trip VID_20261012_101500_007 -t 5 --yaw 30 --size 540x960
uv run editz candidates trip
uv run editz candidates trip
ls /tmp/editz-e2e/projects/trip /tmp/editz-e2e/projects/trip/candidates /tmp/editz-e2e/projects/trip/candidates/gen-1/keyframes/*
grep status /tmp/editz-e2e/projects/trip/status/candidates.status.json
uv run editz doctor | tail -3
unset EDITZ_CONFIG
rm -rf /tmp/editz-e2e
```

Expected:
- First `proxy`: a progress line ending at `100%`, then `VID_20261012_101500_007: 960x480 10 fps 12 s (INSV two_streams)`. Second `proxy`: `proxies up to date`.
- `preview-view`: prints `/private/tmp/editz-e2e/projects/trip/previews/VID_20261012_101500_007/VID_20261012_101500_007_t5.00_y30_p0_f90_540x960.png`.
- Both `candidates` runs (the second one reuses the result) print:
  - `VID_20261012_101500_007: travel (median speed n/a, gyro variance n/a: below action thresholds); 2 window(s)`
  - `#1 VID_20261012_101500_007-0005500  4-8 s  score 0.699  yaw -157.5`
  - `#2 VID_20261012_101500_007-0011500  10-12 s  score 0.206  yaw -157.5`
  - `2 candidate(s) -> /tmp/editz-e2e/projects/trip/candidates/gen-1/candidates.json`
- `ls`: `analysis candidates previews project.json proxy sources status`, then `current.json gen-1`, then `k1.jpg`…`k6.jpg` for the 4 s window and `k1.jpg`…`k5.jpg` for the 2 s one.
- `grep`: `"status": "skipped"`.
- `doctor` ends with `[ok  ] librosa` and the `vision extra` line (plus `YOLO weights` when the extra is installed).

- [ ] **Step 3: Add the opt-in real-sample test**

Create `tests/test_real_sample.py`:

```python
"""Opt-in: the analysis stages on a real Insta360 .insv. EDITZ_SAMPLE_INSV=/path/to/VID_..._00_..insv uv run pytest
tests/test_real_sample.py -v (the 2026-10-18 check used VID_20250416_143628_00_005.insv, X5, 24.44 s, no LRV).
"""
import os
from pathlib import Path

import pytest
from media import needs_ffmpeg

from editz.config import Config
from editz.ff import video_streams
from editz.ffprobe import probe_file
from editz.project import create_project
from editz.proxy import proxy_path, run_proxy

INSV = os.environ.get("EDITZ_SAMPLE_INSV")
pytestmark = [pytest.mark.skipif(not INSV, reason="set EDITZ_SAMPLE_INSV"), needs_ffmpeg]


def test_real_insv_proxy(tmp_path: Path):
    src = Path(INSV).expanduser()
    streams = video_streams(src)
    assert len(streams) == 2 and streams[0]["width"] == streams[0]["height"]  # one square stream per lens
    project, _ = create_project(tmp_path / "projects", "real", [src])
    (meta,), _ = run_proxy(project, Config())
    assert (meta.via, meta.layout, meta.width, meta.height) == ("insv", "two_streams", 1920, 960)
    info = probe_file(proxy_path(project, meta.source))
    assert info.duration_s == pytest.approx(probe_file(src).duration_s, abs=0.1)
```

- [ ] **Step 4: Run it on the real X5 file (skips without the variable)**

Run: `EDITZ_SAMPLE_INSV=~/Movies/editz/samples/downloaded/VID_20250416_143628_00_005.insv uv run pytest tests/test_real_sample.py -v`
Expected: `test_real_insv_proxy PASSED` in about 12 s (`-hwaccel auto` → VideoToolbox). Without the variable: `1 skipped`.

- [ ] **Step 5: Full suite**

Run: `uv run pytest -q`
Expected: PASS (`406 passed, 12 skipped`)

- [ ] **Step 6: Record what Plan 2b verified, and what still needs a real clip**

Append to the end of `docs/spike/2026-10-18-results.md`:

```markdown

## Plan 2b: analysis facts (real X5 file VID_20250416_143628_00_005.insv, fw v0.8.50_build1, 24.44 s)

Verified on the real main `.insv` (no LRV exists):
- `hstack` of the two lens streams + `v360=dfisheye:e` at 193 deg gives a coherent equirect (visual check only,
  not a FOV calibration); mirroring stream 1 first makes it worse.
- Host ffmpeg proxy (1920x960) from the `.insv`: 11 s with VideoToolbox, 30 s in software. The SDK TEMPLATE
  proxy costs ~1 s per source frame decoded whatever the stride (50 of 150 frames: 146 s), so it is opt-in.
- Telemetry units now carry provenance (`timestamp_unit` + `unit_source`): gyro, exposure and `first_timestamp`
  are microseconds on one clock for the X5 (gyro starts 0.209 s before t = 0), despite the headers' "ms".
  Per-second gyro RMS on this ride: 0.36-1.21 rad/s; variance 0.15.

Still to verify when the clips exist:
- **LRV:** layout (`ffprobe` streams/size), `[proxy] layout` auto-detect, seams at `editz preview-view -t 5
  --yaw 90` / `--yaw -90`; tune `fisheye_fov` (assumed 193) and `v360_extra` if rotated/mirrored.
- **Front direction:** compare `no_lrv = "insv"` and `no_lrv = "sdk"` proxies of one clip at yaw 0; set `[proxy] yaw`.
- **GPS units/clock** on an X5 clip with GPS (`ms|s`; camera clock or UTC?), and other firmware's units.
- **Coordinate contract acceptance test:** a tilted, rotating real clip: track the subject with
  `editz track --stitched <key>` on a low-res FlowState stitch of the range, reframe it (Plan 2d) and check the
  subject stays framed; compare with proxy-space angles to size the error.
- **Content type on real rides:** the motorbike clip has gyro variance 0.15 (< 0.5): tune `action_gyro_var`.
```

- [ ] **Step 7: Commit**

```bash
git add tests/test_real_sample.py docs/spike/2026-10-18-results.md
git commit -m "test: opt-in real-sample check; docs: plan 2b verified facts"
```

---

## Self-Review

**Spec coverage (Plan 2b scope):**

| Requirement | Task |
| --- | --- |
| `editz proxy`: LRV → ffmpeg `v360` dual-fisheye → equirect 1920×960; no LRV → MediaSDK TEMPLATE (here `no_lrv = "sdk"`; default ffmpeg on the `.insv`, see deviation 3) | 6, 7 |
| LRV layout auto-detect + `[proxy] layout` override, ambiguity error | 6 (`detect_layout`, `layout_samples`), 1 |
| `editz preview-view` (yaw/pitch/fov at time t, agent tool) | 4 (`View`), 7 |
| Per-second score `w_gyro·gyro_energy + w_speed·gps_speed_peak + w_scene·scene_change + w_look·exposure_colour_appeal`, smoothed, peak-picked | 9, 10, 11 |
| Default weights travel `{0.15, 0.15, 0.30, 0.40}`, action `{0.35, 0.25, 0.20, 0.20}`, set in `config.toml` | 1, 10 |
| Content type per clip from telemetry (sustained speed or gyro variance above a threshold → action) | 10 (`classify`) |
| 2–8 s windows, 4–6 flat keyframes each, top 40 across all sources → `candidates.json` | 10, 11 |
| Golden hour from exposure/white balance + GPS timestamp; degrades without GPS | 8 (`sun`), 9 (warmth/luma), 11 (`golden_hour`) |
| `editz music scan` (BPM, beat grid, energy curve, duration, mood/genre tags, `trending`/`no-copyright`, per-platform `platforms`) → `music/music.json` | 13, 14, 16 |
| `editz music fetch --mood <mood> [--bpm <range>]` from Jamendo (client id in `config.toml`) | 15, 16 |
| `editz music add <file> --trending [--platforms …]`, `music/trending/` | 14, 16 |
| `editz beats` (beat grid + energy curve for one track, cached; agent tool) | 13, 16 |
| `editz track`: YOLO + ByteTrack → subject yaw/pitch over time, on a proxy or a stitched range, with coordinate space | 17, 18 |
| `editz doctor` checks librosa and models | 19 |
| Stage status files and skip-if-valid for `proxy`, `candidates` (fingerprints, artifact checks) | 6, 7, 11, 12 |
| Unit tests without media/models; golden tests (frame count, duration, resolution) on footage | every task; synthetic footage in 3; opt-in real file in 20 |

**Reviewer findings and where they are fixed (ported tests named):**

| Finding | Fix | Tests |
| --- | --- | --- |
| B1 late samples shifted to zero; origin compared before unit conversion | Task 8 `to_seconds(ts, unit, origin_s)`, `origin_seconds` validation; Task 2 units with provenance (X5 verified µs) | `test_late_samples_keep_their_offset_from_video_start`, `test_pre_roll_and_late_start_keep_video_time`, `test_delayed_gps_fix_is_not_shifted_to_zero`, `test_real_x5_layout_with_pre_roll`, `test_other_camera_falls_back_to_documented_units_and_cadence`, `test_unaligned_telemetry_drops_per_second_signals` |
| B2 sparse stream flips units | Task 8: declared units win, cadence only for undocumented/contradictory, never coverage | `test_documented_unit_wins_and_is_never_replaced_by_coverage` |
| B3 `add` never invalidates candidates | Task 11 `candidates_fingerprint`, `current_candidates`; Task 12 CLI | `test_adding_a_source_invalidates_candidates`, `test_changed_config_invalidates_candidates`, `test_candidates_travel_without_telemetry` |
| B3b failed rebuild deletes referenced keyframes | Task 11 generations + validation | `test_failed_regeneration_keeps_the_previous_result` |
| B3c failed metadata publish leaves dangling references | Task 5 single commit point; Task 11 | `test_failed_commit_keeps_the_previous_result`, `test_failed_commit_keeps_the_old_generation` |
| B3d Ctrl-C during cleanup deletes the new live generation | Task 5 `discard()` re-reads the manifest; `collect()` separate | `test_interrupt_during_cleanup_keeps_the_new_live_generation` |
| B4 proxy reused after geometry/size/input change | Task 6 `proxy_fingerprint` | `test_changed_projection_config_rebuilds_proxy`, `test_fingerprint_covers_geometry_inputs_and_lrv`, `test_missing_proxy_file_is_rebuilt` |
| B5 proxy angles vs FlowState finals | Coordinate contract; Task 17/18 `--stitched`, `space`, `stabilization` | `test_track_on_stitched_frames_records_space_and_stabilization`, `test_track_on_imported_clip`, CLI tests |
| B6 black opening misclassifies LRV layout | Task 6 multi-frame voting + ambiguity error | `test_black_opening_does_not_misclassify_dual_fisheye_lrv`, `test_detect_layout` |
| Integration: fixtures vs final 2a (`inputs`, `source_dir`, `kind`) | `write_probe` fills `inputs`; all per-source paths via `source_dir`; stitched input reads `kind`/`files` | replay on `plan-2a` @ 8627056 |
| Found while replaying: keyframe paths broke behind a symlinked project folder | Task 11 relative paths from the unresolved generation | `test_project_behind_a_symlink` |

**Placeholder scan:** none. Every code step has full content; the only `<…>` left are user-supplied names in the checklist and in comments describing layouts.

**Type/name consistency (checked by the replay):**
- `ProxyMeta`/`load_meta`/`proxy_path`/`publish_proxy` (Task 6) feed `preview.py`, `candidates.py`, `track.py` and the fixtures.
- `View.v360()` is the only flat-view filter.
- `timestamp_units` (Task 2) is what `signals.declared_unit` falls back to, and what `media.write_telemetry` writes.
- `Telemetry`/`FrameSeries` (Task 9) are what `scoring.classify`, `candidates.golden_hour` and the signal cache use.
- `Window` (Task 10) is what candidates take.
- `generations.new/commit/discard/current` (Task 5) are the only publishing path.
- `TrackInput` (Task 17) is built by `proxy_input`/`stitched_input` and taken by `run_track` and the CLI.

**Deviations from the spec (deliberate):**
1. Missing *or unaligned* signals are dropped and the remaining weights rescaled to sum to 1, instead of contributing 0 (Task 10). Without this, every clip without usable GPS would rank 15–25% lower.
2. Gyro is normalised by the project-wide 95th percentile, floored at 1 rad/s; speed and scene use fixed full-scale values (20 m/s, scdet 25).
3. **No-LRV proxies default to ffmpeg on the `.insv`'s lens streams**, not the spec's MediaSDK TEMPLATE stitch. The measured SDK cost (~1 s per source frame) would make a 10-minute card take hours, while ffmpeg takes about half real time. Proxies are scouting-only under the coordinate contract, so calibrated geometry isn't needed there; `no_lrv = "sdk"` keeps the spec's path.
4. Golden hour uses the proxy frames' warmth and luma as the "white balance and exposure" signal (InsMetaDataSDK exposes shutter speed but no white balance), and the clip-level GPS UTC time for the sun.
5. `candidates.json` lives at `candidates/gen-<n>/candidates.json` behind `candidates/current.json`, not at the project root, so that it and its keyframes publish atomically. Proxies likewise live at `proxy/<id>/gen-<n>/`. Always read through `load_candidates()`/`proxy_path()`.
6. Synthetic ffmpeg footage replaces the spec's 10 s Git LFS X5 sample for golden tests; the real X5 file backs one opt-in test.

**Spec gaps / questions found while planning:**
1. **Coordinate contract.** Decided above (proxy = hints, stitched = authoritative). Plans 2d/3 must follow it: Plan 3's Cameraman needs a low-res FlowState stitch of each chosen range before it can write camera.json, which adds a stitch step before checkpoint 2.
2. **LRV unknowns.** The layout, FOV and front direction of X5 LRVs are unverified (no LRV here).
3. **"Golden hour from exposure and white-balance data".** No white balance is exposed by Plan 2a's telemetry; if InsMetaDataSDK has it elsewhere, `ins-telemetry` could add it.
4. **GPS on X5.** The unit and clock are unknown (the real file has none). With UTC-only GPS, speed can't be placed on the timeline, so only the content type and the sun use it.
5. **Track scope.** The spec doesn't say how to pick the subject; this plan returns all tracks plus a `primary` heuristic. The Cameraman may want a `--near <yaw>` hint later.
6. **`fov` meaning.** The spec doesn't define it; this plan makes it horizontal everywhere (`views.View`), and Plan 2d's reframe should reuse `View`.
7. **Music moods.** No vocabulary in the spec. The heuristic uses energetic/upbeat/chill/calm/dramatic plus the fetched Jamendo tag; trending is per platform via `platforms` (empty = any).
8. **Licences.** No checks per spec; Jamendo `license_url` is kept (some are NonCommercial). Worth surfacing at checkpoint 1 if videos are monetised.
9. **Platform specifics** (safe zones, durations, export presets) belong to Plan 2d's `[platforms.<name>]` tables; nothing here assumes one platform.
10. **ultralytics is AGPL-3.0.** Fine for local personal use; worth knowing before distributing editz.
