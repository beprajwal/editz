# Plan 2d: Reframe, compose, export Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn stitched frames and an edit plan into finished short-form vertical videos:
- strict, versioned `plan.json` / `camera.json` schemas for Plan 3's agents (`editz schema`);
- `editz reframe`: frame-accurate 1080×1920 clips steered by eased, smoothed camera paths (ffmpeg `v360` + `sendcmd`);
- dynamic caption placement inside the platforms' safe-zone intersection;
- `editz compose`: speed ramps, the look, libass text, beat-checked cuts and a −14 LUFS music bed → `draft.mp4`;
- `editz export`: per-platform files (Reels, Shorts, TikTok, or any configured platform), silent twins and the audio cue, each checked with ffprobe.

**Architecture:** Everything runs on the Mac, on top of Plans 2a, 2b and 2c.
- Pure modules hold the maths and models: `edit.py` (schemas), `camera.py` (poses, sendcmd, projection), `timeline.py` (frames, cuts, beats), `placement.py` (scoring).
- Stage modules render with ffmpeg through Plan 2c's injectable runner (`raster.BytesRunner`): `reframe.py`, `audio.py`, `captions.py`, `compose.py`, `export.py`.
- Every stage output is a Plan 2b generation (`gen-<k>/` behind an atomic `current.json`), fingerprinted so an unchanged re-run is free.
- Text uses Plan 2c's `ass.py` + libass, so a text preview and the final draft come from one layout and one renderer.

**Tech Stack:** Python 3.12, typer, pydantic 2.14 (strict mode), numpy 2.x, ffmpeg 9.0 (Homebrew: `v360`, `sendcmd`, `framerate`, `minterpolate`, `lut3d`, `loudnorm`, `ebur128`, libx264, AAC), Homebrew `ffmpeg-full` 9.0.2 for libass, fontTools (via Plan 2c), pytest.

---

## Builds on Plans 2b and 2c (read this first)

- **Branch.** This plan is written on `plan-2d-doc` from `main` = Plans 1 + 2a. Plan 2b has since merged (`main` @ f338d97) and Plan 2c is being implemented on `plan-2c`. **Before executing, rebase the 2d branch onto `main` after Plan 2c has merged**, then run the whole suite once to get the starting count.
- **How this plan was checked.** On a scratch copy of `main` @ f338d97 (Plan 2b merged) plus Plan 2c as far as `plan-2c` had got (@ 096fdff: its Tasks 1–6) plus Plan 2c's Tasks 8–13 applied from its plan document (its CLI wiring, Tasks 7 and 14, isn't needed here), the suite gave `555 passed, 13 skipped`. Every task below was then replayed in order by a script from this document's own code blocks: each "verify they fail" step failed as shown, each "run the tests" step passed with the count shown, and every commit left a clean tree. The suite ends at `659 passed, 15 skipped`. The opt-in real-sample test ran on the real X5 file and passed; the MediaSDK variant of it was not run.
- **Text anchors that quote Plan 2c** (Task 1 replaces them in `editz/config.py`; re-check them if Plan 2c changes before it merges):
  1. the `class PlatformConfig(BaseModel)` block with its single `safe_zone: SafeZone` field;
  2. the `DEFAULT_PLATFORMS` dict;
  3. the line `merged = {name: {"safe_zone": dict(p["safe_zone"])} for name, p in DEFAULT_PLATFORMS.items()}` in `Config._merge_platform_defaults`;
  4. the line `PlatformName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,31}$")]`;
  5. the `Config` field line `    text: TextConfig = TextConfig()`.
  No other existing file is edited except one line appended to `editz/cli.py` and blocks appended to `config.toml` and `docs/spike/2026-10-18-results.md`, which don't depend on their current text.
- **APIs used** (names and signatures as merged / as planned):
  - Plan 2a: `project.source_dir`, `Project`, `ProjectError`; `stitch.cached_result`, `require_probe`, `frame_range`, `StitchJob`, `StitchParams`, `run_stitch_jobs`; `probe.load_probe`, `run_probe`, `SourceProbe`; `fsutil.write_json`, `read_json`; `status.stage`; `ffprobe.probe_file`; `create_project`.
  - Plan 2b: `views.View`, `angles_to_flat`, `wrap_yaw`, `angles_to_equirect`; `generations.new`, `commit`, `discard`, `current`; `track.TrackFile`, `SubjectTrack`; `beats.beats_for`; `music.resolve_track`, `cache_dir`, `load_catalog`; `config.music_root`, `PathsConfig.music_dir`; `tests/media.py` (`SID`, `new_project`, `write_probe`, `equirect_clip`, `click_track`, `cli_new`, `needs_ffmpeg`).
  - Plan 2c: `config.PlatformConfig`, `SafeZone`, `luts_root`, `fonts_root`, `TextConfig.ffmpeg`, `min_contrast`; `platforms.select_platforms`, `safe_zone_for`, `safe_rect`, `SafeRect`; `contrast.pick`; `fonts.load_catalog`, `find_family`, `pick_file`, `font_path`, `catalog_path`, `add_font`, `FontError`; `ass.layout`, `style_for`, `document`, `Event`, `TextStyle`, `load_metrics`, `default_size`, `min_size`; `textpreview.libass_ffmpeg`, `TextError`, `WEIGHTS`, `FFMPEG_FULL`, `has_ass_filter`; `grade.AppliedLook`, `look_filter`; `library.load_entry`, `cube_path`, `bake_look`, `LibraryError`; `looks.look_seed`, `Look`, `Colour`, `Eq`; `raster.BytesRunner`, `run_bytes`, `run_ff`, `ffmpeg_argv`, `chain`, `filter_path`, `render_to`, `rgb_of`, `temp_sibling`, `RasterError`; `tests/fontfix.make_font`.

**Facts this plan relies on** (checked on this Mac, 2026-10-19; first on Homebrew ffmpeg 9.0.1, then on 9.0.2 after Homebrew upgraded it during planning, and on `ffmpeg-full` 9.0.2 for libass):
- **v360 runtime commands work.** `yaw`, `pitch`, `roll`, `h_fov`, `v_fov`, `d_fov` are runtime options (`T`). With `reset_rot=1` commands are absolute; with the default they accumulate as relative rotations. One `d_fov` command sets the zoom. Each command costs a remap rebuild: 22 / 29 / 41 ms at 1080×1920 (line / cubic / lanczos, M4 Pro).
- **sendcmd timing:** a command fires on the first frame at or after its time. Timing frame k's commands at (k − 0.5)/fps gives frame-exact output (Task 6's test fails at (k + 0.5)/fps).
- **Projection:** dots at known angles land within 1.5 px of `camera.frame_point` (incl. roll; +roll turns the picture anticlockwise; across ±180°).
- **Speed ramps:** `trim` by frame + `setpts=(PTS-STARTPTS)/speed` + `fps` / `framerate` / `minterpolate` + `trim`/`tpad` give exact frame counts (25 at 1× + 25 at 0.5× from 25 fps → 90 frames at 30 fps).
- **Colour range:** JPEG frames decode as full-range `yuvj444p`; `format=yuv420p` alone keeps full range (Y 255 for white); `scale=out_range=tv` first gives limited range (Y 235).
- **Loudness:** loudnorm prints its JSON only at info level. Two-pass with `linear=true` falls back to dynamic when the gain breaks the true-peak ceiling; results stay within ±1 LU (−13.4 to −14.3 LUFS for a −14 target on a peaky click track).
- **Muxing:** `-shortest` against the AAC bed dropped the last video frame; the bed is padded to the exact duration instead. `-movflags +faststart` gives `ftyp moov free mdat`.
- **x264:** with `-profile:v high` and preset medium the stream reports `High`, level 41, `avg_frame_rate` 30/1; tiny ultrafast clips report Constrained Baseline (tests don't check the profile of intermediates).
- **pydantic 2.14.1 strict mode:** JSON arrays validate as tuples with `model_validate_json`, but not after a model-level `mode="before"` validator (it hands Python lists to strict validation).
- **Real footage:** reframing 50 real X5 equirect frames (3840×1920 JPG) with two camera commands per frame took 3.7 s; a whole three-clip reel (projection with ffmpeg, reframe, compose with libass text, three exports) about a minute.
- **Known limitation (review):** stage commands read a stage's live generation (`current.json` and the files behind it) without a lock. Plan 2b's generations make each switch atomic, so a reader never sees a half-written generation, but a reader that resolves `current.json` and then opens files can lose them to a concurrent re-run of the same stage that retires that generation. One writer per reel at a time is assumed (Plan 3's runner serialises stages).
- **libass:** `ffmpeg-full` 9.0.2 at `/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg` has `ass`, `subtitles` and `drawtext`; Homebrew's plain `ffmpeg` has none. (Installing ffmpeg-full upgraded x265 and broke the plain ffmpeg for a few minutes until it was upgraded to 9.0.2, as Plan 2c warned.)

**Key decisions:**
1. **sendcmd, not chunks:** one ffmpeg run per clip, v360 driven per frame by a sendcmd script, `reset_rot=1`, only changed values sent.
2. **Interpolation:** per-keyframe ease (`smooth` = monotone cubic Hermite, `ease`, `linear`, `hold`), yaw unwrapped, then zero-phase critically damped smoothing (`smoothing_s`).
3. **Frame-exact timeline:** every clip is a whole number of output frames; cuts are checked against Plan 2b's beat grid (±1 frame) before rendering.
4. **Placement:** candidate spots in the safe-zone intersection, cost = subject cover + edge density + contrast + a centre tie-break over frames sampled from the textless graded video; hysteresis keeps captions still; positions written back with a basis fingerprint.
5. **Loudness:** two-pass loudnorm (`linear=true`, LRA raised to the bed's own) at −14 LUFS / −1 dBTP, re-measured with ebur128 (±1 LU).
6. **Exports:** presets in the `[platforms.<name>]` tables (sources in Task 1), conformance checked with ffprobe and the MP4 atom order before publishing.
7. **Coordinate contract:** only `space: "stitched"` camera paths and tracks are accepted, and a path's recorded stabilisation must match the stitched entry's.

**Out of scope (later):** the agents and `editz run` (Plan 3: they write plan.json / camera.json, read compose.json, drive `--replace-text`); voiceover; posting.

---

## File Structure

```
editz/
  config.py      # MODIFY (Plan 2c's): export presets in PlatformConfig + DEFAULT_PLATFORMS; [reframe] [compose] [placement]
  edit.py        # NEW: strict, versioned ReelPlan / CameraFile schemas, JSON Schema export, load/save
  camera.py      # NEW: keyframes -> per-frame poses (ease, unwrap, smoothing); d_fov; v360 filter; sendcmd; frame_point
  timeline.py    # NEW: clip frames, speed pieces, frame-exact clip lengths, cut times, time maps, beat check
  reel.py        # NEW: reels/<n>/ files; clips resolved to stitched/<key>/ frames or clip.mp4; stabilisation check
  mediainfo.py   # NEW: ffprobe JSON and packet counts
  reframe.py     # NEW: one sendcmd-driven v360 run per clip, frame-count check, per-clip reuse, generations
  audio.py       # NEW: music bed (trim, pad, fades, ducks), two-pass loudnorm, renormalise, ebur128 measurement
  placement.py   # NEW: candidate spots, cost (subjects, edges, contrast, centre), stability, subject boxes
  captions.py    # NEW: per-cue font/size/position/style -> ASS document; track loading; write-back records
  compose.py     # NEW: speed ramps + concat + look -> video.mp4; captions; bed; libass pass -> draft.mp4
  export.py      # NEW: per-platform encode, silent twin, audio_cue.txt, ffprobe + atom checks
  cli_reel.py    # NEW: editz schema | reframe | compose | export (registered on editz.cli.app)
  cli.py         # MODIFY: one import line at the end
tests/
  reelfix.py     # NEW: stitched entries as Plan 2a writes them, plan/camera JSON writers, a dot clip
  test_config_2d.py test_edit.py test_camera.py test_timeline.py test_reel.py test_reframe.py test_audio.py
  test_placement.py test_captions.py test_compose.py test_export.py test_cli_reel.py      # NEW
  test_reel_sample.py   # NEW (opt-in: EDITZ_SAMPLE_INSV; the MediaSDK variant also EDITZ_CONTAINER_TESTS=1)
config.toml      # MODIFY: commented [reframe] / [compose] / [placement] / platform preset keys
docs/spike/2026-10-18-results.md  # MODIFY: Plan 2d's verified facts and what still needs real clips
```

**Boundaries:** `camera.py` is the only place that turns camera paths into v360 parameters, and its `frame_point` is the only projection into the reframed frame (placement uses it, so captions avoid subjects exactly where reframe put them). `timeline.py` is the only place that decides frame counts and cut times. `compose.py` and `export.py` are the only writers of their generations. Rendering always goes through an injectable `BytesRunner`.

**Project layout added by this plan:**

```
projects/<name>/reels/<n>/
  plan.json        # ReelPlan (Plan 3's Director; compose writes `placed` back into cues)
  camera.json      # CameraFile: one stitched-space CameraPath per clip id (Plan 3's Cameraman)
  reframe/current.json + gen-<k>/{<clip>.mp4, <clip>.cmd, meta.json}
  compose/current.json + gen-<k>/{video.mp4, music.m4a, text.ass, draft.mp4, compose.json}
  final/current.json   + gen-<k>/{<platform>.mp4, <platform>_silent.mp4, audio_cue.txt, export.json}
projects/<name>/status/<n>/{reframe,compose,export}.status.json
```

**Commands to know:**
- `uv run pytest -q`: everything (ffmpeg needed; the libass test skips without an ffmpeg that has libass).
- `uv run pytest -m libass -v`: the libass draft test (needs `brew install ffmpeg-full`).
- `EDITZ_SAMPLE_INSV=<clip.insv> uv run pytest tests/test_reel_sample.py -v`: a whole reel from a real `.insv`.
- `editz schema plan`, `editz reframe <project> [--reel N]`, `editz compose <project> [--captions MODE] [--no-text]`, `editz export <project> [--platforms a,b | --platform x]`.

---

## Tasks

### Task 1: Export presets and the reel config sections

**Files:**
- Modify: `editz/config.py` (Plan 2c's `PlatformConfig`, `DEFAULT_PLATFORMS` and platform merge; new `[reframe]`, `[compose]`, `[placement]`)
- Test: `tests/test_config_2d.py`

- [ ] **Step 1: Decisions**

- Export presets extend Plan 2c's `[platforms.<name>]` tables (one table per platform holds its safe zone **and** its preset), as flat keys with the spec's defaults: 1080×1920, 30 fps, H.264 High level 4.1, 12 Mbps (maxrate 1.5×, buffer 2×), closed GOP of 0.5 s, AAC-LC 48 kHz stereo, −14 LUFS, −1 dBTP true peak, `filename` = the platform name.
- Per-platform values and where they come from (checked 2026-10-19):

| platform | max_duration_s | audio_kbps | source |
| --- | --- | --- | --- |
| reels | 180 | 192 | Instagram raised Reels to 3 minutes in January 2025 (Adam Mosseri; socialmediatoday.com, 2025-01-21). Instagram publishes no audio bitrate. |
| shorts | 180 | 384 | YouTube Shorts up to 3 minutes since 2024-10-15 (YouTube blog; socialmediatoday.com). YouTube's upload encoding guide (support.google.com/youtube/answer/1722171): H.264 High, CABAC, 2 B-frames, closed GOP of half the frame rate, 4:2:0, 1080p30 SDR 8 Mbps, AAC-LC 48 kHz stereo 384 kbps, moov at the front. |
| tiktok | 600 | 192 | TikTok raised uploads to 10 minutes in February 2022 (techcrunch.com, 2022-02-28); longer limits were only tests. TikTok publishes no audio bitrate. |

- 12 Mbps is the spec's figure (above YouTube's 8 Mbps recommendation for 1080p30, so platforms re-encode from a clean source). −14 LUFS is the spec's target for all three; none of the platforms publishes one for uploads.
- Plan 2c's merge validator kept only `safe_zone` from `DEFAULT_PLATFORMS`; it now keeps every default key, so `[platforms.tiktok] max_duration_s = 60` changes one key and the platform keeps its zone and the rest.
- `[reframe]` (output size, v360 interpolation, intermediate quality), `[compose]` (frame blending, loudness, beat tolerance) and `[placement]` (mode, rows, sampling, weights, hysteresis) get their own sections. `cubic` is the default interpolation: measured per changed camera command at 1080×1920 on an M4 Pro, `line` 22 ms, `cubic` 29 ms, `lanczos` 41 ms.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_config_2d.py`:

```python
from pathlib import Path

import pytest
from pydantic import ValidationError

from editz.config import Config, load_config


def test_export_presets_default_to_the_spec():
    p = Config().platforms
    assert (p["reels"].max_duration_s, p["shorts"].max_duration_s, p["tiktok"].max_duration_s) == (180, 180, 600)
    for name in ("reels", "shorts", "tiktok"):
        pc = p[name]
        assert (pc.width, pc.height, pc.fps, pc.video_kbps, pc.level) == (1080, 1920, 30, 12000, "4.1")
        assert (pc.loudness_lufs, pc.true_peak_db, pc.gop_s, pc.filename) == (-14.0, -1.0, 0.5, None)
    assert (p["shorts"].audio_kbps, p["reels"].audio_kbps) == (384, 192)
    assert p["tiktok"].safe_zone.bottom == 0.22  # Plan 2c's zones are untouched


def test_preset_override_keeps_other_defaults(tmp_path: Path):
    path = tmp_path / "config.toml"
    path.write_text('[platforms.tiktok]\nmax_duration_s = 60\n\n[platforms.reels.safe_zone]\ntop = 0.1\n')
    cfg = load_config(path)
    assert cfg.platforms["tiktok"].max_duration_s == 60 and cfg.platforms["tiktok"].safe_zone.top == 0.14
    assert cfg.platforms["reels"].safe_zone.top == 0.1 and cfg.platforms["reels"].max_duration_s == 180
    assert cfg.platforms["shorts"].audio_kbps == 384


def test_reel_sections_defaults():
    cfg = Config()
    assert (cfg.reframe.width, cfg.reframe.height, cfg.reframe.interp) == (1080, 1920, "cubic")
    assert (cfg.compose.loudness_lufs, cfg.compose.base_blend, cfg.compose.slow_blend) == (-14.0, "none", "blend")
    assert (cfg.placement.mode, cfg.placement.rows, cfg.placement.hysteresis) == ("auto", 9, 0.15)


@pytest.mark.parametrize("body", [
    "[platforms.reels]\nlevel = \"5.1\"\n",
    "[platforms.reels]\nwidth = 1081\n",
    "[platforms.reels]\nfilename = \"Reels Final\"\n",
    "[platforms.reels]\nbogus = 1\n",
    "[reframe]\ninterp = \"magic\"\n",
    "[compose]\nslow_blend = \"smear\"\n",
    "[placement]\nmode = \"left\"\n",
])
def test_invalid_reel_config_rejected(tmp_path: Path, body: str):
    path = tmp_path / "config.toml"
    path.write_text(body)
    with pytest.raises(ValidationError):
        load_config(path)
```

- [ ] **Step 3: Run them to verify they fail**

Run: `uv run pytest tests/test_config_2d.py -q`
Expected: FAIL with `AttributeError: 'PlatformConfig' object has no attribute 'max_duration_s'` (`3 failed, 7 passed`). The rejection cases already pass (`extra="forbid"` rejects the unknown keys today); after the change they pass for the right reason.

- [ ] **Step 4: Implement**

In `editz/config.py`, replace:

```python
class PlatformConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    safe_zone: SafeZone
```

with:

```python
class PlatformConfig(BaseModel):
    """One target platform: its UI safe zone (Plan 2c) and its export preset (Plan 2d)."""

    model_config = ConfigDict(extra="forbid")

    safe_zone: SafeZone
    max_duration_s: float = Field(180.0, gt=0, le=3600)  # longest upload the platform treats as short-form
    width: int = Field(1080, ge=16, multiple_of=2)
    height: int = Field(1920, ge=16, multiple_of=2)
    fps: int = Field(30, ge=1, le=120)
    video_kbps: int = Field(12000, ge=500, le=100000)  # x264 target bitrate; maxrate 1.5x, VBV buffer 2x
    level: Literal["4.0", "4.1", "4.2"] = "4.1"  # H.264 High profile at this level
    gop_s: float = Field(0.5, gt=0, le=10)  # closed GOP of half a second (YouTube's upload recommendation)
    audio_kbps: int = Field(192, ge=64, le=512)  # AAC-LC, 48 kHz stereo
    loudness_lufs: float = Field(-14.0, ge=-30, le=-5)
    true_peak_db: float = Field(-1.0, ge=-9, le=0)
    filename: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")] | None = None  # default: the name
```

Then replace:

```python
DEFAULT_PLATFORMS: dict[str, dict] = {
    "reels": {"safe_zone": {"top": 0.12, "bottom": 0.20, "left": 0.05, "right": 0.12}},
    "shorts": {"safe_zone": {"top": 0.12, "bottom": 0.20, "left": 0.05, "right": 0.15}},
    "tiktok": {"safe_zone": {"top": 0.14, "bottom": 0.22, "left": 0.06, "right": 0.15}},
}
```

with:

```python
# Export presets (Plan 2d) keep the spec's defaults (1080x1920, 30 fps, H.264 High, 12 Mbps, AAC 48 kHz,
# +faststart, -14 LUFS). Duration caps: Reels 3 min (Instagram, Jan 2025), Shorts 3 min (YouTube, Oct 2024),
# TikTok 10 min (Feb 2022). Shorts audio is 384 kbps, YouTube's upload recommendation; the others publish none.
DEFAULT_PLATFORMS: dict[str, dict] = {
    "reels": {"safe_zone": {"top": 0.12, "bottom": 0.20, "left": 0.05, "right": 0.12}, "max_duration_s": 180.0},
    "shorts": {"safe_zone": {"top": 0.12, "bottom": 0.20, "left": 0.05, "right": 0.15}, "max_duration_s": 180.0,
               "audio_kbps": 384},
    "tiktok": {"safe_zone": {"top": 0.14, "bottom": 0.22, "left": 0.06, "right": 0.15}, "max_duration_s": 600.0},
}
```

Then replace:

```python
        merged = {name: {"safe_zone": dict(p["safe_zone"])} for name, p in DEFAULT_PLATFORMS.items()}
```

with:

```python
        merged = {name: {**p, "safe_zone": dict(p["safe_zone"])} for name, p in DEFAULT_PLATFORMS.items()}
```

Then replace:

```python
PlatformName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,31}$")]
```

with:

```python
PlatformName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,31}$")]
Blend = Literal["none", "blend", "mci"]


class ReframeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    width: int = Field(1080, ge=16, multiple_of=2)
    height: int = Field(1920, ge=16, multiple_of=2)
    interp: Literal["line", "cubic", "lanczos"] = "cubic"  # v360 interpolation
    crf: int = Field(12, ge=0, le=51)  # an intermediate: compose re-encodes it
    preset: str = "fast"


class ComposeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    crf: int = Field(14, ge=0, le=51)  # the textless graded video that placement samples
    draft_crf: int = Field(16, ge=0, le=51)
    preset: str = "medium"
    base_blend: Blend = "none"  # frame-rate change at 1x or faster (e.g. 25 -> 30 fps): repeat/drop frames
    slow_blend: Blend = "blend"  # segments slower than 1x: blend neighbouring frames (ffmpeg `framerate`)
    loudness_lufs: float = Field(-14.0, ge=-30, le=-5)
    true_peak_db: float = Field(-1.0, ge=-9, le=0)
    audio_kbps: int = Field(256, ge=64, le=512)
    beat_tolerance_frames: float = Field(1.0, ge=0, le=10)  # cuts must sit this close to a beat


class PlacementConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["auto", "top", "middle", "bottom"] = "auto"  # project default (per reel: --captions)
    align: Literal["left", "center", "right"] = "center"
    max_width: float = Field(1.0, ge=0.3, le=1.0)  # share of the safe area's width a line may use
    rows: int = Field(9, ge=2, le=40)  # candidate rows inside the safe area
    samples_per_s: float = Field(2.0, gt=0, le=30)
    min_samples: int = Field(3, ge=1, le=100)
    max_samples: int = Field(12, ge=1, le=100)
    analysis_width: int = Field(270, ge=16, multiple_of=2)  # frames are scored at 270x480 for 1080x1920
    w_subject: float = Field(4.0, ge=0)
    w_edges: float = Field(1.0, ge=0)
    w_contrast: float = Field(0.6, ge=0)
    w_centre: float = Field(0.1, ge=0)
    hysteresis: float = Field(0.15, ge=0)  # a caption only moves when the new spot is this much better
```

Then replace:

```python
    text: TextConfig = TextConfig()
```

with:

```python
    text: TextConfig = TextConfig()
    reframe: ReframeConfig = ReframeConfig()
    compose: ComposeConfig = ComposeConfig()
    placement: PlacementConfig = PlacementConfig()
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_config_2d.py tests/test_config.py tests/test_config_2c.py tests/test_platforms.py -q`
Expected: PASS (`51 passed`)

- [ ] **Step 6: Run the whole suite**

Run: `uv run pytest -q`
Expected: PASS (`565 passed, 13 skipped`)

- [ ] **Step 7: Commit**

```bash
git add tests/test_config_2d.py editz/config.py
git commit -m "feat: export presets in the platform tables; reframe, compose, placement config"
```

---

### Task 2: The edit schemas: plan.json and camera.json

**Files:**
- Create: `editz/edit.py`
- Test: `tests/test_edit.py`

- [ ] **Step 1: Decisions**

- These are the files Plan 3's Director and Cameraman write, so the models are **strict**: `extra="forbid"`, pydantic strict mode (`"1"` is not a number), and every file is parsed as JSON text with `model_validate_json`. Checked on pydantic 2.14.1: in strict mode a model-level `mode="before"` validator turns JSON input into Python objects first, after which JSON arrays no longer validate as tuples. So these models use only field-level `before` validators and `after` validators.
- Versioned: `version: Literal[1]`; `editz schema plan|camera` (Task 12) prints the JSON Schema (draft 2020-12) for the agents' prompts and the schema check.
- **Time bases:** clip in/out, speed segments and camera keyframes are source seconds (Plan 2b's contract); text cues and music ducks are reel seconds.
- **Coordinate contract:** `CameraPath.space` is `Literal["stitched"]`, and `"proxy"` is refused with a message that says why (proxy angles are scouting hints only) and what to run instead. `stabilization` records what the angles were measured on (from `editz track --stitched`); reframe compares it with the final entry's (Task 5).
- `ClipPlan`: source, optional `stitched` key, `in_s`/`out_s` **or** `frames` `[start, end)` (like Plan 2a's `StitchJob`), speed segments (`from_s`, `to_s`, `speed` 0.1–4, `blend`), intent.
- `TextCue`: role (hook / caption / CTA), text, start/end, a style name (the plan's `styles`, else the role's default style), `position` = `auto | top | middle | bottom | {x, y}` (or unset: the reel's or config's default), `align`, `max_width`, and `placed`: where `auto` put it, written back with a `basis` fingerprint (Task 9).
- `ReelPlan`: clips, cues, `music` (track, start offset, fades, ducks, reason; required, since every reel is cut to a track), `look` (a Plan 2c library name), `fonts` (display + body + reason; required when there are cues), `styles`, `placement`, `platforms` / `platform`.
- `Keyframe.fov` is the **horizontal** field of view, as in Plan 2b's `View` (default 70°: 121° → 111° tall at 9:16 is too wide for most shots). Roll uses v360's sign, measured in Task 3.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_edit.py`:

```python
import json
from pathlib import Path

import pytest

from editz.edit import (
    DEFAULT_STYLES, SCHEMAS, CameraFile, ClipPlan, EditError, ReelPlan, load_camera, load_plan, save_model, schema,
)

KEY = "00000000000000aa"
SID = "VID_20261012_101500_007"


def plan_json(**over) -> dict:
    data = {
        "reel": 1,
        "clips": [{"id": "c1", "source": SID, "stitched": KEY, "in_s": 1.0, "out_s": 3.0,
                   "speed": [{"from_s": 2.0, "to_s": 3.0, "speed": 0.5}]}],
        "cues": [{"role": "hook", "text": "Wait for it", "start_s": 0.0, "end_s": 2.0},
                 {"role": "caption", "text": "Nepal, 2026", "start_s": 2.0, "end_s": 4.0,
                  "position": {"x": 0.5, "y": 0.3}}],
        "music": {"track": "click", "start_s": 0.5, "reason": "120 BPM"},
        "fonts": {"display": "Anton", "body": "Inter", "reason": "fast action"},
        "look": "warm-film",
    }
    data.update(over)
    return data


def camera_json(**over) -> dict:
    path = {"space": "stitched", "source": SID, "keyframes": [{"t": 1.0, "yaw": 0.0, "pitch": -5.0, "fov": 75.0},
                                                               {"t": 3.0, "yaw": 40.0, "pitch": 0.0, "fov": 70.0}]}
    path.update(over)
    return {"reel": 1, "clips": {"c1": path}}


def test_plan_roundtrip(tmp_path: Path):
    plan = ReelPlan.model_validate_json(json.dumps(plan_json()))
    assert plan.version == 1 and plan.fps == 30 and plan.clips[0].speed[0].blend == "auto"
    assert plan.cues[1].position.x == 0.5 and plan.cues[0].position is None
    assert plan.style_for(plan.cues[0]) == DEFAULT_STYLES["hook"]
    save_model(tmp_path / "plan.json", plan)
    assert load_plan(tmp_path / "plan.json") == plan


def test_camera_roundtrip(tmp_path: Path):
    cam = CameraFile.model_validate_json(json.dumps(camera_json()))
    assert cam.clips["c1"].keyframes[0].ease == "smooth" and cam.clips["c1"].smoothing_s == 0.25
    save_model(tmp_path / "camera.json", cam)
    assert load_camera(tmp_path / "camera.json") == cam


def test_proxy_space_camera_paths_are_refused():
    with pytest.raises(ValueError, match="scouting hints"):
        CameraFile.model_validate_json(json.dumps(camera_json(space="proxy")))


@pytest.mark.parametrize("bad", [
    {"keyframes": [{"t": 2.0, "yaw": 0.0, "pitch": 0.0}, {"t": 1.0, "yaw": 0.0, "pitch": 0.0}]},
    {"keyframes": []},
    {"keyframes": [{"t": 0.0, "yaw": "10", "pitch": 0.0}]},  # strict: no strings for numbers
    {"keyframes": [{"t": 0.0, "yaw": 190.0, "pitch": 0.0}]},
    {"keyframes": [{"t": 0.0, "yaw": 0.0, "pitch": 0.0, "fov": 150.0}]},
    {"track": "../../etc/passwd"},
    {"zoom": 2},
])
def test_bad_camera_paths(bad):
    with pytest.raises(ValueError):
        CameraFile.model_validate_json(json.dumps(camera_json(**bad)))


@pytest.mark.parametrize(("over", "match"), [
    ({"clips": []}, "at least 1"),
    ({"clips": [{"id": "c1", "source": SID, "in_s": 1.0, "out_s": 3.0, "frames": [10, 30]}]}, "not both"),
    ({"clips": [{"id": "c1", "source": SID, "in_s": 3.0, "out_s": 1.0}]}, "out_s must be greater"),
    ({"clips": [{"id": "c1", "source": SID, "frames": [30, 30]}]}, "frames"),
    ({"clips": [{"id": "c1", "source": SID, "in_s": 1.0, "out_s": 3.0,
                 "speed": [{"from_s": 0.5, "to_s": 2.0, "speed": 2.0}]}]}, "inside the clip"),
    ({"clips": [{"id": "c1", "source": SID, "in_s": 1.0, "out_s": 4.0,
                 "speed": [{"from_s": 2.0, "to_s": 3.0, "speed": 2.0}, {"from_s": 2.5, "to_s": 3.5, "speed": 2.0}]}]},
     "overlap"),
    ({"clips": [{"id": "c1", "source": SID, "in_s": 1.0, "out_s": 2.0}] * 2}, "duplicate clip id"),
    ({"clips": [{"id": "C 1", "source": SID, "in_s": 1.0, "out_s": 2.0}]}, "pattern"),
    ({"cues": [{"role": "hook", "text": "x", "start_s": 2.0, "end_s": 2.0}]}, "end_s must be greater"),
    ({"cues": [{"role": "hook", "text": "   ", "start_s": 0.0, "end_s": 2.0}]}, "empty"),
    ({"cues": [{"role": "hook", "text": "x", "start_s": 0.0, "end_s": 1.0, "style": "neon"}]}, "unknown style"),
    ({"fonts": None}, "no fonts"),
    ({"platforms": ["reels"], "platform": "tiktok"}, "not both"),
    ({"music": {"track": "x", "start_s": "1"}}, "valid number"),
    ({"extra": 1}, "Extra inputs"),
])
def test_bad_plans(over, match):
    with pytest.raises(ValueError, match=match):
        ReelPlan.model_validate_json(json.dumps(plan_json(**over)))


def test_frames_clip_and_custom_style():
    plan = ReelPlan.model_validate_json(json.dumps(plan_json(
        clips=[{"id": "c1", "source": SID, "frames": [10, 30]}],
        styles={"neon": {"font": "display", "preset": "box", "size": 120, "animation": "typewriter"}},
        cues=[{"role": "cta", "text": "Follow", "start_s": 0.0, "end_s": 1.0, "style": "neon"}])))
    assert plan.clips[0].frames == (10, 30)
    assert plan.style_for(plan.cues[0]).preset == "box"


def test_schema_export():
    assert sorted(SCHEMAS) == ["camera", "plan"]
    s = schema("plan")
    assert s["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert s["properties"]["version"]["const"] == 1 and s["additionalProperties"] is False
    assert s["$defs"]["TextCue"]["additionalProperties"] is False
    c = schema("camera")
    assert c["$defs"]["CameraPath"]["properties"]["space"]["const"] == "stitched"
    with pytest.raises(EditError, match="unknown schema"):
        schema("nope")


def test_load_errors_are_one_line(tmp_path: Path):
    p = tmp_path / "plan.json"
    with pytest.raises(EditError, match="cannot read"):
        load_plan(p)
    p.write_text(json.dumps(plan_json(fps=29)))
    with pytest.raises(EditError, match=r"invalid plan .*plan.json: fps: "):
        load_plan(p)
    p.write_text("{not json")
    with pytest.raises(EditError, match="invalid plan"):
        load_plan(p)


def test_clip_frames_accessor():
    clip = ClipPlan.model_validate_json(json.dumps({"id": "a", "source": SID, "in_s": 0.5, "out_s": 1.5}))
    assert (clip.in_s, clip.out_s, clip.frames) == (0.5, 1.5, None)
```

- [ ] **Step 3: Run them to verify they fail**

Run: `uv run pytest tests/test_edit.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.edit'` (`1 error`).

- [ ] **Step 4: Implement**

Create `editz/edit.py`:

```python
"""The edit, as data: plan.json (ReelPlan) and camera.json (CameraFile) for one reel.

These are the schemas Plan 3's agents emit, so they are strict and versioned:
- every model forbids unknown keys and runs in pydantic's strict mode (no "1" for 1);
- files are always parsed as JSON text (model_validate_json), so arrays become tuples where a field is a tuple;
- `version` is a literal, bumped on any breaking change; `editz schema plan|camera` prints the JSON Schema.

Times: clip in/out, speed segments and camera keyframes are SOURCE seconds (Plan 2b's contract); text cues and
ducking are REEL seconds (0 = first frame of the reel). Camera angles must be in "stitched" space: measured on
the final stitched range (`editz track --stitched`), never on a proxy (proxy angles are scouting hints only).
"""
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator, model_validator

from editz.fsutil import write_json

STRICT = ConfigDict(extra="forbid", strict=True)

ClipId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,31}$")]
SourceId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")]
StitchKey = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{16}$")]
StyleName = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,31}$")]
PlatformName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,31}$")]
LookName = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")]
Seconds = Annotated[float, Field(ge=0)]
Unit = Annotated[float, Field(ge=0, le=1)]
Role = Literal["hook", "caption", "cta"]
Align = Literal["left", "center", "right"]
Mode = Literal["auto", "top", "middle", "bottom"]
Ease = Literal["smooth", "ease", "linear", "hold"]
Blend = Literal["auto", "none", "blend", "mci"]


class EditError(Exception):
    pass


# ---- camera.json ------------------------------------------------------------------------------------------


class Keyframe(BaseModel):
    """Where the virtual camera looks at source time t. `ease` shapes the move from here to the next keyframe."""

    model_config = STRICT

    t: Seconds
    yaw: Annotated[float, Field(ge=-180, le=180)]  # degrees, +right (ffmpeg v360 / editz.views)
    pitch: Annotated[float, Field(ge=-90, le=90)]  # degrees, +up
    fov: Annotated[float, Field(ge=20, le=120)] = 70.0  # HORIZONTAL field of view of the 9:16 frame, degrees
    roll: Annotated[float, Field(ge=-45, le=45)] = 0.0  # degrees, v360's sign: + turns the picture anticlockwise
    ease: Ease = "smooth"


class CameraPath(BaseModel):
    model_config = STRICT

    space: Literal["stitched"]
    source: SourceId
    measured_on: StitchKey | None = None  # the stitched entry the angles were measured on (e.g. a low-res preview)
    stabilization: dict[str, str | bool | int | float | None] | None = None  # from `editz track --stitched`
    keyframes: Annotated[list[Keyframe], Field(min_length=1)]
    smoothing_s: Annotated[float, Field(ge=0, le=5)] = 0.25  # zero-phase smoothing time constant (0 = off)
    track: str | None = None  # tracks/<source>/stitched-....json: subjects caption placement keeps clear of
    subjects: list[int] | None = None  # track ids to keep clear of (default: every track in the file)

    @field_validator("space", mode="before")
    @classmethod
    def _stitched_only(cls, value):
        if value == "proxy":
            raise ValueError("camera paths must be measured on stitched frames: proxy-space angles are scouting "
                             "hints only (track the stitched range with `editz track --stitched <key>`)")
        return value

    @field_validator("track")
    @classmethod
    def _track_path(cls, value: str | None) -> str | None:
        if value is None:
            return value
        parts = Path(value).parts
        if len(parts) != 3 or parts[0] != "tracks" or ".." in parts or not value.endswith(".json"):
            raise ValueError("track must be a project-relative tracks/<source>/<file>.json path")
        return value

    @model_validator(mode="after")
    def _ascending(self) -> "CameraPath":
        times = [k.t for k in self.keyframes]
        if any(b <= a for a, b in zip(times, times[1:])):
            raise ValueError("keyframe times must be strictly increasing")
        return self


class CameraFile(BaseModel):
    model_config = STRICT

    version: Literal[1] = 1
    reel: Annotated[int, Field(ge=1)] = 1
    clips: dict[ClipId, CameraPath]


# ---- plan.json --------------------------------------------------------------------------------------------


class SpeedSegment(BaseModel):
    """Play source seconds [from_s, to_s) at `speed` (0.5 = half speed). Outside segments the clip plays at 1x."""

    model_config = STRICT

    from_s: Seconds
    to_s: Seconds
    speed: Annotated[float, Field(ge=0.1, le=4.0)]
    blend: Blend = "auto"  # frame-rate change: auto = [compose] slow_blend below 1x, base_blend otherwise

    @model_validator(mode="after")
    def _order(self) -> "SpeedSegment":
        if self.to_s <= self.from_s:
            raise ValueError("speed segment to_s must be greater than from_s")
        return self


class ClipPlan(BaseModel):
    model_config = STRICT

    id: ClipId
    source: SourceId
    stitched: StitchKey | None = None  # stitched/<key>/ holding the frames (default: the one entry covering them)
    in_s: Seconds | None = None
    out_s: Seconds | None = None
    frames: tuple[Annotated[int, Field(ge=0)], Annotated[int, Field(ge=0)]] | None = None  # or [start, end) frames
    speed: list[SpeedSegment] = []
    intent: Annotated[str, Field(max_length=300)] = ""

    @model_validator(mode="after")
    def _range(self) -> "ClipPlan":
        if self.frames is not None:
            if self.in_s is not None or self.out_s is not None:
                raise ValueError("give in_s/out_s or frames, not both")
            if self.frames[1] <= self.frames[0]:
                raise ValueError("frames must be a non-empty [start, end) range")
        else:
            if self.in_s is None or self.out_s is None:
                raise ValueError("give in_s and out_s, or frames")
            if self.out_s <= self.in_s:
                raise ValueError("out_s must be greater than in_s")
            for seg in self.speed:
                if seg.from_s < self.in_s - 1e-9 or seg.to_s > self.out_s + 1e-9:
                    raise ValueError(f"speed segment {seg.from_s:g}-{seg.to_s:g}s is not inside the clip "
                                     f"({self.in_s:g}-{self.out_s:g}s)")
        for a, b in zip(self.speed, self.speed[1:]):
            if b.from_s < a.to_s:
                raise ValueError("speed segments must be in order and must not overlap")
        return self


class Point(BaseModel):
    """A position as fractions of the frame (0,0 top left): the centre of the text block."""

    model_config = STRICT

    x: Unit
    y: Unit


class CueStyle(BaseModel):
    model_config = STRICT

    font: Literal["display", "body"]  # which font of the reel's pair
    preset: Literal["auto", "outline", "shadow", "box"] = "auto"  # auto: outline, or a box when contrast is low
    size: Annotated[int, Field(ge=8, le=400)] | None = None  # px at the output height (default: Plan 2c's per role)
    weight: Annotated[int, Field(ge=100, le=900)] | None = None
    animation: Literal["none", "pop", "slide", "fade", "typewriter"] = "none"


DEFAULT_STYLES: dict[str, CueStyle] = {
    "hook": CueStyle(font="display", animation="pop"),
    "caption": CueStyle(font="body", animation="fade"),
    "cta": CueStyle(font="display", animation="slide"),
}


class Placed(BaseModel):
    """Where `auto` placement put a cue, written back into plan.json so a re-run is repeatable."""

    model_config = STRICT

    x: Unit
    y: Unit
    align: Align
    cost: float
    basis: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{16}$")]  # fingerprint of what the choice saw


class TextCue(BaseModel):
    model_config = STRICT

    role: Role
    text: Annotated[str, Field(min_length=1, max_length=300)]
    start_s: Seconds  # reel seconds
    end_s: Seconds
    style: StyleName | None = None  # a key of ReelPlan.styles or a default style (hook, caption, cta)
    position: Mode | Point | None = None  # None: the reel's placement, else [placement] mode
    align: Align | None = None
    max_width: Annotated[float, Field(ge=0.3, le=1.0)] | None = None
    placed: Placed | None = None

    @model_validator(mode="after")
    def _check(self) -> "TextCue":
        if not self.text.strip():
            raise ValueError("cue text is empty")
        if self.end_s <= self.start_s:
            raise ValueError("cue end_s must be greater than start_s")
        return self


class Duck(BaseModel):
    """Lower the music between two reel times (0.2 s ramps)."""

    model_config = STRICT

    start_s: Seconds
    end_s: Seconds
    gain_db: Annotated[float, Field(ge=-40, le=0)] = -12.0

    @model_validator(mode="after")
    def _order(self) -> "Duck":
        if self.end_s <= self.start_s:
            raise ValueError("duck end_s must be greater than start_s")
        return self


class MusicCue(BaseModel):
    model_config = STRICT

    track: Annotated[str, Field(min_length=1, max_length=500)]  # music.json id, path under music/, or a file
    start_s: Seconds = 0.0  # offset into the track that plays at reel time 0
    fade_in_s: Annotated[float, Field(ge=0, le=10)] = 0.0
    fade_out_s: Annotated[float, Field(ge=0, le=10)] = 1.0
    duck: list[Duck] = []
    reason: Annotated[str, Field(max_length=300)] = ""


class FontPair(BaseModel):
    model_config = STRICT

    display: Annotated[str, Field(min_length=1, max_length=100)]  # hook / CTA family (fonts.json family or id)
    body: Annotated[str, Field(min_length=1, max_length=100)]  # caption family
    reason: Annotated[str, Field(max_length=300)] = ""


class ReelPlan(BaseModel):
    model_config = STRICT

    version: Literal[1] = 1
    reel: Annotated[int, Field(ge=1)] = 1
    fps: Literal[24, 25, 30, 50, 60] = 30  # output frame rate of the draft
    clips: Annotated[list[ClipPlan], Field(min_length=1)]
    cues: list[TextCue] = []
    music: MusicCue
    look: LookName | None = None  # a luts/ library look (Plan 2c); None = ungraded
    fonts: FontPair | None = None
    styles: dict[StyleName, CueStyle] = {}
    placement: Mode | None = None  # reel default for cues without a position
    platforms: list[PlatformName] = []  # export targets (empty: [platforms] defaults)
    platform: PlatformName | None = None  # optimise for one platform (its safe zone and cap)
    notes: Annotated[str, Field(max_length=2000)] = ""

    @model_validator(mode="after")
    def _check(self) -> "ReelPlan":
        ids = [c.id for c in self.clips]
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        if dupes:
            raise ValueError(f"duplicate clip id(s): {', '.join(dupes)}")
        for cue in self.cues:
            name = cue.style or cue.role
            if name not in self.styles and name not in DEFAULT_STYLES:
                raise ValueError(f"cue {cue.text!r} uses unknown style {name!r}")
        if self.cues and self.fonts is None:
            raise ValueError("the plan has text cues but no fonts (set fonts.display and fonts.body)")
        if self.platforms and self.platform:
            raise ValueError("give platforms or platform, not both")
        return self

    def style_for(self, cue: TextCue) -> CueStyle:
        name = cue.style or cue.role
        return self.styles.get(name) or DEFAULT_STYLES[name]


# ---- files and schemas ------------------------------------------------------------------------------------

SCHEMAS: dict[str, type[BaseModel]] = {"plan": ReelPlan, "camera": CameraFile}


def schema(name: str) -> dict:
    """The JSON Schema (draft 2020-12) of `plan` or `camera`."""
    model = SCHEMAS.get(name)
    if model is None:
        raise EditError(f"unknown schema {name!r}; choose from {', '.join(sorted(SCHEMAS))}")
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", **model.model_json_schema()}


def load_model(path: Path, model: type[BaseModel], what: str):
    try:
        data = path.read_bytes()
    except OSError as e:
        raise EditError(f"cannot read {what} {path}: {e.strerror or e}") from e
    try:
        return model.model_validate_json(data)
    except ValidationError as e:
        err = e.errors()[0]
        loc = ".".join(str(x) for x in err["loc"]) or "(file)"
        raise EditError(f"invalid {what} {path}: {loc}: {err['msg']}") from e


def load_plan(path: Path) -> ReelPlan:
    return load_model(path, ReelPlan, "plan")


def load_camera(path: Path) -> CameraFile:
    return load_model(path, CameraFile, "camera file")


def save_model(path: Path, model: BaseModel) -> None:
    """Atomic write (temp file + rename, Plan 2a's write_json)."""
    write_json(path, model.model_dump(mode="json"))
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_edit.py -q`
Expected: PASS (`29 passed`)

- [ ] **Step 6: Commit**

```bash
git add tests/test_edit.py editz/edit.py
git commit -m "feat: strict, versioned plan.json and camera.json schemas"
```

---

### Task 3: Camera paths: interpolation, smoothing, sendcmd, projection

**Files:**
- Create: `editz/camera.py`
- Test: `tests/test_camera.py`

- [ ] **Step 1: Decisions**

Checked with ffmpeg 9.0.1 (and again on 9.0.2) before writing this:
- `ffmpeg -h filter=v360` marks `yaw`, `pitch`, `roll`, `h_fov`, `v_fov`, `d_fov` with `T`: they are runtime commands, so **sendcmd works and no fallback (per-frame chunks, zmq) is needed**.
- With the default `reset_rot=0`, commands are relative and accumulate: `yaw 30` then `yaw 40` looked 70° right. With `reset_rot=1` each command sets an absolute angle and the other angles keep their values. editz always uses `reset_rot=1`.
- One `d_fov` command sets the zoom: v360 derives `h_fov`/`v_fov` from it and the output aspect, so a pose costs at most four commands and only changed values are sent.
- Every command rebuilds v360's remap table: 22 / 29 / 41 ms per command (line / cubic / lanczos) at 1080×1920 on an M4 Pro, against ~5 ms a frame for a fixed view.
- sendcmd fires on the first frame whose time is ≥ the command's. Frame k's commands are timed (k − 0.5)/fps, so rounding never moves them onto the wrong frame (Task 6 proves it per frame).
- Roll is applied last, in the camera: +roll turns the picture anticlockwise (a point right of centre moves up). `frame_point` reproduces v360 to within 1.5 px for yaw/pitch/roll/fov combinations and across the ±180° seam (the ffmpeg-backed test below).

Interpolation and smoothing:
- Per keyframe `ease` for the move to the next keyframe: `linear`, `hold`, `ease` (smoothstep: stops at each keyframe), `smooth` (default: cubic Hermite with Fritsch–Carlson monotone slopes, zero at the first and last keyframe). Monotone slopes pass through every keyframe and never overshoot, so a pan doesn't swing past its target; zero end slopes join the holds before and after the path smoothly.
- Yaw is unwrapped first, so 170° → −170° goes through 180°, and wrapped back to (−180, 180] for v360.
- Then each channel goes through a **zero-phase critically damped low-pass** (two one-pole filters, forwards and backwards, edges held) with time constant `smoothing_s` (default 0.25 s): jitter from dense tracked keyframes goes, nothing lags the action, and no scipy is needed. Savitzky–Golay was the alternative; it needs scipy and rings on steps.
- Poses are rounded to 0.01°, so unchanged values really are unchanged and send no command.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_camera.py`:

```python
import json
import subprocess

import numpy as np
import pytest
from media import needs_ffmpeg

from editz.camera import (
    Pose, channel, d_fov, frame_point, poses_for, sendcmd_script, smooth, unwrap, v360_filter,
)
from editz.edit import CameraPath
from editz.views import angles_to_equirect

SID = "VID_20261012_101500_007"


def path(keyframes, smoothing_s=0.0) -> CameraPath:
    return CameraPath.model_validate_json(json.dumps(
        {"space": "stitched", "source": SID, "keyframes": keyframes, "smoothing_s": smoothing_s}))


def test_unwrap_takes_the_short_way_round():
    assert unwrap([170.0, -170.0, -150.0, 170.0]) == [170.0, 190.0, 210.0, 170.0]
    assert unwrap([]) == []


def test_channel_eases():
    t = np.array([0.0, 0.5, 1.0, 1.5, 2.0, 3.0])
    assert channel([0.0, 2.0], [0.0, 10.0], ["linear", "linear"], t).tolist() == [0, 2.5, 5, 7.5, 10, 10]
    assert channel([0.0, 2.0], [0.0, 10.0], ["hold", "linear"], t).tolist() == [0, 0, 0, 0, 10, 10]
    ease = channel([0.0, 2.0], [0.0, 10.0], ["ease", "linear"], np.array([0.0, 0.02, 1.0, 1.98, 2.0]))
    assert ease[2] == pytest.approx(5) and ease[1] < 0.01 and ease[3] > 9.99  # slow in, slow out
    assert channel([1.0], [7.0], ["smooth"], t).tolist() == [7.0] * 6


def test_smooth_interpolation_never_overshoots():
    times, values = [0.0, 1.0, 2.0, 3.0], [0.0, 10.0, 10.0, 30.0]
    t = np.linspace(0, 3, 301)
    v = channel(times, values, ["smooth"] * 4, t)
    assert v.min() >= 0 and v.max() <= 30 and np.all(np.diff(v) >= -1e-9)  # monotone data stays monotone
    assert v[np.searchsorted(t, 1.5)] == pytest.approx(10)  # flat between equal keyframes (no bulge)


def test_smoothing_is_zero_phase_and_keeps_constants():
    assert smooth(np.full(50, 3.0), 25, 0.5).tolist() == pytest.approx([3.0] * 50)
    step = np.r_[np.zeros(50), np.ones(50)]
    out = smooth(step, 25, 0.2)
    assert out[49] == pytest.approx(1 - out[50], abs=1e-6)  # symmetric about the step: no lag
    assert 0.3 < out[49] < 0.5 and out[0] == pytest.approx(0, abs=1e-3) and out[-1] == pytest.approx(1, abs=1e-3)
    assert smooth(step, 25, 0.0).tolist() == step.tolist()


def test_poses_wrap_across_the_seam_and_round():
    p = path([{"t": 1.0, "yaw": 170.0, "pitch": 0.0, "fov": 60.0, "ease": "linear"},
              {"t": 2.0, "yaw": -170.0, "pitch": 10.0, "fov": 80.0}])
    poses = poses_for(p, [1.0, 1.5, 2.0, 2.5])
    assert [q.yaw for q in poses] == [170.0, 180.0, -170.0, -170.0]
    assert [q.pitch for q in poses] == [0.0, 5.0, 10.0, 10.0] and poses[1].fov == 70.0
    assert poses[0] == Pose(170.0, 0.0, 60.0, 0.0)


def test_d_fov_and_filter():
    assert d_fov(90, 1080, 1920) == pytest.approx(127.7662, abs=1e-4)
    assert v360_filter(Pose(-12.5, 3.0, 90.0, 0.0), 1080, 1920, "cubic") == (
        "v360@cam=e:flat:yaw=-12.5:pitch=3:roll=0:d_fov=127.7662:w=1080:h=1920:reset_rot=1:interp=cubic")


def test_sendcmd_script_sends_only_changes_half_a_frame_early():
    poses = [Pose(0, 0, 70, 0), Pose(1, 0, 70, 0), Pose(1, 0, 70, 0), Pose(2, -1, 72, 0)]
    lines = sendcmd_script(poses, 25.0, 1080, 1920).splitlines()
    assert lines == [
        "0.020000 v360@cam yaw 1;",
        f"0.100000 v360@cam yaw 2, v360@cam pitch -1, v360@cam d_fov {d_fov(72, 1080, 1920):.4f};",
    ]
    assert sendcmd_script(poses[:1], 25.0, 1080, 1920) == ""


def test_frame_point_centre_roll_and_behind():
    pose = Pose(30.0, -10.0, 70.0, 0.0)
    assert frame_point(pose, 1080, 1920, 30.0, -10.0) == pytest.approx((540, 960))
    assert frame_point(pose, 1080, 1920, -150.0, 10.0) is None
    u0, v0 = frame_point(pose, 1080, 1920, 40.0, -10.0)
    u1, v1 = frame_point(Pose(30.0, -10.0, 70.0, 90.0), 1080, 1920, 40.0, -10.0)
    assert u0 > 540 and (u1, v1) == pytest.approx((540 - (960 - v0), 960 - (u0 - 540)))  # +roll: right goes up


@needs_ffmpeg
@pytest.mark.parametrize("pose", [Pose(40, 20, 90, 30), Pose(30, 5, 90, -30), Pose(30, 5, 60, 0),
                                  Pose(-170, 0, 80, 10)])
def test_frame_point_matches_ffmpeg(pose):
    """A dot drawn at (yaw 50, pitch 20) or (yaw 175, pitch 0) lands where frame_point predicts."""
    yaw, pitch = (175.0, 0.0) if pose.yaw < 0 else (50.0, 20.0)
    w, h = 1440, 720
    x, y = angles_to_equirect(yaw, pitch, w, h)
    src = f"color=c=black:s={w}x{h}:d=1,drawbox=x={round(x) - 2}:y={round(y) - 2}:w=4:h=4:c=white:t=fill"
    raw = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", src, "-frames:v", "1",
                          "-vf", v360_filter(pose, 640, 360, "line") + ",format=gray", "-f", "rawvideo", "-"],
                         capture_output=True, check=True)
    img = np.frombuffer(raw.stdout, np.uint8).reshape(360, 640).astype(float)
    ys, xs = np.nonzero(img > 60)
    wts = img[ys, xs]
    centre = ((xs * wts).sum() / wts.sum() + 0.5, (ys * wts).sum() / wts.sum() + 0.5)
    assert centre == pytest.approx(frame_point(pose, 640, 360, yaw, pitch), abs=1.5)
```

- [ ] **Step 3: Run them to verify they fail**

Run: `uv run pytest tests/test_camera.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.camera'` (`1 error`).

- [ ] **Step 4: Implement**

Create `editz/camera.py`:

```python
"""Camera paths -> one pose per frame -> a v360 sendcmd script, and the matching projection maths.

Checked against ffmpeg 9.0.1:
- v360's yaw, pitch, roll and d_fov are runtime commands (`T` flag). With `reset_rot=1` each command sets an
  ABSOLUTE angle and the others keep their values; with the default (0) commands add up as relative rotations.
- One `d_fov` command sets the zoom: v360 derives h_fov and v_fov from it and the output aspect, so a pose
  change costs at most four commands (yaw, pitch, roll, d_fov) and only changed values are sent.
- Every command rebuilds v360's remap table (about 22 / 29 / 41 ms for line / cubic / lanczos at 1080x1920 on an
  M4 Pro), so unchanged values are never re-sent.
- sendcmd fires a command on the first frame whose time is >= the command's time. Commands for frame k are
  timed (k - 0.5) / fps, half a frame early, so float rounding can never move them to the wrong frame.
- Roll is applied last, in the camera: +roll turns the picture anticlockwise (a point right of centre moves up).

Interpolation between keyframes follows each keyframe's `ease`: "linear"; "hold" (jump at the next keyframe);
"ease" (smoothstep: stops at every keyframe); "smooth" (monotone cubic Hermite, Fritsch-Carlson slopes: passes
through every keyframe without overshooting, so a pan never swings past its target). Yaw is unwrapped first so
a move from 170 to -170 goes the short way, through 180. Then each channel is smoothed with a zero-phase,
critically damped low-pass (two one-pole filters run forwards and backwards, time constant `smoothing_s`):
jitter from dense, tracked keyframes goes, and nothing lags behind the action.
"""
import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from editz.edit import CameraPath
from editz.views import View, angles_to_flat, wrap_yaw

TARGET = "v360@cam"


@dataclass(frozen=True)
class Pose:
    yaw: float
    pitch: float
    fov: float  # horizontal, degrees
    roll: float = 0.0


def unwrap(yaws: Sequence[float]) -> list[float]:
    """Shift each yaw by whole turns so it is within 180 degrees of the previous one."""
    out: list[float] = []
    for y in yaws:
        if out:
            y = out[-1] + wrap_yaw(y - out[-1])
            if y - out[-1] == 180.0:  # exactly opposite: keep turning the way the numbers go
                y = out[-1] + 180.0
        out.append(float(y))
    return out


def _slopes(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Fritsch-Carlson monotone slopes at inner keyframes (0 where the data turns), and 0 at the first and last
    keyframe, where the path joins the constant hold before and after it."""
    n = len(x)
    m = np.zeros(n)
    d = np.diff(y) / np.diff(x)
    h = np.diff(x)
    for i in range(1, n - 1):
        if d[i - 1] * d[i] > 0:
            w1, w2 = 2 * h[i] + h[i - 1], h[i] + 2 * h[i - 1]
            m[i] = (w1 + w2) / (w1 / d[i - 1] + w2 / d[i])
    return m


def channel(times: Sequence[float], values: Sequence[float], eases: Sequence[str], t: np.ndarray) -> np.ndarray:
    """Interpolate one channel at times t (held constant before the first and after the last keyframe)."""
    x = np.asarray(times, dtype=float)
    y = np.asarray(values, dtype=float)
    t = np.asarray(t, dtype=float)
    if len(x) == 1:
        return np.full(t.shape, y[0])
    m = _slopes(x, y)
    out = np.empty(t.shape)
    for n, tq in enumerate(t):
        if tq <= x[0]:
            out[n] = y[0]
            continue
        if tq >= x[-1]:
            out[n] = y[-1]
            continue
        i = int(np.searchsorted(x, tq, side="right") - 1)
        h = x[i + 1] - x[i]
        u = (tq - x[i]) / h
        ease = eases[i]
        if ease == "hold":
            out[n] = y[i]
        elif ease == "linear":
            out[n] = y[i] + (y[i + 1] - y[i]) * u
        elif ease == "ease":
            out[n] = y[i] + (y[i + 1] - y[i]) * (u * u * (3 - 2 * u))
        else:  # smooth: cubic Hermite with monotone slopes
            h00, h10 = 2 * u**3 - 3 * u**2 + 1, u**3 - 2 * u**2 + u
            h01, h11 = -2 * u**3 + 3 * u**2, u**3 - u**2
            out[n] = h00 * y[i] + h10 * h * m[i] + h01 * y[i + 1] + h11 * h * m[i + 1]
    return out


def smooth(values: np.ndarray, fps: float, tau: float) -> np.ndarray:
    """Zero-phase critically damped low-pass: two one-pole filters, forwards then backwards, edges held."""
    v = np.asarray(values, dtype=float)
    if tau <= 0 or len(v) < 2:
        return v.copy()
    a = 1.0 - math.exp(-1.0 / (fps * tau))
    pad = int(math.ceil(6 * tau * fps))
    x = np.concatenate([np.full(pad, v[0]), v, np.full(pad, v[-1])])

    def one_pole(seq: np.ndarray) -> np.ndarray:
        out = np.empty_like(seq)
        acc = seq[0]
        for i, s in enumerate(seq):
            acc += a * (s - acc)
            out[i] = acc
        return out

    for _ in range(2):  # forwards + backwards, twice = critically damped (second order), no phase shift
        x = one_pole(x)
        x = one_pole(x[::-1])[::-1]
    return x[pad:pad + len(v)]


def poses_for(path: CameraPath, times: Sequence[float], fps: float | None = None) -> list[Pose]:
    """One pose per time (source seconds). `fps` (the frame rate of `times`) enables smoothing."""
    kt = [k.t for k in path.keyframes]
    eases = [k.ease for k in path.keyframes]
    t = np.asarray(times, dtype=float)
    chans = {
        "yaw": channel(kt, unwrap([k.yaw for k in path.keyframes]), eases, t),
        "pitch": channel(kt, [k.pitch for k in path.keyframes], eases, t),
        "fov": channel(kt, [k.fov for k in path.keyframes], eases, t),
        "roll": channel(kt, [k.roll for k in path.keyframes], eases, t),
    }
    if fps and path.smoothing_s > 0:
        chans = {k: smooth(v, fps, path.smoothing_s) for k, v in chans.items()}
    r = lambda x: round(float(x), 2) + 0.0  # noqa: E731  (+0.0 turns -0.0 into 0.0)
    return [Pose(r(wrap_yaw(y)), r(min(90.0, max(-90.0, p))), r(min(120.0, max(20.0, f))), r(ro))
            for y, p, f, ro in zip(chans["yaw"], chans["pitch"], chans["fov"], chans["roll"])]


def d_fov(fov: float, width: int, height: int) -> float:
    """The diagonal field of view of a flat view `fov` degrees wide (what v360's d_fov expects)."""
    return math.degrees(2 * math.atan(math.tan(math.radians(fov) / 2) * math.hypot(1, height / width)))


def v360_filter(pose: Pose, width: int, height: int, interp: str) -> str:
    """The named v360 filter, starting at `pose`; sendcmd moves it from there."""
    return (f"{TARGET}=e:flat:yaw={pose.yaw:g}:pitch={pose.pitch:g}:roll={pose.roll:g}:"
            f"d_fov={d_fov(pose.fov, width, height):.4f}:w={width}:h={height}:reset_rot=1:interp={interp}")


def sendcmd_script(poses: Sequence[Pose], fps: float, width: int, height: int) -> str:
    """sendcmd lines for frames 1.. (frame 0's pose is in the filter's options); only changed values are sent."""
    lines = []
    for k in range(1, len(poses)):
        prev, cur = poses[k - 1], poses[k]
        cmds = [f"{TARGET} {name} {getattr(cur, name):g}" for name in ("yaw", "pitch", "roll")
                if getattr(cur, name) != getattr(prev, name)]
        if cur.fov != prev.fov:
            cmds.append(f"{TARGET} d_fov {d_fov(cur.fov, width, height):.4f}")
        if cmds:
            lines.append(f"{(k - 0.5) / fps:.6f} {', '.join(cmds)};")
    return "\n".join(lines) + ("\n" if lines else "")


def frame_point(pose: Pose, width: int, height: int, yaw: float, pitch: float) -> tuple[float, float] | None:
    """Where a direction (yaw, pitch) appears in the reframed frame, or None when it is behind the camera."""
    p = angles_to_flat(View(pose.yaw, pose.pitch, pose.fov, width, height), yaw, pitch)
    if p is None or pose.roll == 0:
        return p
    r = math.radians(pose.roll)
    dx, dy = p[0] - width / 2, height / 2 - p[1]  # dy points up
    return width / 2 + dx * math.cos(r) - dy * math.sin(r), height / 2 - (dx * math.sin(r) + dy * math.cos(r))
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_camera.py -q`
Expected: PASS (`12 passed`)

- [ ] **Step 6: Commit**

```bash
git add tests/test_camera.py editz/camera.py
git commit -m "feat: camera paths to per-frame v360 poses and sendcmd scripts"
```

---

### Task 4: Reel timing: speed pieces, frame-exact cuts, beat check

**Files:**
- Create: `editz/timeline.py`
- Test: `tests/test_timeline.py`

- [ ] **Step 1: Decisions**

- A clip's source range splits into pieces: its speed segments (source seconds → frames, rounded half up like Plan 2a's `frame_range`) and 1× pieces between them. Each piece's blend mode is the segment's, or `auto`: `[compose] slow_blend` below 1×, `base_blend` otherwise.
- Each clip becomes `round(duration × fps)` output frames, so every cut lands on an exact frame boundary and the reel's frame count is the sum of its clips'. (Checked with ffmpeg: 25 frames at 1× + 25 at 0.5× from a 25 fps source give exactly 90 frames at 30 fps through `fps`, `framerate` and `minterpolate`.)
- `reel_time` / `source_time` map piecewise linearly inside a clip (placement uses them to find what is on screen).
- `check_beats`: every cut's track time (reel time + the music's start offset) must be within `tolerance_frames` of a beat in Plan 2b's grid. Plan 2b's beats are quantised to librosa's 23 ms hop (0.7 frame at 30 fps), so the default tolerance is 1 frame.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_timeline.py`:

```python
import json

import pytest

from editz.edit import ClipPlan
from editz.timeline import Piece, TimelineError, check_beats, clip_frames, cut_times, reel_timeline

SID = "VID_20261012_101500_007"


def clip(**kw) -> ClipPlan:
    return ClipPlan.model_validate_json(json.dumps({"id": "c1", "source": SID, **kw}))


def test_clip_frames():
    assert clip_frames(clip(in_s=1.0, out_s=3.0), 25.0, 611) == (25, 75)
    assert clip_frames(clip(frames=[10, 30]), 25.0, 611) == (10, 30)
    with pytest.raises(TimelineError, match="past the source"):
        clip_frames(clip(frames=[600, 620]), 25.0, 611)


def test_pieces_fill_gaps_and_pick_blends():
    c = clip(in_s=1.0, out_s=4.0, speed=[{"from_s": 2.0, "to_s": 3.0, "speed": 0.5},
                                         {"from_s": 3.0, "to_s": 3.5, "speed": 2.0, "blend": "mci"}])
    (t,) = reel_timeline([(c, 25.0, 25, 100)], 30, "none", "blend")
    assert t.pieces == (Piece(25, 50, 1.0, "none"), Piece(50, 75, 0.5, "blend"), Piece(75, 88, 2.0, "mci"),
                        Piece(88, 100, 1.0, "none"))  # 3.5 s x 25 = 87.5 rounds half up to frame 88
    # 1 s + 2 s + 0.26 s + 0.48 s = 3.74 s -> 112.2 -> 112 frames at 30 fps
    assert (t.out_frames, t.start_frame) == (112, 0)
    assert t.duration_s == pytest.approx(112 / 30)


def test_segments_outside_a_frames_clip_are_an_error():
    c = clip(frames=[25, 50], speed=[{"from_s": 0.0, "to_s": 1.5, "speed": 0.5}])
    with pytest.raises(TimelineError, match="outside the clip"):
        reel_timeline([(c, 25.0, 25, 50)], 30, "none", "blend")


def test_reel_cuts_and_time_maps():
    a = clip(in_s=0.0, out_s=2.0)
    b = clip(in_s=5.0, out_s=7.0, speed=[{"from_s": 5.0, "to_s": 6.0, "speed": 0.5}]).model_copy(update={"id": "c2"})
    ta, tb = reel_timeline([(a, 25.0, 0, 50), (b, 25.0, 125, 175)], 30, "none", "blend")
    assert (ta.out_frames, tb.start_frame, tb.out_frames) == (60, 60, 90)
    assert cut_times([ta, tb]) == [2.0]
    assert tb.reel_time(5.5) == pytest.approx(3.0)  # 0.5 s at half speed = 1 s after the cut at 2 s
    assert tb.reel_time(6.5) == pytest.approx(4.5)
    assert tb.source_time(3.0) == pytest.approx(5.5) and tb.source_time(4.5) == pytest.approx(6.5)
    assert ta.source_time(-1) == 0.0 and tb.reel_time(99) == pytest.approx(tb.end_s)


def test_check_beats():
    beats = [0.5 * i for i in range(40)]
    ok, report = check_beats([2.0, 4.0], beats, offset_s=1.0, fps=30, tolerance_frames=1.0)
    assert ok and [r.off_frames for r in report] == [0.0, 0.0]
    ok, report = check_beats([2.1], beats, offset_s=1.0, fps=30, tolerance_frames=1.0)
    assert not ok and report[0].beat == 3.0 and report[0].off_frames == pytest.approx(3.0)
    ok, report = check_beats([2.0], [], 0.0, 30, 1.0)
    assert not ok and report[0].beat is None
    assert check_beats([], beats, 0.0, 30, 1.0) == (True, [])
```

- [ ] **Step 3: Run them to verify they fail**

Run: `uv run pytest tests/test_timeline.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.timeline'` (`1 error`).

- [ ] **Step 4: Implement**

Create `editz/timeline.py`:

```python
"""Reel timing: clip frames -> speed pieces -> exact output frame counts, cut times, time maps, beat check.

Each clip becomes a whole number of output frames, round(duration x fps), so every cut lands exactly on a frame
boundary of the reel and the reel's frame count is the sum of its clips'. Inside a clip, source time and reel
time map piecewise linearly through its speed pieces (placement uses this to find what is on screen when).
"""
import math
from dataclasses import dataclass

from editz.edit import ClipPlan
from editz.stitch import StitchError, frame_range


class TimelineError(Exception):
    pass


def frame_of(t: float, fps: float) -> int:
    """Nearest frame index to source time t (round half up, as Plan 2a's frame_range)."""
    return math.floor(t * fps + 0.5)


def clip_frames(clip: ClipPlan, fps: float, frame_count: int) -> tuple[int, int]:
    """The clip's [start, end) source frames."""
    if clip.frames is not None:
        f0, f1 = clip.frames
        if f1 > frame_count:
            raise TimelineError(f"clip {clip.id}: frames {f0}-{f1} run past the source's {frame_count} frames")
        return f0, f1
    try:
        return frame_range(clip.in_s, clip.out_s, fps, frame_count)
    except StitchError as e:
        raise TimelineError(f"clip {clip.id}: {e}") from e


@dataclass(frozen=True)
class Piece:
    start: int  # source frames [start, end)
    end: int
    speed: float
    blend: str  # none | blend | mci

    @property
    def frames(self) -> int:
        return self.end - self.start


@dataclass(frozen=True)
class ClipTiming:
    clip_id: str
    fps: float  # source frame rate
    f0: int
    f1: int
    pieces: tuple[Piece, ...]
    out_fps: int
    out_frames: int
    start_frame: int  # first reel frame of this clip

    @property
    def start_s(self) -> float:
        return self.start_frame / self.out_fps

    @property
    def duration_s(self) -> float:
        return self.out_frames / self.out_fps

    @property
    def end_s(self) -> float:
        return self.start_s + self.duration_s

    def reel_time(self, t_src: float) -> float:
        """Reel seconds at which source time t_src is on screen (clamped to the clip)."""
        acc = 0.0
        for p in self.pieces:
            a, b = p.start / self.fps, p.end / self.fps
            if t_src < b:
                return self.start_s + min(self.duration_s, acc + max(0.0, t_src - a) / p.speed)
            acc += (b - a) / p.speed
        return self.end_s

    def source_time(self, t_reel: float) -> float:
        """Source seconds on screen at reel time t_reel (clamped to the clip)."""
        left = max(0.0, t_reel - self.start_s)
        for p in self.pieces:
            span = p.frames / self.fps / p.speed
            if left < span:
                return p.start / self.fps + left * p.speed
            left -= span
        return self.f1 / self.fps


def _pieces(clip: ClipPlan, fps: float, f0: int, f1: int, base_blend: str, slow_blend: str) -> list[Piece]:
    def blend(speed: float, asked: str) -> str:
        if asked != "auto":
            return asked
        return slow_blend if speed < 1 else base_blend

    pieces, at = [], f0
    for seg in clip.speed:
        a, b = frame_of(seg.from_s, fps), frame_of(seg.to_s, fps)
        if a < f0 or b > f1:
            raise TimelineError(f"clip {clip.id}: speed segment {seg.from_s:g}-{seg.to_s:g}s is outside the clip "
                                f"(frames {f0}-{f1})")
        if a > at:
            pieces.append(Piece(at, a, 1.0, blend(1.0, "auto")))
        if b > a:
            pieces.append(Piece(a, b, seg.speed, blend(seg.speed, seg.blend)))
        at = max(at, b)
    if at < f1:
        pieces.append(Piece(at, f1, 1.0, blend(1.0, "auto")))
    return pieces


def reel_timeline(items: list[tuple[ClipPlan, float, int, int]], out_fps: int, base_blend: str,
                  slow_blend: str) -> list[ClipTiming]:
    """items: (clip, source fps, f0, f1) in reel order."""
    out, start = [], 0
    for clip, fps, f0, f1 in items:
        pieces = _pieces(clip, fps, f0, f1, base_blend, slow_blend)
        exact = sum(p.frames / fps / p.speed for p in pieces)
        n = max(1, math.floor(exact * out_fps + 0.5))
        out.append(ClipTiming(clip.id, fps, f0, f1, tuple(pieces), out_fps, n, start))
        start += n
    return out


def cut_times(timings: list[ClipTiming]) -> list[float]:
    """Reel seconds of every cut (the start of each clip after the first)."""
    return [t.start_s for t in timings[1:]]


@dataclass(frozen=True)
class BeatCut:
    t: float  # reel seconds
    beat: float | None  # nearest beat, track seconds
    off_frames: float  # (cut - beat) in output frames


def check_beats(cuts: list[float], beats: list[float], offset_s: float, fps: int,
                tolerance_frames: float) -> tuple[bool, list[BeatCut]]:
    """Every cut must sit within tolerance_frames of a beat (track time = reel time + the music's start offset)."""
    report = []
    for c in cuts:
        t = c + offset_s
        if not beats:
            report.append(BeatCut(round(c, 4), None, math.inf))
            continue
        b = min(beats, key=lambda x: abs(x - t))
        report.append(BeatCut(round(c, 4), b, round((t - b) * fps, 3)))
    ok = all(abs(r.off_frames) <= tolerance_frames + 1e-6 for r in report)
    return ok, report
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_timeline.py -q`
Expected: PASS (`5 passed`)

- [ ] **Step 6: Commit**

```bash
git add tests/test_timeline.py editz/timeline.py
git commit -m "feat: reel timeline with frame-exact cuts and a beat check"
```

---

### Task 5: Reel folders and clip resolution against the stitched cache

**Files:**
- Create: `editz/reel.py`
- Create: `tests/reelfix.py`
- Test: `tests/test_reel.py`

- [ ] **Step 1: Decisions**

- `reels/<n>/plan.json` and `camera.json` are loaded together: the reel numbers must agree, every clip needs a camera path, and the path's source must be the clip's.
- A clip resolves to the pixels of one Plan 2a `stitched/<key>/` entry (`cached_result()` must accept it). Without a `stitched` key, the one entry of that source covering the frames is used; when several do (stitched with different params) the plan has to say which.
- SDK entries (`kind: "frames"`) are read through `result.json`'s `frame_map`: a clip may sit in any one of an entry's ranges, never across a gap (the error names the missing frames). Imported Studio clips (`kind: "video"`) hold one contiguous range; the clip's offset inside `clip.mp4` is recorded.
- `stamp` = sha256 of the entry's `result.json`, which changes on every re-stitch or re-import, so reframe fingerprints notice new pixels under the same key.
- **Contract check:** when a camera path records `stabilization`, its `flowstate`/`direction_lock` must match the entry's (`job.json` params); otherwise the angles were measured on differently stabilised frames and reframe refuses.
- `tests/reelfix.py` writes stitched entries exactly as Plan 2a leaves them (frames named by source index, `job.json`, `result.json` with `frame_map`; or `clip.mp4` + `kind: "video"`), from Plan 2b's synthetic equirect clips, plus plan/camera JSON as an agent would write it.

- [ ] **Step 2: Create the fixtures**

Create `tests/reelfix.py`:

```python
"""Test fixtures for reels: Plan 2a stitched/<key>/ entries made from synthetic equirect clips, and plan/camera
files written as JSON text (the way agents and humans write them).

frames_entry() writes what `editz stitch-frames` leaves behind: frames/<source index>.jpg, job.json with the
stitch params, and result.json with kind "frames", files and frame_map. video_entry() writes what
`editz import-stitched --job` leaves: clip.mp4 and result.json with kind "video" and the frame range.
"""
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from media import SID, new_project, write_probe

from editz.fsutil import write_json
from editz.project import Project
from editz.stitch import StitchParams

KEY_A = "00000000000000aa"
KEY_B = "00000000000000bb"


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y", *args], check=True)


def dot_clip(path: Path, width: int = 480, fps: int = 10, seconds: float = 4.0) -> Path:
    """A black equirect with one white 6 px dot at yaw 0, pitch 0 (the frame centre), all the way through."""
    h = width // 2
    _ffmpeg("-f", "lavfi", "-i", f"color=c=black:s={width}x{h}:r={fps}:d={seconds:g},"
            f"drawbox=x={width // 2 - 3}:y={h // 2 - 3}:w=6:h=6:c=white:t=fill",
            "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast", "-qp", "0", str(path))
    return path


def project_with_probe(tmp_path: Path, fps: float = 10.0, duration_s: float = 12.0) -> Project:
    project = new_project(tmp_path)
    write_probe(project, fps=fps, duration_s=duration_s)
    return project


def frames_entry(project: Project, key: str, clip: Path, ranges: list[tuple[int, int]], sid: str = SID,
                 params: StitchParams | None = None) -> Path:
    params = params or StitchParams(output_width=480, output_height=240)
    entry = project.root / "stitched" / key
    (entry / "frames").mkdir(parents=True)
    indices = [i for a, b in ranges for i in range(a, b)]
    with tempfile.TemporaryDirectory() as tmp:
        _ffmpeg("-i", str(clip), "-q:v", "2", "-start_number", "0", f"{tmp}/%d.jpg")
        for i in indices:
            shutil.copy(Path(tmp) / f"{i}.jpg", entry / "frames" / f"{i}.jpg")
    write_json(entry / "job.json", {"job": {"source": sid, "frame_ranges": [list(r) for r in ranges],
                                            "params": params.model_dump(mode="json")},
                                    "frames": [list(r) for r in ranges], "key": key})
    write_json(entry / "result.json", {
        "ok": True, "kind": "frames", "key": key, "source": sid, "frame_range": [ranges[0][0], ranges[-1][1]],
        "frame_ranges": [list(r) for r in ranges], "frames": len(indices), "files": [f"{i}.jpg" for i in indices],
        "frame_map": [{"file": f"{i}.jpg", "frame": i} for i in indices], "mapping": "by-name",
        "first": f"{indices[0]}.jpg", "last": f"{indices[-1]}.jpg", "features": {}, "seconds": 1.0})
    return entry


def video_entry(project: Project, key: str, clip: Path, frame_range: tuple[int, int], fps: float,
                sid: str = SID) -> Path:
    """An imported Studio export standing in for source frames [a, b): clip.mp4 holds exactly those frames."""
    entry = project.root / "stitched" / key
    entry.mkdir(parents=True)
    a, b = frame_range
    _ffmpeg("-i", str(clip), "-vf", f"trim=start_frame={a}:end_frame={b},setpts=PTS-STARTPTS",
            "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast", "-qp", "0", str(entry / "clip.mp4"))
    write_json(entry / "result.json", {"ok": True, "imported": True, "kind": "video", "key": key, "source": sid,
                                       "frame_range": [a, b], "file": "clip.mp4",
                                       "video": {"codec": "h264", "width": 480, "height": 240, "fps": fps}})
    return entry


def plan_dict(clips: list[dict], **over) -> dict:
    data = {"reel": 1, "clips": clips, "music": {"track": "click", "start_s": 0.0, "fade_out_s": 0.5}}
    data.update(over)
    return data


def camera_dict(paths: dict[str, list[dict]], sid: str = SID, **over) -> dict:
    return {"reel": 1, "clips": {cid: {"space": "stitched", "source": sid, "keyframes": kfs, "smoothing_s": 0.0,
                                       **over} for cid, kfs in paths.items()}}


def write_reel(project: Project, plan: dict, camera: dict, reel: int = 1) -> Path:
    folder = project.root / "reels" / str(reel)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "plan.json").write_text(json.dumps(plan, indent=2))
    (folder / "camera.json").write_text(json.dumps(camera, indent=2))
    return folder
```

- [ ] **Step 3: Write the failing tests**

Create `tests/test_reel.py`:

```python
import json
from pathlib import Path

import pytest
from media import SID, equirect_clip, needs_ffmpeg
from reelfix import KEY_A, KEY_B, camera_dict, frames_entry, plan_dict, project_with_probe, video_entry, write_reel

from editz.edit import CameraFile
from editz.probe import load_probe
from editz.reel import ReelError, check_stabilization, load_reel, reel_dir, resolve_clip, resolve_reel
from editz.stitch import StitchParams

KF = [{"t": 0.0, "yaw": 0.0, "pitch": 0.0}]


def _write(project, clips, paths=None, **cam):
    write_reel(project, plan_dict(clips), camera_dict(paths or {c["id"]: KF for c in clips}, **cam))
    return load_reel(project, 1)


@needs_ffmpeg
def test_resolve_frames_entry_by_key_and_by_search(tmp_path: Path):
    project = project_with_probe(tmp_path)
    frames_entry(project, KEY_A, equirect_clip(tmp_path / "eq.mp4"), [(10, 30), (50, 60)])
    plan, camera = _write(project, [{"id": "a", "source": SID, "in_s": 1.0, "out_s": 2.0},
                                    {"id": "b", "source": SID, "stitched": KEY_A, "frames": [52, 58]}])
    a, b = resolve_reel(project, plan, camera)
    assert (a.key, a.kind, a.f0, a.f1, a.frames, a.fps) == (KEY_A, "frames", 10, 20, 10, 10.0)
    assert a.files[0].name == "10.jpg" and len(a.files) == 10 and b.files[-1].name == "57.jpg"
    assert a.stabilization == {"by": "mediasdk", "stitch_type": "dynamicstitch", "flowstate": True,
                               "direction_lock": False}
    assert len(a.stamp) == 16


@needs_ffmpeg
def test_gaps_ambiguity_and_missing_entries(tmp_path: Path):
    project = project_with_probe(tmp_path)
    clip = equirect_clip(tmp_path / "eq.mp4")
    frames_entry(project, KEY_A, clip, [(10, 30), (50, 60)])
    probe = load_probe(project)
    plan, _ = _write(project, [{"id": "a", "source": SID, "stitched": KEY_A, "frames": [25, 55]}])
    with pytest.raises(ReelError, match="lacks source frames 30-49"):
        resolve_clip(project, plan.clips[0], probe)
    plan, _ = _write(project, [{"id": "a", "source": SID, "in_s": 7.0, "out_s": 8.0}])
    with pytest.raises(ReelError, match="no stitched entry of .* covers frames 70-80"):
        resolve_clip(project, plan.clips[0], probe)
    frames_entry(project, KEY_B, clip, [(10, 20)], params=StitchParams(output_width=480, output_height=240,
                                                                       stitch_type="template"))
    plan, _ = _write(project, [{"id": "a", "source": SID, "in_s": 1.0, "out_s": 1.5}])
    with pytest.raises(ReelError, match=f"several stitched entries .*{KEY_A}, {KEY_B}"):
        resolve_clip(project, plan.clips[0], probe)


@needs_ffmpeg
def test_resolve_imported_clip(tmp_path: Path):
    project = project_with_probe(tmp_path)
    video_entry(project, KEY_A, equirect_clip(tmp_path / "eq.mp4"), (20, 60), 10.0)
    plan, camera = _write(project, [{"id": "a", "source": SID, "in_s": 3.0, "out_s": 4.0}])
    (a,) = resolve_reel(project, plan, camera)
    assert (a.kind, a.video.name, a.video_offset, a.frames) == ("video", "clip.mp4", 10, 10)
    assert a.stabilization["by"] == "import-stitched"
    plan, _ = _write(project, [{"id": "a", "source": SID, "stitched": KEY_A, "in_s": 5.5, "out_s": 6.5}])
    with pytest.raises(ReelError, match="covers frames 20-60, not 55-65"):
        resolve_clip(project, plan.clips[0], load_probe(project))


def test_load_reel_checks_the_pair(tmp_path: Path):
    project = project_with_probe(tmp_path)
    with pytest.raises(ReelError, match="no plan"):
        load_reel(project, 1)
    write_reel(project, plan_dict([{"id": "a", "source": SID, "in_s": 0.0, "out_s": 1.0}]), camera_dict({}))
    with pytest.raises(ReelError, match="no camera path for clip a"):
        load_reel(project, 1)
    write_reel(project, plan_dict([{"id": "a", "source": SID, "in_s": 0.0, "out_s": 1.0}]),
               camera_dict({"a": KF}, sid="VID_20261012_101500_008"))
    with pytest.raises(ReelError, match="is for source VID_20261012_101500_008"):
        load_reel(project, 1)
    write_reel(project, plan_dict([{"id": "a", "source": SID, "in_s": 0.0, "out_s": 1.0}], reel=2),
               camera_dict({"a": KF}))
    with pytest.raises(ReelError, match="says reel 2"):
        load_reel(project, 1)
    with pytest.raises(ReelError, match="reel numbers start at 1"):
        reel_dir(project, 0)


@needs_ffmpeg
def test_stabilization_must_match(tmp_path: Path):
    project = project_with_probe(tmp_path)
    frames_entry(project, KEY_A, equirect_clip(tmp_path / "eq.mp4"), [(10, 30)])
    plan, camera = _write(project, [{"id": "a", "source": SID, "in_s": 1.0, "out_s": 2.0}],
                          stabilization={"by": "mediasdk", "flowstate": False})
    inp = resolve_clip(project, plan.clips[0], load_probe(project))
    with pytest.raises(ReelError, match="flowstate=False .* flowstate=True"):
        check_stabilization("a", camera.clips["a"], inp)
    with pytest.raises(ReelError, match="flowstate=False"):
        resolve_reel(project, plan, camera)
    ok = camera.model_dump(mode="json")
    ok["clips"]["a"]["stabilization"] = {"by": "mediasdk", "flowstate": True, "note": "low-res preview"}
    check_stabilization("a", CameraFile.model_validate_json(json.dumps(ok)).clips["a"], inp)
```

- [ ] **Step 4: Run them to verify they fail**

Run: `uv run pytest tests/test_reel.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.reel'` (`1 error`).

- [ ] **Step 5: Implement**

Create `editz/reel.py`:

```python
"""A reel's folder and inputs: reels/<n>/plan.json + camera.json, and each clip resolved to stitched pixels.

A clip names its source and its range (in/out seconds or [start, end) frames) and, optionally, the
stitched/<key>/ entry holding the frames. Without a key the one entry of that source covering the range is
used; when several do (e.g. stitched with different params) the plan must say which. SDK entries (kind
"frames") are read through result.json's frame_map, so a clip may sit in any one of an entry's ranges but not
across a gap; imported Studio clips (kind "video") hold one contiguous range.
"""
import hashlib
from dataclasses import dataclass
from pathlib import Path

from editz.edit import CameraFile, CameraPath, ClipPlan, EditError, ReelPlan, load_camera, load_plan
from editz.fsutil import read_json
from editz.probe import ProbeFile, load_probe
from editz.project import Project, ProjectError, source_dir
from editz.stitch import StitchError, cached_result, require_probe
from editz.timeline import TimelineError, clip_frames


class ReelError(Exception):
    pass


def reel_dir(project: Project, reel: int) -> Path:
    if reel < 1:
        raise ReelError(f"reel numbers start at 1 (got {reel})")
    return project.root / "reels" / str(reel)


def plan_path(project: Project, reel: int) -> Path:
    return reel_dir(project, reel) / "plan.json"


def camera_path(project: Project, reel: int) -> Path:
    return reel_dir(project, reel) / "camera.json"


def load_reel(project: Project, reel: int) -> tuple[ReelPlan, CameraFile]:
    """plan.json and camera.json of a reel, checked against each other."""
    pp, cp = plan_path(project, reel), camera_path(project, reel)
    if not pp.is_file():
        raise ReelError(f"no plan for reel {reel}: {pp} (Plan 3's Director writes it; see `editz schema plan`)")
    if not cp.is_file():
        raise ReelError(f"no camera file for reel {reel}: {cp} (see `editz schema camera`)")
    try:
        plan, camera = load_plan(pp), load_camera(cp)
    except EditError as e:
        raise ReelError(str(e)) from e
    if plan.reel != reel or camera.reel != reel:
        raise ReelError(f"{pp} says reel {plan.reel} and {cp} says reel {camera.reel}, but this is reel {reel}")
    for clip in plan.clips:
        path = camera.clips.get(clip.id)
        if path is None:
            raise ReelError(f"no camera path for clip {clip.id} in {cp}")
        if path.source != clip.source:
            raise ReelError(f"camera path for clip {clip.id} is for source {path.source}, the clip is {clip.source}")
    return plan, camera


@dataclass(frozen=True)
class ClipInput:
    """The stitched pixels of one clip: frames [f0, f1) of its source, from stitched/<key>/."""

    clip: ClipPlan
    key: str
    kind: str  # "frames" (SDK image sequence) or "video" (imported clip.mp4)
    fps: float  # source frame rate
    f0: int
    f1: int
    files: tuple[Path, ...]  # kind "frames": one image per source frame f0..f1-1
    video: Path | None  # kind "video": the clip file
    video_offset: int  # kind "video": index of frame f0 inside the clip file
    stabilization: dict  # how the pixels were stabilised (compared with the camera path's)
    stamp: str  # content stamp of the entry's result.json (changes on every re-stitch / re-import)

    @property
    def frames(self) -> int:
        return self.f1 - self.f0


def _covers(result: dict, f0: int, f1: int) -> bool:
    if (result.get("kind") or ("video" if result.get("imported") else "frames")) == "video":
        a, b = result["frame_range"]
        return a <= f0 and f1 <= b
    have = {m["frame"] for m in result.get("frame_map") or []}
    return all(f in have for f in range(f0, f1))


def _find_entry(project: Project, sid: str, f0: int, f1: int) -> str:
    keys = []
    if project.stitched_dir.is_dir():
        for d in sorted(project.stitched_dir.iterdir()):
            if d.name.startswith(".") or d.name == "imported" or not d.is_dir():
                continue
            try:
                result = cached_result(project, d.name)
            except ProjectError:
                continue
            if result and result.get("source") == sid and _covers(result, f0, f1):
                keys.append(d.name)
    if not keys:
        raise ReelError(f"no stitched entry of {sid} covers frames {f0}-{f1}; run `editz stitch-frames` "
                        "(or `editz import-stitched --job`)")
    if len(keys) > 1:
        raise ReelError(f"several stitched entries of {sid} cover frames {f0}-{f1} ({', '.join(keys)}); "
                        "set the clip's `stitched` key")
    return keys[0]


def _ranges(frames: list[int]) -> str:
    out, start = [], frames[0]
    for a, b in zip(frames, frames[1:] + [None]):
        if b != a + 1:
            out.append(f"{start}-{a}" if a != start else f"{a}")
            start = b
    return ", ".join(out)


def resolve_clip(project: Project, clip: ClipPlan, probe: ProbeFile) -> ClipInput:
    try:
        sp = require_probe(probe, project.source(clip.source))
        f0, f1 = clip_frames(clip, sp.fps, sp.frame_count)
    except (StitchError, ProjectError, TimelineError) as e:
        raise ReelError(f"clip {clip.id}: {e}") from e
    key = clip.stitched or _find_entry(project, clip.source, f0, f1)
    result = cached_result(project, key)
    if result is None:
        raise ReelError(f"clip {clip.id}: stitched/{key} is missing or incomplete; re-run `editz stitch-frames`")
    if result.get("source") != clip.source:
        raise ReelError(f"clip {clip.id}: stitched/{key} is of {result.get('source')}, not {clip.source}")
    entry = source_dir(project.root, "stitched", key)
    stamp = hashlib.sha256((entry / "result.json").read_bytes()).hexdigest()[:16]
    params = read_json(entry / "job.json")["job"].get("params", {}) if (entry / "job.json").is_file() else {}
    common = {"clip": clip, "key": key, "fps": sp.fps, "f0": f0, "f1": f1, "stamp": stamp}
    if (result.get("kind") or ("video" if result.get("imported") else "frames")) == "video":
        a, b = result["frame_range"]
        if not (a <= f0 and f1 <= b):
            raise ReelError(f"clip {clip.id}: stitched/{key} covers frames {a}-{b}, not {f0}-{f1}")
        return ClipInput(**common, kind="video", files=(), video=entry / result["file"], video_offset=f0 - a,
                         stabilization={"by": "import-stitched", "flowstate": params.get("flowstate")})
    by_frame = {m["frame"]: m["file"] for m in result.get("frame_map") or []}
    missing = [f for f in range(f0, f1) if f not in by_frame]
    if missing:
        raise ReelError(f"clip {clip.id}: stitched/{key} lacks source frames {_ranges(missing)} "
                        "(a clip must sit inside one of the entry's ranges)")
    files = tuple(entry / "frames" / by_frame[f] for f in range(f0, f1))
    return ClipInput(**common, kind="frames", files=files, video=None, video_offset=0,
                     stabilization={"by": "mediasdk", "stitch_type": params.get("stitch_type"),
                                    "flowstate": params.get("flowstate"),
                                    "direction_lock": params.get("direction_lock")})


def resolve_reel(project: Project, plan: ReelPlan, camera: CameraFile) -> list[ClipInput]:
    probe = load_probe(project)
    inputs = [resolve_clip(project, c, probe) for c in plan.clips]
    for inp in inputs:
        check_stabilization(inp.clip.id, camera.clips[inp.clip.id], inp)
    return inputs


def check_stabilization(clip_id: str, path: CameraPath, inp: ClipInput) -> None:
    """Angles measured with one stabilisation don't fit pixels made with another (Plan 2b's contract)."""
    if not path.stabilization:
        return
    for name in ("flowstate", "direction_lock"):
        want, have = path.stabilization.get(name), inp.stabilization.get(name)
        if want is not None and have is not None and want != have:
            raise ReelError(f"camera path for clip {clip_id} was measured with {name}={want} but stitched/{inp.key} "
                            f"has {name}={have}: the angles don't carry over; track the stitched range again")
```

- [ ] **Step 6: Run the tests**

Run: `uv run pytest tests/test_reel.py -q`
Expected: PASS (`5 passed`)

- [ ] **Step 7: Commit**

```bash
git add tests/reelfix.py tests/test_reel.py editz/reel.py
git commit -m "feat: reel folders and clip resolution against the stitched cache"
```

---

### Task 6: `reframe`: frame-accurate 9:16 clips

**Files:**
- Create: `editz/mediainfo.py`
- Create: `editz/reframe.py`
- Test: `tests/test_reframe.py`

- [ ] **Step 1: Decisions**

- One ffmpeg run per clip. SDK frames are fed as numbered symlinks to the image2 demuxer at exactly the source rate (Plan 2b found the concat demuxer jitters image durations); an imported clip is trimmed by frame number and its timestamps rewritten to N/fps, so sendcmd's times mean the same in both cases.
- Filter chain: `sendcmd` → `v360@cam=e:flat:…:reset_rot=1` (first pose in the options) → `scale=out_range=tv` → `format=yuv420p` → H.264 (`crf 12`, an intermediate). Checked: JPEG frames decode as full-range `yuvj444p` and `format=yuv420p` alone keeps full range, so the range conversion is explicit.
- The output frame count must equal the input frame count (`ffprobe -count_packets`), else the stage fails and the live generation stays.
- Outputs are a Plan 2b generation: `reels/<n>/reframe/current.json` → `gen-<k>/{<clip>.mp4, <clip>.cmd, meta.json}`. A clip whose fingerprint (entry stamp, frames, camera path, `[reframe]`) is unchanged is hard-linked from the live generation; when nothing changed no generation is made at all.
- **Golden test:** a white dot fixed at yaw 0 is filmed by a camera panning 2.1° per frame. Every output frame's dot must sit within 1.5 px of where `frame_point` puts it for that frame's pose. A one-frame slip is 7–8 px; timing the commands half a frame late (k + 0.5) makes both accuracy tests fail, which was checked.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_reframe.py`:

```python
import json
import subprocess
from pathlib import Path

import numpy as np
import pytest
from media import SID, needs_ffmpeg
from reelfix import KEY_A, camera_dict, dot_clip, frames_entry, plan_dict, project_with_probe, video_entry, write_reel

from editz import generations
from editz.camera import Pose, frame_point, poses_for
from editz.config import Config, ReframeConfig
from editz.edit import CameraPath
from editz.raster import run_bytes
from editz.reel import ClipInput
from editz.reframe import ReframeError, frame_times, load_reframed, reframe_cmd, run_reframe

CFG = Config(reframe=ReframeConfig(width=216, height=384, interp="line", preset="ultrafast"))
PAN = [{"t": 0.5, "yaw": -20.0, "pitch": 0.0, "fov": 60.0, "ease": "linear"},
       {"t": 2.4, "yaw": 20.0, "pitch": 0.0, "fov": 60.0}]


def _inp(kind: str) -> ClipInput:
    from editz.edit import ClipPlan
    clip = ClipPlan.model_validate_json(json.dumps({"id": "a", "source": SID, "frames": [5, 25]}))
    files = tuple(Path(f"/s/frames/{i}.jpg") for i in range(5, 25))
    return ClipInput(clip, KEY_A, kind, 10.0, 5, 25, files if kind == "frames" else (),
                     Path("/s/clip.mp4") if kind == "video" else None, 3, {}, "0" * 16)


def test_reframe_cmd_shapes():
    pose = Pose(-20, 0, 60, 0)
    cmd = reframe_cmd(_inp("frames"), pose, CFG.reframe, Path("/o/a.mp4"), Path("/t/camera.cmd"), Path("/t/frames"))
    assert cmd[cmd.index("-framerate") + 1] == "10" and cmd[cmd.index("-i") + 1] == "/t/frames/%06d.jpg"
    vf = cmd[cmd.index("-vf") + 1]
    assert vf.startswith("sendcmd=f=/t/camera.cmd,v360@cam=e:flat:yaw=-20:pitch=0:roll=0:")
    assert vf.endswith(":w=216:h=384:reset_rot=1:interp=line,scale=out_range=tv,format=yuv420p")
    assert cmd[cmd.index("-frames:v") + 1] == "20" and "-an" in cmd
    cmd = reframe_cmd(_inp("video"), pose, CFG.reframe, Path("/o/a.mp4"), None, None)
    vf = cmd[cmd.index("-vf") + 1]
    assert vf.startswith("trim=start_frame=3:end_frame=23,setpts=N/(10*TB),v360@cam=") and "sendcmd" not in vf


def _dot_x(path: Path, w: int, h: int) -> list[float]:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vf", "format=gray", "-f", "rawvideo", "-"],
                         capture_output=True, check=True).stdout
    xs = []
    for f in np.frombuffer(raw, np.uint8).reshape(-1, h, w).astype(float):
        yy, xx = np.nonzero(f > 100)
        wts = f[yy, xx]
        xs.append(float((xx * wts).sum() / wts.sum() + 0.5) if len(xx) else float("nan"))
    return xs


def _check_frame_accuracy(project, clip_entry_kind: str):
    plan, camera = json.loads(json.dumps(plan_dict([{"id": "a", "source": SID, "stitched": KEY_A,
                                                     "frames": [5, 25]}]))), camera_dict({"a": PAN})
    write_reel(project, plan, camera)
    (r,) = run_reframe(project, 1, CFG)
    assert (r.frames, r.reused, r.commands) == (20, False, 19)
    path = CameraPath.model_validate_json(json.dumps(camera["clips"]["a"]))
    poses = poses_for(path, [(5 + k) / 10 for k in range(20)], 10.0)
    expected = [frame_point(p, 216, 384, 0.0, 0.0)[0] for p in poses]
    got = _dot_x(r.file, 216, 384)
    assert len(got) == 20
    # a one-frame slip would be ~7.6 px off (the camera turns 2.1 degrees a frame at 3.6 px/degree)
    assert got == pytest.approx(expected, abs=1.5)


@needs_ffmpeg
def test_reframe_is_frame_accurate_on_sdk_frames(tmp_path: Path):
    project = project_with_probe(tmp_path, fps=10.0, duration_s=4.0)
    frames_entry(project, KEY_A, dot_clip(tmp_path / "dot.mp4"), [(0, 40)])
    _check_frame_accuracy(project, "frames")


@needs_ffmpeg
def test_reframe_is_frame_accurate_on_an_imported_clip(tmp_path: Path):
    project = project_with_probe(tmp_path, fps=10.0, duration_s=4.0)
    video_entry(project, KEY_A, dot_clip(tmp_path / "dot.mp4"), (2, 30), 10.0)
    _check_frame_accuracy(project, "video")


@needs_ffmpeg
def test_reframe_reuses_unchanged_clips(tmp_path: Path):
    project = project_with_probe(tmp_path, fps=10.0, duration_s=4.0)
    frames_entry(project, KEY_A, dot_clip(tmp_path / "dot.mp4"), [(0, 40)])
    clips = [{"id": "a", "source": SID, "frames": [0, 10]}, {"id": "b", "source": SID, "frames": [20, 30]}]
    write_reel(project, plan_dict(clips), camera_dict({"a": PAN, "b": PAN}))
    calls = []

    def run(cmd, timeout, stdin=None):
        calls.append(cmd[0])
        return run_bytes(cmd, timeout, stdin)

    first = run_reframe(project, 1, CFG, run=run)
    assert [r.reused for r in first] == [False, False]
    gen1 = generations.current(project.root / "reels" / "1" / "reframe")
    calls.clear()
    again = run_reframe(project, 1, CFG, run=run)
    assert [r.reused for r in again] == [True, True] and calls == []  # nothing rendered, no new generation
    assert generations.current(project.root / "reels" / "1" / "reframe") == gen1
    write_reel(project, plan_dict(clips), camera_dict({"a": PAN, "b": [{"t": 2.0, "yaw": 90.0, "pitch": 0.0}]}))
    third = run_reframe(project, 1, CFG, run=run)
    assert [r.reused for r in third] == [True, False] and calls.count("ffmpeg") == 1
    gen, meta = load_reframed(project, 1)
    assert gen.name == "gen-2" and sorted(meta["clips"]) == ["a", "b"] and meta["clips"]["b"]["commands"] == 0
    assert (gen / "a.mp4").stat().st_ino == third[0].file.stat().st_ino


@needs_ffmpeg
def test_failed_reframe_keeps_the_live_generation(tmp_path: Path):
    project = project_with_probe(tmp_path, fps=10.0, duration_s=4.0)
    frames_entry(project, KEY_A, dot_clip(tmp_path / "dot.mp4"), [(0, 40)])
    write_reel(project, plan_dict([{"id": "a", "source": SID, "frames": [0, 10]}]), camera_dict({"a": PAN}))
    run_reframe(project, 1, CFG)
    with pytest.raises(ReframeError, match="9 frames out for 10 in"):
        run_reframe(project, 1, CFG, force=True, count=lambda p: 9)
    gen, meta = load_reframed(project, 1)
    assert gen.name == "gen-1" and not (gen.parent / "gen-2").exists()


def test_load_reframed_needs_a_run(tmp_path: Path):
    project = project_with_probe(tmp_path)
    with pytest.raises(ReframeError, match="editz reframe trip --reel 1"):
        load_reframed(project, 1)


def test_frame_times():
    assert frame_times(_inp("frames"))[:3] == [0.5, 0.6, 0.7]
```

- [ ] **Step 3: Run them to verify they fail**

Run: `uv run pytest tests/test_reframe.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.reframe'` (`1 error`).

- [ ] **Step 4: Implement**

Create `editz/mediainfo.py`:

```python
"""What ffprobe says about an output file: frame counts and stream details (host side)."""
import json
from pathlib import Path

from editz.raster import BytesRunner, run_bytes


class MediaError(Exception):
    pass


def ffprobe_json(path: Path, run: BytesRunner = run_bytes, *extra: str) -> dict:
    code, out, err = run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams",
                          *extra, str(path)], 120, None)
    if code != 0:
        raise MediaError(f"ffprobe failed on {path}: {err.strip() or f'exit {code}'}")
    return json.loads(out or b"{}")


def count_frames(path: Path, run: BytesRunner = run_bytes) -> int:
    """Video packets in the first video stream (one per frame for H.264 in MP4), counted without decoding."""
    code, out, err = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries",
                          "stream=nb_read_packets", "-of", "csv=p=0", str(path)], 120, None)
    text = (out or b"").decode().strip().rstrip(",")
    if code != 0 or not text.isdigit():
        raise MediaError(f"cannot count the frames of {path}: {err.strip() or text or f'exit {code}'}")
    return int(text)
```

Create `editz/reframe.py`:

```python
"""editz reframe: each clip's stitched equirect frames -> a 9:16 flat clip, steered frame by frame.

One ffmpeg run per clip: the stitched frames (numbered symlinks to the JPGs, read by the image2 demuxer at
exactly the source frame rate; or the imported clip.mp4, trimmed by frame number) -> sendcmd -> v360 (flat,
reset_rot=1) -> limited-range yuv420p -> H.264. The camera path becomes one pose per source frame
(editz.camera), the first in v360's options and the rest as sendcmd commands timed half a frame early, so
frame k of the output always shows pose k. Output frame count == input frame count (checked).

Outputs are published as a generation: reels/<n>/reframe/current.json -> gen-<k>/{<clip>.mp4, <clip>.cmd,
meta.json}. A clip whose fingerprint (stitched entry stamp, frames, camera path, [reframe] settings) is unchanged
is hard-linked from the live generation instead of being rendered again.
"""
import hashlib
import json
import os
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from editz import generations
from editz.camera import poses_for, sendcmd_script, v360_filter
from editz.config import Config, ReframeConfig
from editz.edit import CameraPath
from editz.fsutil import read_json, write_json
from editz.mediainfo import MediaError, count_frames
from editz.project import Project
from editz.raster import BytesRunner, RasterError, chain, ffmpeg_argv, filter_path, render_to, run_bytes
from editz.reel import ClipInput, load_reel, reel_dir, resolve_reel

REFRAME_VERSION = 1
TIMEOUT = 6 * 3600


class ReframeError(Exception):
    pass


@dataclass(frozen=True)
class ReframedClip:
    id: str
    file: Path
    frames: int
    fps: float
    fingerprint: str
    commands: int  # sendcmd lines (0 = a fixed view)
    reused: bool


def frame_times(inp: ClipInput) -> list[float]:
    """Source seconds of each frame of the clip."""
    return [(inp.f0 + k) / inp.fps for k in range(inp.frames)]


def fingerprint(inp: ClipInput, path: CameraPath, cfg: ReframeConfig) -> str:
    payload = {"v": REFRAME_VERSION, "key": inp.key, "stamp": inp.stamp, "frames": [inp.f0, inp.f1],
               "path": path.model_dump(mode="json"), "cfg": cfg.model_dump(mode="json")}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]


def reframe_cmd(inp: ClipInput, first_pose, cfg: ReframeConfig, out: Path, script: Path | None,
                links: Path | None) -> list[str]:
    if inp.kind == "video":
        source = ["-i", str(inp.video)]
        pre = [f"trim=start_frame={inp.video_offset}:end_frame={inp.video_offset + inp.frames}",
               f"setpts=N/({inp.fps:g}*TB)"]
    else:
        ext = inp.files[0].suffix.lower()
        source = ["-framerate", f"{inp.fps:g}", "-i", str(links / f"%06d{ext}")]
        pre = []
    vf = chain(*pre, f"sendcmd=f={filter_path(script)}" if script else "",
               v360_filter(first_pose, cfg.width, cfg.height, cfg.interp), "scale=out_range=tv", "format=yuv420p")
    return ffmpeg_argv(*source, "-vf", vf, "-frames:v", str(inp.frames), "-an", "-c:v", "libx264",
                       "-preset", cfg.preset, "-crf", str(cfg.crf), "-pix_fmt", "yuv420p", "-color_range", "tv",
                       "-f", "mp4", str(out))


def render_clip(inp: ClipInput, path: CameraPath, cfg: ReframeConfig, out: Path, run: BytesRunner = run_bytes,
                count: Callable[[Path], int] | None = None) -> int:
    """Render one clip to `out` (atomically); returns the number of sendcmd lines."""
    poses = poses_for(path, frame_times(inp), inp.fps)
    script_text = sendcmd_script(poses, inp.fps, cfg.width, cfg.height)
    with tempfile.TemporaryDirectory(prefix="editz-reframe-") as tmp:
        script = None
        if script_text:
            script = Path(tmp) / "camera.cmd"
            script.write_text(script_text)
        links = None
        if inp.kind == "frames":
            links = Path(tmp) / "frames"
            links.mkdir()
            ext = inp.files[0].suffix.lower()
            for k, f in enumerate(inp.files):  # numbered links: image2 reads them at exactly the source rate
                os.symlink(f.resolve(), links / f"{k:06d}{ext}")
        try:
            render_to(out, lambda t: reframe_cmd(inp, poses[0], cfg, t, script, links), run, timeout=TIMEOUT)
        except RasterError as e:
            raise ReframeError(f"reframe of clip {inp.clip.id} failed: {e}") from e
    out.with_suffix(".cmd").write_text(script_text)
    try:
        n = (count or (lambda p: count_frames(p, run)))(out)
    except MediaError as e:
        raise ReframeError(str(e)) from e
    if n != inp.frames:
        raise ReframeError(f"reframe of clip {inp.clip.id}: {n} frames out for {inp.frames} in")
    return len(script_text.splitlines())


def reframe_base(project: Project, reel: int) -> Path:
    return reel_dir(project, reel) / "reframe"


def load_reframed(project: Project, reel: int) -> tuple[Path, dict]:
    """(live generation folder, its meta.json)."""
    gen = generations.current(reframe_base(project, reel))
    if gen is None or not (gen / "meta.json").is_file():
        raise ReframeError(f"reel {reel} has no reframed clips; run `editz reframe {project.name} --reel {reel}`")
    return gen, read_json(gen / "meta.json")


def _link(src: Path, dst: Path) -> None:
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def run_reframe(project: Project, reel: int, cfg: Config, force: bool = False, run: BytesRunner = run_bytes,
                count: Callable[[Path], int] | None = None) -> list[ReframedClip]:
    plan, camera = load_reel(project, reel)
    inputs = resolve_reel(project, plan, camera)
    base = reframe_base(project, reel)
    live = generations.current(base)
    old = read_json(live / "meta.json")["clips"] if live and (live / "meta.json").is_file() else {}
    prints = {i.clip.id: fingerprint(i, camera.clips[i.clip.id], cfg.reframe) for i in inputs}

    def reusable(cid: str) -> bool:
        o = old.get(cid)
        return not force and o is not None and o["fingerprint"] == prints[cid] and (live / o["file"]).is_file()

    if old and set(old) == set(prints) and all(reusable(c) for c in prints):
        return [ReframedClip(c, live / old[c]["file"], old[c]["frames"], old[c]["fps"], prints[c],
                             old[c]["commands"], True) for c in prints]
    gen = generations.new(base)
    try:
        done, meta = [], {}
        for inp in inputs:
            cid = inp.clip.id
            out = gen / f"{cid}.mp4"
            if reusable(cid):
                _link(live / old[cid]["file"], out)
                _link(live / f"{cid}.cmd", out.with_suffix(".cmd"))
                commands, reused = old[cid]["commands"], True
            else:
                commands, reused = render_clip(inp, camera.clips[cid], cfg.reframe, out, run, count), False
            meta[cid] = {"file": out.name, "frames": inp.frames, "fps": inp.fps, "fingerprint": prints[cid],
                         "key": inp.key, "frame_range": [inp.f0, inp.f1], "commands": commands}
            done.append(ReframedClip(cid, out, inp.frames, inp.fps, prints[cid], commands, reused))
        write_json(gen / "meta.json", {"version": REFRAME_VERSION, "reel": reel, "width": cfg.reframe.width,
                                       "height": cfg.reframe.height, "clips": meta})
        generations.commit(base, gen)
    except BaseException:
        generations.discard(gen)
        raise
    return done
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_reframe.py -q`
Expected: PASS (`7 passed`)

- [ ] **Step 6: Commit**

```bash
git add tests/test_reframe.py editz/mediainfo.py editz/reframe.py
git commit -m "feat: editz reframe core: frame-accurate sendcmd-driven v360 clips"
```

---

### Task 7: The music bed: trim, fades, ducks, two-pass loudnorm

**Files:**
- Create: `editz/audio.py`
- Test: `tests/test_audio.py`

- [ ] **Step 1: Decisions**

- The bed is `atrim` from the plan's start offset, padded with `apad` to exactly the reel's duration (a short track ends in silence, reported by compose), faded, and ducked with `volume` expressions that ramp over 0.2 s (checked: −12 dB in the ducked span, no clicks from on/off switching).
- Loudness is **two-pass loudnorm**: pass 1 measures the bed exactly as it will play (after trim, fades and ducks); pass 2 applies the measurement with `linear=true`, and the target LRA is raised to the bed's own range so loudnorm never compresses only to meet an LRA. When a linear gain would break the true-peak ceiling, loudnorm switches to dynamic mode by itself; the report records which (`normalization`).
- Measured on the click track (peaky by design: 0.63 dBTP): −14.0 LUFS from the loud part, −14.3 LUFS from the quiet part (+19 dB), both in dynamic mode. Results are re-measured with `ebur128` and must be within ±1 LU.
- loudnorm and ebur128 print at info level: with `-loglevel error` the JSON is gone (checked), so these commands don't pass it.
- `renormalise()` re-targets a finished file's audio (export, when a platform's target differs from the draft's).

- [ ] **Step 2: Write the failing tests**

Create `tests/test_audio.py`:

```python
import json
import subprocess
from pathlib import Path

import numpy as np
import pytest
from media import click_track, needs_ffmpeg

from editz.audio import AudioError, bed_filter, duck_filter, loudness, render_bed, renormalise
from editz.edit import MusicCue


def music(**kw) -> MusicCue:
    return MusicCue.model_validate_json(json.dumps({"track": "click", **kw}))


def test_bed_filter():
    f = bed_filter(music(start_s=4.0, fade_in_s=0.5, fade_out_s=1.0, duck=[{"start_s": 2.0, "end_s": 3.0}]), 6.0)
    assert f.split(",")[:5] == ["atrim=start=4:duration=6", "asetpts=PTS-STARTPTS", "apad=whole_dur=6",
                                "afade=t=in:st=0:d=0.5", "afade=t=out:st=5:d=1"]
    assert f.endswith(duck_filter(2.0, 3.0, -12.0))
    assert duck_filter(2.0, 3.0, -12.0) == "volume='1-0.748811*clip(min((t-1.8)/0.2,(3.2-t)/0.2),0,1)':eval=frame"
    assert bed_filter(music(fade_out_s=0.0), 2.0) == "atrim=start=0:duration=2,asetpts=PTS-STARTPTS,apad=whole_dur=2"


def _rms_db(path: Path, t0: float, t1: float) -> float:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", "48000", "-f", "f32le", "-"],
                         capture_output=True, check=True).stdout
    a = np.frombuffer(raw, np.float32)[int(t0 * 48000):int(t1 * 48000)]
    return 20 * np.log10(np.sqrt(np.mean(a.astype(float) ** 2)) + 1e-12)


@needs_ffmpeg
def test_bed_hits_the_target_loudness(tmp_path: Path):
    track = click_track(tmp_path / "click.mp3", bpm=120, seconds=16)
    report = render_bed(track, music(start_s=9.0, fade_out_s=0.5), 6.0, tmp_path / "bed.m4a", -14.0, -1.0, 192)
    assert report["normalization"] in ("linear", "dynamic") and report["input_lufs"] < -10
    measured = loudness(tmp_path / "bed.m4a")
    assert measured["lufs"] == pytest.approx(-14.0, abs=1.0) and measured["true_peak"] <= -0.5
    info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams",
                                      str(tmp_path / "bed.m4a")], capture_output=True, check=True).stdout)
    (s,) = info["streams"]
    assert (s["codec_name"], s["sample_rate"], s["channels"]) == ("aac", "48000", 2)
    assert float(s["duration"]) == pytest.approx(6.0, abs=0.05)


@needs_ffmpeg
def test_duck_and_padding(tmp_path: Path):
    track = click_track(tmp_path / "click.mp3", bpm=120, seconds=16)
    out = tmp_path / "bed.m4a"
    render_bed(track, music(start_s=9.0, fade_out_s=0.0, duck=[{"start_s": 2.0, "end_s": 4.0, "gain_db": -12.0}]),
               6.0, out, -14.0, -1.0, 192)
    assert _rms_db(out, 2.5, 3.5) == pytest.approx(_rms_db(out, 0.5, 1.5) - 12, abs=1.5)
    late = tmp_path / "late.m4a"
    render_bed(track, music(start_s=13.0, fade_out_s=0.0), 6.0, late, -14.0, -1.0, 192)  # 3 s of track, 3 s pad
    assert _rms_db(late, 4.0, 5.5) < -80


@needs_ffmpeg
def test_silent_or_missing_music(tmp_path: Path):
    silent = tmp_path / "silent.m4a"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", "3",
                    "-c:a", "aac", str(silent)], check=True)
    with pytest.raises(AudioError, match="silent"):
        render_bed(silent, music(), 2.0, tmp_path / "x.m4a", -14.0, -1.0, 192)
    with pytest.raises(AudioError, match="not found"):
        render_bed(tmp_path / "nope.mp3", music(), 2.0, tmp_path / "x.m4a", -14.0, -1.0, 192)
    assert not (tmp_path / "x.m4a").exists()


@needs_ffmpeg
def test_renormalise_to_another_target(tmp_path: Path):
    track = click_track(tmp_path / "click.mp3", bpm=120, seconds=16)
    bed = tmp_path / "bed.m4a"
    render_bed(track, music(start_s=9.0), 6.0, bed, -14.0, -1.0, 192)
    quieter = tmp_path / "q.m4a"
    renormalise(bed, quieter, -18.0, -1.0, 128)
    assert loudness(quieter)["lufs"] == pytest.approx(-18.0, abs=1.0)
```

- [ ] **Step 3: Run them to verify they fail**

Run: `uv run pytest tests/test_audio.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.audio'` (`1 error`).

- [ ] **Step 4: Implement**

Create `editz/audio.py`:

```python
"""The music bed of a reel: the track from the plan's start offset, faded, ducked, at the target loudness.

Loudness uses ffmpeg's loudnorm in two passes: pass 1 measures the trimmed, faded, ducked bed (integrated
loudness, true peak, loudness range); pass 2 applies those measurements with `linear=true`, which is a plain
gain when it can reach the target without breaking the true-peak ceiling, and loudnorm's dynamic mode when it
can't (its report says which, `normalization`). The target LRA is raised to the bed's own range so loudnorm
never compresses just to meet an LRA. Every result is measured again with `ebur128`; callers accept +-1 LU
(e.g. a click track whose clicks are 0.6 dBTP lands at -13.4 LUFS for a -14 target, in dynamic mode).
loudnorm and ebur128 report at ffmpeg's info level, so these commands don't pass `-loglevel error`.
"""
import json
import math
import os
import re
from pathlib import Path

from editz.edit import MusicCue
from editz.raster import BytesRunner, run_bytes, temp_sibling

SAMPLE_RATE = 48000
RAMP_S = 0.2  # duck in/out ramps
TIMEOUT = 1800


class AudioError(Exception):
    pass


def _n(x: float) -> str:
    return f"{x:.4f}".rstrip("0").rstrip(".") if x else "0"


def duck_filter(start_s: float, end_s: float, gain_db: float) -> str:
    """Lower the level to gain_db between start_s and end_s, with RAMP_S linear ramps outside them."""
    g = 10 ** (gain_db / 20)
    a, b, r = start_s - RAMP_S, end_s + RAMP_S, RAMP_S
    return f"volume='1-{1 - g:.6f}*clip(min((t-{_n(a)})/{_n(r)},({_n(b)}-t)/{_n(r)}),0,1)':eval=frame"


def bed_filter(music: MusicCue, duration_s: float) -> str:
    """Trim + pad to exactly the reel's duration, fades, ducks (reel seconds)."""
    parts = [f"atrim=start={_n(music.start_s)}:duration={_n(duration_s)}", "asetpts=PTS-STARTPTS",
             f"apad=whole_dur={_n(duration_s)}"]
    if music.fade_in_s:
        parts.append(f"afade=t=in:st=0:d={_n(music.fade_in_s)}")
    if music.fade_out_s:
        parts.append(f"afade=t=out:st={_n(max(0.0, duration_s - music.fade_out_s))}:d={_n(music.fade_out_s)}")
    parts += [duck_filter(d.start_s, d.end_s, d.gain_db) for d in music.duck]
    return ",".join(parts)


def _ff(*args: str) -> list[str]:
    return ["ffmpeg", "-hide_banner", "-nostdin", "-y", *args]


def _json_block(stderr: str) -> dict:
    start, end = stderr.rfind("{"), stderr.rfind("}")
    if start < 0 or end < start:
        raise AudioError(f"no loudnorm report in ffmpeg's output: {stderr.strip()[-300:]}")
    return json.loads(stderr[start:end + 1])


def _run(cmd: list[str], run: BytesRunner) -> str:
    code, _, err = run(cmd, TIMEOUT, None)
    if code != 0:
        raise AudioError(f"ffmpeg failed (exit {code}): {err.strip()[-600:]}")
    return err


def _two_pass(inputs: list[str], pre: str, out: Path, target_lufs: float, true_peak_db: float, kbps: int,
              what: str, run: BytesRunner) -> dict:
    """loudnorm pass 1 (measure `pre`'s output), pass 2 (apply) -> AAC-LC 48 kHz stereo at `out`, atomically."""
    head = f"{pre}," if pre else ""
    m = _json_block(_run(_ff(*inputs, "-vn", "-af",
                             f"{head}loudnorm=I={target_lufs:g}:TP={true_peak_db:g}:LRA=11:print_format=json",
                             "-f", "null", "-"), run))
    if not math.isfinite(float(m["input_i"])) or float(m["input_i"]) < -70:
        raise AudioError(f"{what} is silent")
    lra = min(50, max(11, math.ceil(float(m["input_lra"]) + 1)))
    second = (f"{head}loudnorm=I={target_lufs:g}:TP={true_peak_db:g}:LRA={lra}:measured_I={m['input_i']}:"
              f"measured_TP={m['input_tp']}:measured_LRA={m['input_lra']}:measured_thresh={m['input_thresh']}:"
              f"offset={m['target_offset']}:linear=true:print_format=json,aresample={SAMPLE_RATE}")
    tmp = temp_sibling(out)
    try:
        r = _json_block(_run(_ff(*inputs, "-vn", "-af", second, "-ac", "2", "-c:a", "aac", "-b:a", f"{kbps}k",
                                 "-f", "mp4", str(tmp)), run))
        os.chmod(tmp, 0o644)
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
    return {"input_lufs": float(m["input_i"]), "input_true_peak": float(m["input_tp"]),
            "input_lra": float(m["input_lra"]), "normalization": r.get("normalization_type"),
            "target_lufs": target_lufs, "true_peak_db": true_peak_db}


def render_bed(track: Path, music: MusicCue, duration_s: float, out: Path, target_lufs: float,
               true_peak_db: float, kbps: int, run: BytesRunner = run_bytes) -> dict:
    """Write the bed (trimmed, padded, faded, ducked, normalised) as AAC to `out`. Returns the loudnorm report."""
    if not track.is_file():
        raise AudioError(f"music track not found: {track}")
    return _two_pass(["-i", str(track)], bed_filter(music, duration_s), out, target_lufs, true_peak_db, kbps,
                     f"the music from {music.start_s:g}s for {duration_s:g}s ({track.name})", run)


def renormalise(src: Path, out: Path, target_lufs: float, true_peak_db: float, kbps: int,
                run: BytesRunner = run_bytes) -> dict:
    """A file's audio at another loudness target (export, when a platform's target differs from the draft's)."""
    return _two_pass(["-i", str(src)], "", out, target_lufs, true_peak_db, kbps, f"the audio of {src.name}", run)


_I = re.compile(r"^\s*I:\s+(-?[\d.]+|-inf)\s+LUFS", re.M)
_PEAK = re.compile(r"^\s*Peak:\s+(-?[\d.]+|-inf)\s+dBFS", re.M)


def loudness(path: Path, run: BytesRunner = run_bytes) -> dict:
    """Integrated loudness (LUFS) and true peak (dBTP) of a file's first audio stream, via ebur128."""
    err = _run(_ff("-i", str(path), "-map", "0:a:0", "-af", "ebur128=peak=true", "-f", "null", "-"), run)
    i, peak = _I.findall(err), _PEAK.findall(err)
    if not i:
        raise AudioError(f"no loudness summary for {path}")
    return {"lufs": float(i[-1]), "true_peak": float(peak[-1]) if peak else None}
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_audio.py -q`
Expected: PASS (`5 passed`)

- [ ] **Step 6: Commit**

```bash
git add tests/test_audio.py editz/audio.py
git commit -m "feat: music bed with fades, ducking and two-pass loudnorm"
```

---

### Task 8: Caption placement scoring

**Files:**
- Create: `editz/placement.py`
- Test: `tests/test_placement.py`

- [ ] **Step 1: Decisions**

Scoring, per the spec's "Dynamic caption placement":
- **Candidates:** the cue's block, laid out with Plan 2c's `ass.layout` (clamped into the selected platforms' safe-zone intersection) at `rows` heights (default 9), centred, plus left/right-aligned columns when the block is narrower than 60 % of the safe area. A CTA only gets the centre and the lower middle (two thirds down the safe area), its spec default.
- **Cost** over frames sampled from the textless graded video during the cue (lower is better):
  `w_subject (4.0) × subject cover + w_edges (1.0) × edge density + w_contrast (0.6) × (1 − min(ratio, 7)/7) + w_centre (0.1) × |y − 0.5|`
  - subject cover: the worst frame's share of the box covered by tracked subjects, mapped into the 9:16 frame through the clip's per-frame camera pose;
  - edge density: mean luma gradient behind the box (0.1 per pixel = fully busy);
  - contrast: Plan 2c's `contrast.pick` (WCAG ratio against the worst 10/90 % background) for unboxed text;
  - centre: a gentle tie-break.
- **Stability:** the hook takes its best spot. A caption stays on the previous caption's spot unless another is better by more than `hysteresis` (0.15) or the old spot now covers a subject. Equal costs keep the first candidate, so choices are deterministic.
- **Subjects:** Plan 2b track samples (yaw, pitch, angular w/h, source seconds) are interpolated to the frame's source time and their box (9 points of the angular rectangle) is projected with `camera.frame_point`; points behind the camera are dropped.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_placement.py`:

```python
import json

import numpy as np
import pytest

from editz.camera import Pose
from editz.config import PlacementConfig, SafeZone
from editz.placement import Sample, choose, edge_density, overlap, score, spots, subject_boxes
from editz.platforms import safe_rect
from editz.track import SubjectTrack

FRAME = (1080, 1920)
RECT = safe_rect(SafeZone(top=0.14, bottom=0.22, left=0.06, right=0.15), *FRAME)  # x 65..918, y 269..1498
CFG = PlacementConfig()


def lay_fn(w=400.0, h=120.0):
    """A stand-in for ass.layout: a w x h block centred at the position, clamped into the safe rect."""
    def lay(pos, align):
        cx = min(max(pos[0] * FRAME[0], RECT.x0 + w / 2), RECT.x1 - w / 2)
        cy = min(max(pos[1] * FRAME[1], RECT.y0 + h / 2), RECT.y1 - h / 2)
        return (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)
    return lay


def frame_with(top_busy: bool = True, bottom_busy: bool = False, w: int = 270, h: int = 480) -> np.ndarray:
    rng = np.random.default_rng(1)
    img = np.full((h, w, 3), 0.1)
    if top_busy:
        img[: h // 2] = rng.random((h // 2, w, 3))
    if bottom_busy:
        img[h // 2:] = rng.random((h - h // 2, w, 3))
    return img


def test_spots_rows_columns_and_cta():
    s = spots(lay_fn(), RECT, FRAME, "caption", 9, "center")
    assert len(s) == 27 and {x.align for x in s} == {"center", "left", "right"}
    assert min(x.box[1] for x in s) == pytest.approx(RECT.y0) and max(x.box[3] for x in s) == pytest.approx(RECT.y1)
    wide = spots(lay_fn(w=800), RECT, FRAME, "hook", 9, "center")
    assert len(wide) == 9 and {x.align for x in wide} == {"center"}
    cta = spots(lay_fn(), RECT, FRAME, "cta", 9, "center")
    assert [round(c.y * 1920) for c in cta] == [884, 1088]  # the middle and two thirds down the safe area


def test_edge_density_and_overlap():
    assert edge_density(np.full((20, 20, 3), 0.5)) == 0
    assert edge_density(np.random.default_rng(0).random((20, 20, 3))) == 1.0
    assert overlap((0, 0, 10, 10), ((5, 0, 20, 10),)) == 0.5
    assert overlap((0, 0, 10, 10), ((20, 20, 30, 30),)) == 0
    assert overlap((0, 0, 10, 10), ((0, 0, 10, 10), (0, 0, 10, 10))) == 1.0


def test_calm_area_wins():
    samples = [Sample(0.0, frame_with(top_busy=True), ())]
    best = choose(spots(lay_fn(), RECT, FRAME, "hook", 9, "center"), samples, FRAME, CFG, "hook")
    assert best.spot.y > 0.5 and best.parts["edges"] == 0
    samples = [Sample(0.0, frame_with(top_busy=False, bottom_busy=True), ())]
    assert choose(spots(lay_fn(), RECT, FRAME, "hook", 9, "center"), samples, FRAME, CFG, "hook").spot.y < 0.5


def test_subject_is_avoided_even_on_a_calm_frame():
    calm = frame_with(top_busy=False)
    subject = ((0.0, 900.0, 1080.0, 1500.0),)  # covers the lower part of the safe area
    best = choose(spots(lay_fn(), RECT, FRAME, "hook", 9, "center"), [Sample(0.0, calm, subject)], FRAME, CFG, "hook")
    assert best.parts["subject"] == 0 and best.spot.box[3] <= 900


def test_captions_stay_put_unless_clearly_better():
    cands = spots(lay_fn(), RECT, FRAME, "caption", 9, "center")
    flat = [Sample(0.0, frame_with(top_busy=False), ())]
    first = choose(cands, flat, FRAME, CFG, "caption")
    prev = next(c for c in cands if c.key != first.spot.key and c.align == "center")
    kept = choose(cands, flat, FRAME, CFG, "caption", previous=prev)
    assert kept.spot.key == prev.key  # only the small centre tie-break separates them
    moved = choose(cands, flat, FRAME, PlacementConfig(hysteresis=0.0), "caption", previous=prev)
    assert moved.spot.key == first.spot.key
    blocked = [Sample(0.0, frame_with(top_busy=False), (prev.box,))]
    assert choose(cands, blocked, FRAME, CFG, "caption", previous=prev).spot.key != prev.key


def test_contrast_counts():
    grey = [Sample(0.0, np.full((480, 270, 3), 0.47), ())]
    black = [Sample(0.0, np.zeros((480, 270, 3)), ())]
    spot = spots(lay_fn(), RECT, FRAME, "hook", 9, "center")[4]
    assert score(spot, grey, FRAME, CFG).cost > score(spot, black, FRAME, CFG).cost


def _track(samples) -> SubjectTrack:
    return SubjectTrack.model_validate_json(json.dumps({"id": 1, "label": "person", "score": 1.0, "samples": [
        {"t": t, "yaw": y, "pitch": p, "w_deg": 10.0, "h_deg": 20.0, "conf": 0.9} for t, y, p in samples]}))


def test_subject_boxes_follow_the_camera():
    tr = _track([(1.0, 0.0, 0.0), (1.2, 10.0, 0.0)])
    (box,) = subject_boxes([tr], 1.0, Pose(0.0, 0.0, 70.0), FRAME, 5.0)
    assert (box[0] + box[2]) / 2 == pytest.approx(540, abs=1) and (box[1] + box[3]) / 2 == pytest.approx(960, abs=1)
    (mid,) = subject_boxes([tr], 1.1, Pose(0.0, 0.0, 70.0), FRAME, 5.0)  # interpolated: yaw 5, right of centre
    assert (mid[0] + mid[2]) / 2 > 560
    assert subject_boxes([tr], 1.0, Pose(180.0, 0.0, 70.0), FRAME, 5.0) == ()  # behind the camera
    assert subject_boxes([tr], 3.0, Pose(0.0, 0.0, 70.0), FRAME, 5.0) == ()  # no sample near t
```

- [ ] **Step 3: Run them to verify they fail**

Run: `uv run pytest tests/test_placement.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.placement'` (`1 error`).

- [ ] **Step 4: Implement**

Create `editz/placement.py`:

```python
"""Dynamic caption placement: score candidate spots inside the safe area over a cue's frames, pick one.

Candidates: the cue's text block laid out (editz.ass.layout, largest footprint: the box style) at `rows`
heights inside the safe area, centred, plus left- and right-aligned columns when the block is narrow. A CTA
only gets the centre and the lower middle (the spec's default spots for it).

Each spot's cost, over frames sampled from the textless graded video during the cue (lower is better):
  w_subject  x  share of the box covered by a tracked subject (worst frame), mapped into the 9:16 frame
                through the clip's camera path (editz.camera.frame_point)
+ w_edges    x  edge density behind the box (mean luma gradient, 0.1 per pixel counts as fully busy)
+ w_contrast x  (1 - min(contrast ratio, 7) / 7) for plain (unboxed) text, judged on the worst background
+ w_centre   x  distance from the frame's middle (a gentle tie-break)
The hook takes its best spot. A caption keeps the previous caption's spot unless a spot is better by more
than `hysteresis` (or the old spot now covers a subject), so captions don't jump around.
"""
import math
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from editz.camera import Pose, frame_point
from editz.config import PlacementConfig
from editz.contrast import pick
from editz.platforms import SafeRect
from editz.track import SubjectTrack
from editz.views import wrap_yaw

Box = tuple[float, float, float, float]  # x0, y0, x1, y1 in output pixels
LUMA = np.array([0.2126, 0.7152, 0.0722])
BUSY_GRADIENT = 0.1  # mean |gradient| (0..1 luma per pixel) that counts as fully busy


@dataclass(frozen=True)
class Sample:
    """One sampled frame of the reel: RGB 0..1 at analysis size, and subject boxes in output pixels."""

    t: float
    rgb: np.ndarray
    subjects: tuple[Box, ...]


@dataclass(frozen=True)
class Spot:
    x: float  # centre of the block, fraction of the frame width
    y: float  # centre, fraction of the frame height
    align: str
    box: Box

    @property
    def key(self) -> tuple[float, float, str]:
        return round(self.x, 4), round(self.y, 4), self.align


@dataclass(frozen=True)
class Scored:
    spot: Spot
    cost: float
    parts: dict


def spots(lay: Callable[[tuple[float, float], str], Box], rect: SafeRect, frame: tuple[int, int], role: str,
          rows: int, align: str) -> list[Spot]:
    """Candidate spots. lay((x, y) fractions, align) -> the laid-out box there (ass.layout clamps into rect)."""
    w, h = frame
    probe = lay((0.5, 0.5), "center")
    half_h = (probe[3] - probe[1]) / 2
    lo, hi = rect.y0 + half_h, rect.y1 - half_h
    if role == "cta":
        ys = [(rect.y0 + rect.y1) / 2, rect.y0 + rect.height * 2 / 3]
    else:
        ys = [lo + (hi - lo) * i / (rows - 1) for i in range(rows)] if hi > lo else [(rect.y0 + rect.y1) / 2]
    cols = [(0.5, align)]
    if probe[2] - probe[0] <= 0.6 * rect.width and role != "cta":
        cols = [(0.5, "center"), (0.0, "left"), (1.0, "right")]
    out, seen = [], set()
    for cy in ys:
        for fx, al in cols:
            box = lay((fx, cy / h), al)
            spot = Spot(((box[0] + box[2]) / 2) / w, ((box[1] + box[3]) / 2) / h, al, box)
            if spot.key not in seen:
                seen.add(spot.key)
                out.append(spot)
    return out


def crop_region(rgb: np.ndarray, box: Box, scale: float) -> np.ndarray:
    hh, ww = rgb.shape[:2]
    x0, y0 = max(0, int(box[0] * scale)), max(0, int(box[1] * scale))
    x1, y1 = min(ww, max(x0 + 1, math.ceil(box[2] * scale))), min(hh, max(y0 + 1, math.ceil(box[3] * scale)))
    return rgb[y0:y1, x0:x1]


def edge_density(region: np.ndarray) -> float:
    luma = region @ LUMA
    gx = np.abs(np.diff(luma, axis=1)).mean() if luma.shape[1] > 1 else 0.0
    gy = np.abs(np.diff(luma, axis=0)).mean() if luma.shape[0] > 1 else 0.0
    return min(1.0, float(gx + gy) / BUSY_GRADIENT)


def overlap(box: Box, others: tuple[Box, ...]) -> float:
    """Share of `box` covered by the other boxes (summed, capped at 1)."""
    area = max(1e-9, (box[2] - box[0]) * (box[3] - box[1]))
    covered = 0.0
    for o in others:
        iw = min(box[2], o[2]) - max(box[0], o[0])
        ih = min(box[3], o[3]) - max(box[1], o[1])
        if iw > 0 and ih > 0:
            covered += iw * ih
    return min(1.0, covered / area)


def score(spot: Spot, samples: list[Sample], frame: tuple[int, int], cfg: PlacementConfig,
          min_contrast: float = 4.5) -> Scored:
    if not samples:
        raise ValueError("placement needs at least one sampled frame")
    scale = samples[0].rgb.shape[1] / frame[0]
    regions = [crop_region(s.rgb, spot.box, scale) for s in samples]
    edges = float(np.mean([edge_density(r) for r in regions]))
    ratio = pick(np.concatenate([r.reshape(-1, 3) for r in regions]), min_contrast, box=False).contrast_ratio
    subject = max(overlap(spot.box, s.subjects) for s in samples)
    centre = abs(spot.y - 0.5)
    parts = {"subject": round(subject, 4), "edges": round(edges, 4), "contrast_ratio": round(ratio, 3),
             "centre": round(centre, 4)}
    cost = (cfg.w_subject * subject + cfg.w_edges * edges + cfg.w_contrast * (1 - min(ratio, 7.0) / 7.0)
            + cfg.w_centre * centre)
    return Scored(spot, round(cost, 6), parts)


def choose(candidates: list[Spot], samples: list[Sample], frame: tuple[int, int], cfg: PlacementConfig,
           role: str, previous: Spot | None = None, min_contrast: float = 4.5) -> Scored:
    """The best spot; a caption stays on the previous caption's spot unless another is clearly better."""
    scored = [score(s, samples, frame, cfg, min_contrast) for s in candidates]
    best = min(scored, key=lambda s: s.cost)  # min keeps the first of equal costs: deterministic
    if role == "caption" and previous is not None:
        same = next((s for s in scored if s.spot.key == previous.key), None)
        if same is not None and same.parts["subject"] == 0 and same.cost <= best.cost + cfg.hysteresis:
            return same
    return best


def _interp(samples, t: float, max_gap: float):
    """(yaw, pitch, w, h) of a track at source time t, linearly between samples no more than max_gap apart."""
    times = [s.t for s in samples]
    i = int(np.searchsorted(times, t))
    if i < len(samples) and abs(samples[i].t - t) < 1e-6:
        s = samples[i]
        return s.yaw, s.pitch, s.w_deg, s.h_deg
    if i == 0 or i == len(samples) or samples[i].t - samples[i - 1].t > max_gap:
        near = min(samples, key=lambda s: abs(s.t - t))
        if abs(near.t - t) <= max_gap / 2:
            return near.yaw, near.pitch, near.w_deg, near.h_deg
        return None
    a, b = samples[i - 1], samples[i]
    u = (t - a.t) / (b.t - a.t)
    yaw = a.yaw + wrap_yaw(b.yaw - a.yaw) * u
    return (wrap_yaw(yaw), a.pitch + (b.pitch - a.pitch) * u, a.w_deg + (b.w_deg - a.w_deg) * u,
            a.h_deg + (b.h_deg - a.h_deg) * u)


def subject_boxes(tracks: list[SubjectTrack], t_src: float, pose: Pose, frame: tuple[int, int],
                  track_fps: float) -> tuple[Box, ...]:
    """Every tracked subject at source time t_src, as a box in the reframed frame (clipped; off-screen dropped)."""
    w, h = frame
    out = []
    for tr in tracks:
        at = _interp(tr.samples, t_src, 1.5 / track_fps)
        if at is None:
            continue
        yaw, pitch, wd, hd = at
        dyaw = wd / 2 / max(0.05, math.cos(math.radians(pitch)))
        pts = [frame_point(pose, w, h, yaw + sx * dyaw, max(-90, min(90, pitch + sy * hd / 2)))
               for sx in (-1, 0, 1) for sy in (-1, 0, 1)]
        pts = [p for p in pts if p is not None]
        if not pts:
            continue
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        box = (max(0.0, min(xs)), max(0.0, min(ys)), min(float(w), max(xs)), min(float(h), max(ys)))
        if box[2] > box[0] and box[3] > box[1]:
            out.append(tuple(round(v, 1) for v in box))
    return tuple(out)
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_placement.py -q`
Expected: PASS (`7 passed`)

- [ ] **Step 6: Commit**

```bash
git add tests/test_placement.py editz/placement.py
git commit -m "feat: caption placement scoring: subjects, edges, contrast, stability"
```

---

### Task 9: Captions: fonts, sizes, placement, contrast, ASS events

**Files:**
- Create: `editz/captions.py`
- Test: `tests/test_captions.py`

- [ ] **Step 1: Decisions**

- Built on Plan 2c: the plan's font pair from `fonts.json` (`find_family`, `pick_file` at `textpreview.WEIGHTS`), sizes from `ass.default_size` and never below `ass.min_size` (hook ≥ 72 px, captions ≥ 48 px at 1080×1920), `ass.layout`/`style_for`/`document` for the ASS text, `contrast.pick` for colour and box. Preview and final therefore share one layout and renderer.
- Position order: the cue's `position`, else compose `--captions`, else the plan's `placement`, else `[placement] mode`. Fixed modes are laid out directly; `auto` goes through Task 8.
- Each cue samples `ceil(duration × 2)` frames (3–12) at 270×480 from the textless video.
- **Write-back:** a new auto placement is returned as `Placed(x, y, align, cost, basis)`; compose writes it into plan.json. `basis` fingerprints what the choice saw (text, style, size, times, the textless video's fingerprint, the safe rect, settings). While the basis matches, the stored spot is reused, so a re-run is repeatable; a changed video or text places again; `replace=True` (the QA loop's re-placement) always does.
- After placing, the colour and style are picked against the worst background behind the final box over all sampled frames (`auto` adds a box only below `[text] min_contrast`).
- The report per cue is what Plan 3's QA reads: position, mode, reused, cost and its parts, `inside_safe_zone`, `overflow`, `subject_overlap`, contrast and `contrast_ok`, font, size, missing glyphs.
- Track files must be stitched-space (`editz track --stitched`); a proxy-space track is refused (contract).

- [ ] **Step 2: Write the failing tests**

Create `tests/test_captions.py`:

```python
import json
import subprocess
from pathlib import Path

import pytest
from fontfix import make_font
from media import SID, needs_ffmpeg

from editz.captions import CaptionError, build_captions, load_tracks, sample_times, subject_lookup
from editz.config import Config, PlacementConfig, SafeZone
from editz.edit import CameraFile, ClipPlan, ReelPlan
from editz.fonts import add_font
from editz.platforms import safe_rect
from editz.timeline import reel_timeline

FRAME = (216, 384)
ZONE = SafeZone(top=0.14, bottom=0.22, left=0.06, right=0.15)
RECT = safe_rect(ZONE, *FRAME)
CFG = Config(placement=PlacementConfig(analysis_width=108))


@pytest.fixture
def fonts(tmp_path: Path) -> Path:
    root = tmp_path / "fonts"
    add_font(root, make_font(tmp_path / "D.ttf", family="Test Display", advance=600), ["bold"], ["display"])
    add_font(root, make_font(tmp_path / "B.ttf", family="Test Body", advance=500), ["calm"], ["body"])
    return root


def busy_top_video(path: Path, seconds: int = 3) -> Path:
    """Top half testsrc2 (busy), bottom half flat black: calm text belongs at the bottom."""
    w, h = FRAME
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s={w}x{h // 2}:r=30:d={seconds}",
                    "-f", "lavfi", "-i", f"color=c=black:s={w}x{h // 2}:r=30:d={seconds}",
                    "-filter_complex", "[0][1]vstack,format=yuv420p", "-c:v", "libx264", "-preset", "ultrafast",
                    str(path)], check=True)
    return path


def plan(cues: list[dict], **over) -> ReelPlan:
    data = {"clips": [{"id": "a", "source": SID, "in_s": 0.0, "out_s": 3.0}], "cues": cues,
            "music": {"track": "x"}, "fonts": {"display": "Test Display", "body": "Test Body"}}
    data.update(over)
    return ReelPlan.model_validate_json(json.dumps(data))


CUES = [{"role": "hook", "text": "WAIT FOR IT", "start_s": 0.0, "end_s": 1.0},
        {"role": "caption", "text": "first", "start_s": 1.0, "end_s": 2.0},
        {"role": "caption", "text": "second", "start_s": 2.0, "end_s": 3.0},
        {"role": "cta", "text": "Follow", "start_s": 2.5, "end_s": 3.0, "position": "top"}]


def _build(p, fonts, video, **kw):
    return build_captions(p, CFG, fonts, video, "v" * 16, 3.0, RECT, FRAME, lambda t: (), **kw)


def test_sample_times():
    assert sample_times(0.0, 1.0, PlacementConfig()) == [0.167, 0.5, 0.833]
    assert len(sample_times(0.0, 20.0, PlacementConfig())) == 12


@needs_ffmpeg
def test_auto_places_text_on_the_calm_half_and_writes_back(tmp_path: Path, fonts):
    video = busy_top_video(tmp_path / "v.mp4")
    caps = _build(plan(CUES), fonts, video)
    hook, first, second, cta = caps.items
    assert hook["mode"] == "auto" and hook["y"] > 0.5 and hook["parts"]["edges"] < 0.05
    assert first["y"] > 0.5 and (second["x"], second["y"], second["align"]) == (first["x"], first["y"], first["align"])
    assert cta["mode"] == "top" and cta["cost"] is None and cta["y"] < 0.5
    assert all(i["inside_safe_zone"] and not i["overflow"] for i in caps.items)
    assert hook["style"] == "outline" and hook["contrast"]["text"] == "#FFFFFF"  # white on the black half
    assert sorted(caps.placed) == [0, 1, 2]  # the three auto cues
    assert "Style: hook0,Test Display," in caps.ass and r"\fscx70" in caps.ass  # hook's pop animation
    assert "Style: caption1,Test Body," in caps.ass and r"\fad(240,0)" in caps.ass
    assert len(caps.fonts) == 2


@needs_ffmpeg
def test_written_back_spots_are_reused_until_replaced(tmp_path: Path, fonts):
    video = busy_top_video(tmp_path / "v.mp4")
    p = plan(CUES)
    first = _build(p, fonts, video)
    for i, pl in first.placed.items():
        p.cues[i].placed = pl
    again = _build(p, fonts, video)
    assert again.placed == {} and [i["reused"] for i in again.items] == [True, True, True, False]
    assert [(i["x"], i["y"]) for i in again.items] == [(i["x"], i["y"]) for i in first.items]
    redo = _build(p, fonts, video, replace=True)
    assert sorted(redo.placed) == [0, 1, 2]
    moved = build_captions(p, CFG, fonts, video, "w" * 16, 3.0, RECT, FRAME, lambda t: ())  # the video changed
    assert sorted(moved.placed) == [0, 1, 2]


@needs_ffmpeg
def test_mode_override_and_subjects(tmp_path: Path, fonts):
    video = busy_top_video(tmp_path / "v.mp4")
    caps = _build(plan(CUES[:1]), fonts, video, mode="middle")
    assert caps.items[0]["mode"] == "middle" and caps.placed == {}
    blocked = (0.0, 192.0, 216.0, 240.0)  # a subject over the upper part of the calm half
    caps = build_captions(plan(CUES[:1]), CFG, fonts, video, "v" * 16, 3.0, RECT, FRAME, lambda t: (blocked,))
    assert caps.items[0]["subject_overlap"] == 0 and caps.items[0]["box"][1] >= 240


@needs_ffmpeg
def test_caption_errors(tmp_path: Path, fonts):
    video = busy_top_video(tmp_path / "v.mp4")
    with pytest.raises(CaptionError, match="after the reel ends"):
        _build(plan([{"role": "hook", "text": "x", "start_s": 3.5, "end_s": 4.0}]), fonts, video)
    with pytest.raises(CaptionError, match="at least 14 px"):
        _build(plan(CUES[:1], styles={"hook": {"font": "display", "size": 10}}), fonts, video)
    with pytest.raises(CaptionError, match="no font family 'Nope'"):
        _build(plan(CUES[:1], fonts={"display": "Nope", "body": "Test Body"}), fonts, video)
    assert _build(plan([]), fonts, video).items == []


def _camera(track: str | None) -> CameraFile:
    path = {"space": "stitched", "source": SID, "keyframes": [{"t": 0.0, "yaw": 0.0, "pitch": 0.0, "fov": 70.0}],
            "smoothing_s": 0.0}
    if track:
        path["track"] = track
    return CameraFile.model_validate_json(json.dumps({"clips": {"a": path}}))


def test_tracks_must_be_stitched_and_lookup_maps_them(tmp_path: Path):
    from editz.reel import ClipInput
    from editz.project import Project
    project = Project(tmp_path, None)  # only .root is used here
    folder = tmp_path / "tracks" / SID
    folder.mkdir(parents=True)
    track = {"version": 2, "space": "stitched", "input": "k", "input_fingerprint": "k", "stabilization": {},
             "source": SID, "from_s": 0.0, "to_s": 3.0, "fps": 5.0, "model": "fake", "views": [], "primary": 1,
             "tracks": [{"id": 1, "label": "person", "score": 1.0, "samples": [
                 {"t": t / 5, "yaw": 0.0, "pitch": 0.0, "w_deg": 10.0, "h_deg": 30.0, "conf": 0.9}
                 for t in range(15)]}]}
    (folder / "s.json").write_text(json.dumps(track))
    (folder / "p.json").write_text(json.dumps({**track, "space": "proxy"}))
    with pytest.raises(CaptionError, match="proxy-space track"):
        load_tracks(project, _camera(f"tracks/{SID}/p.json").clips["a"])
    camera = _camera(f"tracks/{SID}/s.json")
    clip = ClipPlan.model_validate_json(json.dumps({"id": "a", "source": SID, "frames": [0, 30]}))
    inp = ClipInput(clip, "k", "frames", 10.0, 0, 30, tuple(Path(f"{i}.jpg") for i in range(30)), None, 0, {}, "s")
    timings = reel_timeline([(clip, 10.0, 0, 30)], 30, "none", "blend")
    at = subject_lookup(project, camera, [inp], timings, (1080, 1920))
    (box,) = at(1.0)
    assert (box[0] + box[2]) / 2 == pytest.approx(540, abs=1) and box[3] - box[1] > 300
    assert at(5.0) == ()
    assert subject_lookup(project, _camera(None), [inp], timings, (1080, 1920))(1.0) == ()
```

- [ ] **Step 3: Run them to verify they fail**

Run: `uv run pytest tests/test_captions.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.captions'` (`1 error`).

- [ ] **Step 4: Implement**

Create `editz/captions.py`:

```python
"""The reel's text: one ASS document for every hook / caption / CTA cue, placed and styled on real frames.

For each cue (in time order): the font from the plan's pair (fonts.json, Plan 2c), its size (style or Plan 2c's
default for the role, never below the spec's minimum), its position (the cue's, else --captions, else the
plan's, else [placement] mode), and, for `auto`, the spot editz.placement picks on frames sampled from the
textless graded video. A placement is written back into plan.json (`placed`, with a `basis` fingerprint of
what it saw), and reused while the basis matches, so a re-run is repeatable; `replace=True` (compose
--replace-text, the QA loop's re-placement) always places again. Then the text colour and style come from the
worst-case background behind the final box over the same frames (Plan 2c's contrast.pick), and the cue
becomes one ASS event with its entry animation. Rendering is compose's job (libass).
"""
import hashlib
import json
import math
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from editz import ass
from editz.camera import poses_for
from editz.config import Config
from editz.contrast import pick
from editz.edit import CameraFile, CameraPath, Placed, Point, ReelPlan
from editz.fonts import FontError, find_family, font_path, load_catalog, pick_file
from editz.fsutil import read_json
from editz.placement import Box, Sample, Spot, choose, crop_region, overlap, score, spots, subject_boxes
from editz.platforms import SafeRect
from editz.project import Project
from editz.raster import BytesRunner, RasterError, ffmpeg_argv, rgb_of, run_ff, run_bytes
from editz.reel import ClipInput
from editz.reframe import frame_times
from editz.textpreview import WEIGHTS
from editz.timeline import ClipTiming
from editz.track import SubjectTrack, TrackFile

Subjects = Callable[[float], tuple[Box, ...]]


class CaptionError(Exception):
    pass


@dataclass
class Captions:
    ass: str
    items: list[dict]  # per cue, in plan order: what was chosen and why (QA reads this)
    placed: dict[int, Placed]  # cue index -> new auto placement to write back into plan.json
    fonts: list[Path]  # font files the document uses


def load_tracks(project: Project, path: CameraPath) -> tuple[list[SubjectTrack], float]:
    """The subjects a clip's captions keep clear of (stitched-space tracks only, Plan 2b's contract)."""
    if path.track is None:
        return [], 1.0
    file = project.root / path.track
    try:
        tf = TrackFile.model_validate(read_json(file))
    except (OSError, ValueError) as e:
        raise CaptionError(f"cannot read track file {file}: {e}") from e
    if tf.space != "stitched":
        raise CaptionError(f"{file} is a proxy-space track (scouting hints only); track the stitched range with "
                           "`editz track --stitched <key>`")
    if tf.source != path.source:
        raise CaptionError(f"{file} tracks {tf.source}, the clip is {path.source}")
    tracks = [t for t in tf.tracks if path.subjects is None or t.id in path.subjects]
    return tracks, tf.fps


def subject_lookup(project: Project, camera: CameraFile, inputs: list[ClipInput], timings: list[ClipTiming],
                   frame: tuple[int, int]) -> Subjects:
    """reel time -> subject boxes in the reframed frame (through each clip's per-frame camera poses)."""
    per_clip = []
    for inp, tm in zip(inputs, timings):
        path = camera.clips[inp.clip.id]
        tracks, fps = load_tracks(project, path)
        poses = poses_for(path, frame_times(inp), inp.fps) if tracks else []
        per_clip.append((tm, inp, tracks, fps, poses))

    def at(t: float) -> tuple[Box, ...]:
        for tm, inp, tracks, fps, poses in per_clip:
            if tm.start_s <= t < tm.end_s:
                if not tracks:
                    return ()
                src = tm.source_time(t)
                k = min(len(poses) - 1, max(0, math.floor(src * inp.fps + 0.5) - inp.f0))
                return subject_boxes(tracks, src, poses[k], frame, fps)
        return ()

    return at


def grab(video: Path, t: float, width: int, height: int, run: BytesRunner = run_bytes) -> np.ndarray:
    """One frame of the video at t seconds, scaled to width x height, as RGB 0..1."""
    cmd = ffmpeg_argv("-ss", f"{t:.3f}", "-i", str(video), "-frames:v", "1",
                      "-vf", f"scale={width}:{height}:flags=area,format=rgb24", "-f", "rawvideo", "-pix_fmt", "rgb24",
                      "-")
    try:
        return rgb_of(run_ff(cmd, run), width, height)
    except RasterError as e:
        raise CaptionError(f"cannot sample {video} at {t:.2f}s: {e}") from e


def sample_times(start: float, end: float, cfg) -> list[float]:
    dur = end - start
    n = min(cfg.max_samples, max(cfg.min_samples, math.ceil(dur * cfg.samples_per_s)))
    return [round(start + (i + 0.5) * dur / n, 3) for i in range(n)]


def _basis(**parts) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:16]


def build_captions(plan: ReelPlan, cfg: Config, fonts_root: Path, video: Path, video_fingerprint: str,
                   duration_s: float, rect: SafeRect, frame: tuple[int, int], subjects: Subjects,
                   mode: str | Point | None = None, replace: bool = False, run: BytesRunner = run_bytes) -> Captions:
    if not plan.cues:
        return Captions(ass.document(frame, {}, []), [], {}, [])
    try:
        catalog = load_catalog(fonts_root)
        families = {"display": find_family(catalog, plan.fonts.display), "body": find_family(catalog, plan.fonts.body)}
    except FontError as e:
        raise CaptionError(str(e)) from e
    pc = cfg.placement
    w, h = frame
    aw = pc.analysis_width
    ah = max(2, round(aw * h / w / 2) * 2)
    styles: dict[str, tuple[str, float, bool, ass.TextStyle]] = {}
    events: list[ass.Event] = []
    items: dict[int, dict] = {}
    placed: dict[int, Placed] = {}
    fonts: list[Path] = []
    previous: Spot | None = None
    for idx, cue in sorted(enumerate(plan.cues), key=lambda p: (p[1].start_s, p[0])):
        if cue.start_s >= duration_s:
            raise CaptionError(f"cue {cue.text!r} starts at {cue.start_s:g}s, after the reel ends ({duration_s:g}s)")
        end = min(cue.end_s, duration_s)
        st = plan.style_for(cue)
        family = families[st.font]
        file = pick_file(family, st.weight or WEIGHTS[cue.role])
        fpath = font_path(fonts_root, file.path)
        if not fpath.is_file():
            raise CaptionError(f"font file missing: {fpath} (run `editz fonts sync`)")
        metrics = ass.load_metrics(fpath)
        size = st.size or ass.default_size(cue.role, h)
        floor = ass.min_size(cue.role, h)
        if size < floor:
            raise CaptionError(f"{cue.role} text must be at least {floor} px at this frame height (got {size})")
        align = cue.align or pc.align
        max_width = cue.max_width or pc.max_width
        position = cue.position or mode or plan.placement or pc.mode
        probe = ass.style_for("box" if st.preset == "auto" else st.preset, size, "#FFFFFF", "#000000")

        def lay(pos, al, _m=metrics, _t=cue.text, _s=size, _p=probe, _w=max_width):
            return ass.layout(_m, _t, _s, _p, rect, frame, pos, al, _w).box

        samples = [Sample(t, grab(video, t, aw, ah, run), subjects(t)) for t in sample_times(cue.start_s, end, pc)]
        reused, scored = False, None
        if position == "auto":
            basis = _basis(text=cue.text, role=cue.role, style=st.model_dump(mode="json"), size=size, start=cue.start_s,
                           end=end, video=video_fingerprint, rect=[rect.x0, rect.y0, rect.x1, rect.y1], align=align,
                           max_width=max_width, file=file.sha256, placement=pc.model_dump(mode="json"))
            if cue.placed is not None and cue.placed.basis == basis and not replace:
                spot = Spot(cue.placed.x, cue.placed.y, cue.placed.align, lay((cue.placed.x, cue.placed.y),
                                                                              cue.placed.align))
                scored, reused = score(spot, samples, frame, pc, cfg.text.min_contrast), True
            else:
                scored = choose(spots(lay, rect, frame, cue.role, pc.rows, align), samples, frame, pc, cue.role,
                                previous if cue.role == "caption" else None, cfg.text.min_contrast)
                placed[idx] = Placed(x=round(scored.spot.x, 4), y=round(scored.spot.y, 4), align=scored.spot.align,
                                     cost=round(scored.cost, 4), basis=basis)
            pos, al = (scored.spot.x, scored.spot.y), scored.spot.align
            if cue.role == "caption":
                previous = scored.spot
        elif isinstance(position, Point):
            pos, al = (position.x, position.y), align
        else:
            pos, al = position, align
        first = ass.layout(metrics, cue.text, size, probe, rect, frame, pos, al, max_width)
        scale = aw / w
        region = np.concatenate([crop_region(s.rgb, first.box, scale).reshape(-1, 3) for s in samples])
        choice = pick(region, cfg.text.min_contrast, box=None if st.preset == "auto" else st.preset == "box")
        preset = st.preset if st.preset != "auto" else ("box" if choice.box else "outline")
        tstyle = ass.style_for(preset, size, choice.text, choice.outline)
        laid = ass.layout(metrics, cue.text, size, tstyle, rect, frame, pos, al, max_width)
        name = f"{cue.role}{idx}"
        styles[name] = (file.ass_name, size, file.ass_bold, tstyle)
        events.append(ass.Event(name, laid, cue.start_s, end, st.animation))
        fonts.append(fpath)
        missing = metrics.missing(cue.text)
        items[idx] = {
            "role": cue.role, "text": cue.text, "start_s": cue.start_s, "end_s": end,
            "mode": "auto" if position == "auto" else (position if isinstance(position, str) else "point"),
            "x": round(((laid.box[0] + laid.box[2]) / 2) / w, 4), "y": round(((laid.box[1] + laid.box[3]) / 2) / h, 4),
            "align": al, "reused": reused, "cost": scored.cost if scored else None,
            "parts": scored.parts if scored else None, "lines": laid.lines, "box": list(laid.box),
            "inside_safe_zone": laid.inside, "overflow": laid.overflow,
            "subject_overlap": round(max(overlap(laid.box, s.subjects) for s in samples), 4),
            "family": family.family, "font_file": file.path, "size": size, "min_size": floor, "style": preset,
            "animation": st.animation, "contrast": choice.as_dict(),
            "contrast_ok": choice.contrast_ratio >= cfg.text.min_contrast,
            **({"missing_glyphs": missing} if missing else {}),
        }
    return Captions(ass.document(frame, styles, events), [items[i] for i in sorted(items)], placed,
                    list(dict.fromkeys(fonts)))
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_captions.py -q`
Expected: PASS (`6 passed`)

- [ ] **Step 6: Commit**

```bash
git add tests/test_captions.py editz/captions.py
git commit -m "feat: caption building with auto placement, write-back and contrast"
```

---

### Task 10: `compose`: speed ramps, grade, captions, music → draft.mp4

**Files:**
- Create: `editz/compose.py`
- Test: `tests/test_compose.py`

- [ ] **Step 1: Decisions**

- **Pass A** (plain ffmpeg): per clip, each speed piece is `trim`med by frame number, retimed with `setpts=(PTS-STARTPTS)/speed`, and converted to the reel rate: `fps` (repeat/drop; the 1× default), `framerate` (blends neighbouring frames; the slow-motion default) or `minterpolate` (motion-compensated, ~30× slower). Then `trim` + `tpad` pin the clip to exactly its frame count. Clips are concatenated and graded with Plan 2c's `look_filter` (`lut3d` + grain + vignette). The grain seed is `look_seed(look, salt="<project>/reel-<n>")`, Plan 2c's open point 10: each reel gets its own deterministic grain.
- The **beat check** runs before any rendering: a cut off the grid fails with the offending cuts listed, or is only reported with `--allow-off-beat`.
- **Music:** Task 7's bed at `[compose] loudness_lufs`; the draft is measured again (ebur128).
- **Pass B:** with cues, an ffmpeg with libass (Plan 2c's `libass_ffmpeg()`: `[text] ffmpeg`, then ffmpeg-full, then PATH) burns the ASS with a fonts folder holding only the reel's fonts; without libass compose stops with the install hint, or `--no-text` makes a textless draft. Without cues pass B copies the video stream. The audio is muxed as is: `-shortest` dropped the last video frame against the AAC bed (checked), and the bed is already padded to the exact duration.
- Checks: the textless video and the draft each have exactly the timeline's frame count.
- **Generation:** `reels/<n>/compose/current.json` → `gen-<k>/{video.mp4, music.m4a, text.ass, draft.mp4, compose.json}`. The fingerprint covers reframe outputs, the plan **without** `placed` (so the write-back doesn't invalidate the draft), the look's cube sha256, the track's sha256, the font catalogue, the options and the settings; an unchanged run returns the live report with `cached: true`.
- `compose.json` is the stage's report for Plan 3's QA: clips and pieces, cuts vs beats, loudness, caption reports, safe rect, and whether the duration fits each platform's cap.
- **Verified with ffmpeg-full 9.0.2's libass** (installed on this Mac during planning): the opt-in test checks that text is drawn, only inside the safe zone, and where the layout predicted.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_compose.py`:

```python
import json
import subprocess
from pathlib import Path

import numpy as np
import pytest
from fontfix import make_font
from media import SID, click_track, equirect_clip, needs_ffmpeg
from reelfix import KEY_A, camera_dict, frames_entry, plan_dict, project_with_probe, write_reel

from editz.audio import loudness
from editz.compose import ComposeError, clip_graph, load_draft, rate_filter, run_compose, video_graph
from editz.config import Config, PathsConfig, PlacementConfig, ReframeConfig
from editz.edit import ClipPlan, load_plan
from editz.ffprobe import probe_file
from editz.fonts import add_font
from editz.library import bake_look
from editz.looks import Colour, Eq, Look
from editz.mediainfo import count_frames
from editz.raster import run_bytes
from editz.reframe import run_reframe
from editz.textpreview import FFMPEG_FULL, has_ass_filter
from editz.timeline import reel_timeline

KF = [{"t": 0.0, "yaw": 0.0, "pitch": 0.0, "fov": 80.0}]
FILTERS = b" T.C ass               V->V       Render ASS subtitles onto input video using the libass library.\n"


def cfg_for(tmp_path: Path, **kw) -> Config:
    return Config(paths=PathsConfig(music_dir=tmp_path / "music", luts_dir=tmp_path / "luts",
                                    fonts_dir=tmp_path / "fonts"),
                  reframe=ReframeConfig(width=216, height=384, interp="line", preset="ultrafast"),
                  placement=PlacementConfig(analysis_width=108), **kw)


def test_graphs():
    a = ClipPlan.model_validate_json(json.dumps({"id": "a", "source": SID, "frames": [0, 20]}))
    b = ClipPlan.model_validate_json(json.dumps({"id": "b", "source": SID, "frames": [40, 60],
                                                 "speed": [{"from_s": 4.0, "to_s": 5.0, "speed": 0.5}]}))
    ta, tb = reel_timeline([(a, 10.0, 0, 20), (b, 10.0, 40, 60)], 30, "none", "blend")
    assert clip_graph(0, ta) == ("[0:v]trim=start_frame=0:end_frame=20,setpts=(PTS-STARTPTS)/1,fps=30[q0_0];"
                                 "[q0_0]trim=end_frame=60,tpad=stop_mode=clone:stop=60,trim=end_frame=60,"
                                 "setpts=N/(30*TB)[c0]")
    assert clip_graph(1, tb).startswith("[1:v]split=2[p1_0][p1_1];[p1_0]trim=start_frame=0:end_frame=10,"
                                        "setpts=(PTS-STARTPTS)/0.5,framerate=fps=30[q1_0];")
    assert "[q1_0][q1_1]concat=n=2:v=1:a=0,trim=end_frame=90," in clip_graph(1, tb)
    assert video_graph([ta, tb], "lut3d=file=/l/x.cube").endswith(
        "[c0][c1]concat=n=2:v=1:a=0,lut3d=file=/l/x.cube,format=yuv420p[v]")
    assert video_graph([ta], "").endswith(";[c0]format=yuv420p[v]")
    assert rate_filter("mci", 30).startswith("minterpolate=fps=30:mi_mode=mci")


def reel(tmp_path: Path, clips: list[dict], cfg: Config, **plan_over) -> tuple:
    project = project_with_probe(tmp_path, fps=10.0, duration_s=12.0)
    frames_entry(project, KEY_A, equirect_clip(tmp_path / "eq.mp4"), [(0, 120)])
    track = click_track(tmp_path / "click.mp3", bpm=120, seconds=16)
    plan = plan_dict(clips, **plan_over)
    plan["music"]["track"] = str(track)
    write_reel(project, plan, camera_dict({c["id"]: KF for c in clips}))
    run_reframe(project, 1, cfg)
    return project, track


CLIPS = [{"id": "a", "source": SID, "frames": [0, 20]},
         {"id": "b", "source": SID, "frames": [40, 60], "speed": [{"from_s": 4.0, "to_s": 5.0, "speed": 0.5}]}]


@needs_ffmpeg
def test_compose_draft_frames_cuts_and_loudness(tmp_path: Path):
    cfg = cfg_for(tmp_path)
    project, _ = reel(tmp_path, CLIPS, cfg)
    report = run_compose(project, 1, cfg)
    draft = Path(report["draft"])
    assert (report["frames"], report["duration_s"], report["text"]) == (150, 5.0, "none")
    assert [c["frames"] for c in report["clips"]] == [60, 90]
    assert report["beats"]["ok"] and report["beats"]["cuts"][0]["t"] == 2.0
    assert abs(report["beats"]["cuts"][0]["off_frames"]) <= 1
    assert count_frames(draft) == 150
    info = probe_file(draft)
    assert (info.width, info.height, info.fps) == (216, 384, 30.0)
    assert info.duration_s == pytest.approx(5.0, abs=0.05)
    assert loudness(draft)["lufs"] == pytest.approx(-14.0, abs=1.0) == report["music"]["draft_lufs"]
    assert report["fits"] == {"reels": True, "shorts": True, "tiktok": True}
    assert load_draft(project, 1)[0] == draft.parent


@needs_ffmpeg
def test_compose_reuses_and_refuses_off_beat_cuts(tmp_path: Path):
    cfg = cfg_for(tmp_path)
    project, track = reel(tmp_path, CLIPS, cfg)
    first = run_compose(project, 1, cfg)
    calls = []
    again = run_compose(project, 1, cfg, run=lambda c, t, i=None: calls.append(c) or run_bytes(c, t, i))
    assert again["cached"] and calls == [] and again["draft"] == first["draft"]
    plan = json.loads((project.root / "reels/1/plan.json").read_text())
    plan["clips"][0]["frames"] = [0, 21]  # 2.1 s: ~2.4 frames past the beat librosa puts near 2.02 s
    (project.root / "reels/1/plan.json").write_text(json.dumps(plan))
    plan_cam = json.loads((project.root / "reels/1/camera.json").read_text())
    run_reframe(project, 1, cfg)
    with pytest.raises(ComposeError, match=r"cuts off the beat grid of click.mp3 .*: 2\.1s \(\+2\.\d frames\)"):
        run_compose(project, 1, cfg)
    assert run_compose(project, 1, cfg, allow_off_beat=True)["beats"]["ok"] is False
    assert plan_cam["clips"]["a"]["keyframes"] == KF


@needs_ffmpeg
def test_compose_needs_a_fresh_reframe(tmp_path: Path):
    cfg = cfg_for(tmp_path)
    project, _ = reel(tmp_path, CLIPS, cfg)
    cam = json.loads((project.root / "reels/1/camera.json").read_text())
    cam["clips"]["b"]["keyframes"][0]["yaw"] = 45.0
    (project.root / "reels/1/camera.json").write_text(json.dumps(cam))
    with pytest.raises(ComposeError, match="clip b changed since it was reframed"):
        run_compose(project, 1, cfg)


def _mean_luma(path: Path) -> float:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-frames:v", "1", "-vf", "format=gray",
                          "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    return float(np.frombuffer(raw, np.uint8).mean())


def _set_look(project, name):
    path = project.root / "reels/1/plan.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "look": name}))


@needs_ffmpeg
def test_compose_applies_the_look(tmp_path: Path):
    cfg = cfg_for(tmp_path)
    bake_look(tmp_path / "luts", Look(name="dark", colour=Colour(eq=Eq(brightness=-0.3))), 1.0)
    project, _ = reel(tmp_path, [{"id": "a", "source": SID, "frames": [40, 60]}], cfg)  # the testsrc2 shot
    plain = run_compose(project, 1, cfg)
    plain_luma = _mean_luma(Path(plain["draft"]))
    _set_look(project, "dark")
    graded = run_compose(project, 1, cfg)
    assert graded["look"] == "dark" and graded["fingerprint"] != plain["fingerprint"]
    assert _mean_luma(Path(graded["draft"])) < plain_luma - 20
    _set_look(project, "nope")
    with pytest.raises(ComposeError, match="no look 'nope'"):
        run_compose(project, 1, cfg)


def _fonts(tmp_path: Path) -> None:
    root = tmp_path / "fonts"
    add_font(root, make_font(tmp_path / "D.ttf", family="Test Display", advance=600), ["bold"], ["display"])
    add_font(root, make_font(tmp_path / "B.ttf", family="Test Body", advance=500), ["calm"], ["body"])


TEXT = {"cues": [{"role": "hook", "text": "WATCH THIS", "start_s": 0.0, "end_s": 2.0},
                 {"role": "caption", "text": "slow it down", "start_s": 2.0, "end_s": 5.0}],
        "fonts": {"display": "Test Display", "body": "Test Body"}}


def fake_libass(cmd, timeout, stdin=None):
    """Pretend /opt/libass/ffmpeg has libass: run the real ffmpeg with the ass filter swapped for `null`."""
    if cmd[0] != "/opt/libass/ffmpeg":
        return run_bytes(cmd, timeout, stdin)
    if "-filters" in cmd:
        return 0, FILTERS, ""
    cmd = ["ffmpeg", *cmd[1:]]
    if "-vf" in cmd:
        i = cmd.index("-vf") + 1
        assert cmd[i].startswith("ass=filename=") and ":fontsdir=" in cmd[i]
        cmd[i] = "null"
    return run_bytes(cmd, timeout, stdin)


@needs_ffmpeg
def test_compose_places_text_and_writes_it_back(tmp_path: Path):
    _fonts(tmp_path)
    cfg = cfg_for(tmp_path).model_copy(update={"text": cfg_for(tmp_path).text.model_copy(
        update={"ffmpeg": Path("/opt/libass/ffmpeg")})})
    project, _ = reel(tmp_path, CLIPS, cfg, **TEXT)
    report = run_compose(project, 1, cfg, run=fake_libass)
    assert report["text"] == "rendered" and report["renderer"] == "/opt/libass/ffmpeg"
    hook, cap = report["captions"]
    assert hook["mode"] == cap["mode"] == "auto" and hook["inside_safe_zone"] and cap["inside_safe_zone"]
    ass_text = (Path(report["draft"]).parent / "text.ass").read_text()
    assert "PlayResX: 216" in ass_text and "Style: hook0,Test Display," in ass_text
    plan = load_plan(project.root / "reels/1/plan.json")
    assert plan.cues[0].placed is not None and plan.cues[0].placed.x == pytest.approx(hook["x"], abs=1e-3)
    again = run_compose(project, 1, cfg, run=fake_libass)
    assert again["cached"]  # the write-back doesn't count as a change
    redo = run_compose(project, 1, cfg, replace_text=True, run=fake_libass)
    assert not redo.get("cached") and [c["reused"] for c in redo["captions"]] == [False, False]
    top = run_compose(project, 1, cfg, mode="top", run=fake_libass)
    assert [c["mode"] for c in top["captions"]] == ["top", "top"]


@needs_ffmpeg
def test_compose_without_libass_says_how(tmp_path: Path):
    _fonts(tmp_path)
    cfg = cfg_for(tmp_path).model_copy(update={"text": cfg_for(tmp_path).text.model_copy(
        update={"ffmpeg": Path("/nowhere/ffmpeg")})})
    project, _ = reel(tmp_path, CLIPS, cfg, **TEXT)
    with pytest.raises(ComposeError, match="libass.*--no-text"):
        run_compose(project, 1, cfg)
    report = run_compose(project, 1, cfg, no_text=True)
    assert report["text"] == "skipped" and report["captions"] == []


def _libass() -> str | None:
    for c in (str(FFMPEG_FULL), "ffmpeg"):
        if (Path(c).is_file() or c == "ffmpeg") and has_ass_filter(c):
            return c
    return None


@pytest.mark.libass
@pytest.mark.skipif(_libass() is None, reason="no ffmpeg with libass (brew install ffmpeg-full)")
def test_libass_draws_the_text_inside_the_safe_zone(tmp_path: Path):
    _fonts(tmp_path)
    cfg = cfg_for(tmp_path)
    project, _ = reel(tmp_path, CLIPS, cfg, **TEXT)
    report = run_compose(project, 1, cfg)
    gen = Path(report["draft"]).parent
    x0, y0, x1, y1 = report["safe_rect"]

    def frame(path: Path, t: float) -> np.ndarray:
        raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t}", "-i", str(path), "-frames:v", "1",
                              "-vf", "format=gray", "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
        return np.frombuffer(raw, np.uint8).reshape(384, 216).astype(float)

    diff = np.abs(frame(gen / "draft.mp4", 1.0) - frame(gen / "video.mp4", 1.0))  # the hook, after its pop
    changed = diff > 40
    assert changed.sum() > 50  # text was drawn
    outside = changed.copy()
    outside[y0:y1, x0:x1] = False
    assert outside.sum() == 0  # and only inside the safe zone
    bx0, by0, bx1, by1 = (int(v) for v in report["captions"][0]["box"])
    inside_box = changed[max(0, by0 - 2):by1 + 2, max(0, bx0 - 2):bx1 + 2].sum()
    assert inside_box >= 0.95 * changed.sum()  # where the layout said it would be
```

- [ ] **Step 3: Run them to verify they fail**

Run: `uv run pytest tests/test_compose.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.compose'` (`1 error`).

- [ ] **Step 4: Implement**

Create `editz/compose.py`:

```python
"""editz compose: reframed clips -> speed ramps -> one graded 9:16 video -> captions -> music -> draft.mp4.

Pass A (plain ffmpeg) builds the textless video: every clip's speed pieces are trimmed by frame number,
retimed with setpts, converted to the reel's frame rate (`fps` = repeat/drop, `framerate` = blend neighbouring
frames, `minterpolate` = motion-compensated), then cut to exactly the clip's frame count, so cuts land on exact
frame boundaries; the clips are concatenated and graded with the plan's look (Plan 2c's lut3d + grain +
vignette, seeded per reel). Placement samples this video. The music bed is rendered at the target loudness
(editz.audio). Pass B burns the captions in with an ffmpeg that has libass (Plan 2c's libass_ffmpeg) and muxes
the bed: draft.mp4. Without cues (or with --no-text) pass B copies the video stream.

Before anything is rendered, every cut must sit within [compose] beat_tolerance_frames of the track's beat grid
(Plan 2b's beats, offset by the music start); --allow-off-beat downgrades that to a report.

Outputs are a generation: reels/<n>/compose/current.json -> gen-<k>/{video.mp4, music.m4a, text.ass,
draft.mp4, compose.json}. A run whose inputs are unchanged reuses the live generation.
"""
import hashlib
import json
import os
import tempfile
from pathlib import Path

from editz import generations
from editz.audio import AudioError, loudness, render_bed
from editz.beats import BeatsError, beats_for
from editz.captions import CaptionError, build_captions, subject_lookup
from editz.config import Config, fonts_root, luts_root, music_root
from editz.edit import Point, ReelPlan, save_model
from editz.fonts import catalog_path
from editz.fsutil import read_json, write_json
from editz.grade import AppliedLook, look_filter
from editz.library import LibraryError, cube_path, load_entry
from editz.looks import look_seed
from editz.mediainfo import MediaError, count_frames
from editz.music import MusicError, cache_dir, resolve_track
from editz.platforms import PlatformError, safe_rect, safe_zone_for, select_platforms
from editz.project import Project
from editz.raster import BytesRunner, RasterError, chain, ffmpeg_argv, filter_path, render_to, run_bytes
from editz.reel import load_reel, plan_path, reel_dir, resolve_reel
from editz.reframe import fingerprint as reframe_fingerprint
from editz.reframe import load_reframed
from editz.textpreview import TextError, libass_ffmpeg
from editz.timeline import ClipTiming, check_beats, cut_times, reel_timeline

COMPOSE_VERSION = 1
TIMEOUT = 6 * 3600


class ComposeError(Exception):
    pass


def rate_filter(blend: str, fps: int) -> str:
    if blend == "blend":
        return f"framerate=fps={fps}"
    if blend == "mci":
        return f"minterpolate=fps={fps}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir"
    return f"fps={fps}"


def clip_graph(i: int, t: ClipTiming) -> str:
    """Filter graph for input i (a reframed clip) -> [c<i>]: exactly t.out_frames frames at t.out_fps."""
    n, fps, lines = t.out_frames, t.out_fps, []
    if len(t.pieces) == 1:
        srcs = [f"[{i}:v]"]
    else:
        srcs = [f"[p{i}_{j}]" for j in range(len(t.pieces))]
        lines.append(f"[{i}:v]split={len(t.pieces)}" + "".join(srcs))
    outs = []
    for j, (p, src) in enumerate(zip(t.pieces, srcs)):
        lines.append(f"{src}trim=start_frame={p.start - t.f0}:end_frame={p.end - t.f0},"
                     f"setpts=(PTS-STARTPTS)/{p.speed:g},{rate_filter(p.blend, fps)}[q{i}_{j}]")
        outs.append(f"[q{i}_{j}]")
    head = "".join(outs) + (f"concat=n={len(outs)}:v=1:a=0," if len(outs) > 1 else "")
    lines.append(f"{head}trim=end_frame={n},tpad=stop_mode=clone:stop={n},trim=end_frame={n},"
                 f"setpts=N/({fps}*TB)[c{i}]")
    return ";".join(lines)


def video_graph(timings: list[ClipTiming], look: str) -> str:
    """All clips, concatenated, graded: -> [v]."""
    cat = "".join(f"[c{i}]" for i in range(len(timings)))
    head = cat + (f"concat=n={len(timings)}:v=1:a=0," if len(timings) > 1 else "")
    return ";".join([clip_graph(i, t) for i, t in enumerate(timings)] + [f"{head}{chain(look, 'format=yuv420p')}[v]"])


def video_cmd(clips: list[Path], graph: str, out: Path, fps: int, cfg: Config) -> list[str]:
    inputs = [a for c in clips for a in ("-i", str(c))]
    return ffmpeg_argv(*inputs, "-filter_complex", graph, "-map", "[v]", "-an", "-r", str(fps), "-c:v", "libx264",
                       "-preset", cfg.compose.preset, "-crf", str(cfg.compose.crf), "-pix_fmt", "yuv420p",
                       "-color_range", "tv", "-f", "mp4", str(out))


def draft_cmd(binary: str, video: Path, bed: Path, out: Path, ass_file: Path | None, fonts_dir: Path | None,
              cfg: Config) -> list[str]:
    if ass_file is None:
        vcodec = ["-c:v", "copy"]
    else:
        vf = f"ass=filename={filter_path(ass_file)}:fontsdir={filter_path(fonts_dir)},format=yuv420p"
        vcodec = ["-vf", vf, "-c:v", "libx264", "-preset", cfg.compose.preset, "-crf", str(cfg.compose.draft_crf),
                  "-pix_fmt", "yuv420p", "-color_range", "tv"]
    return ffmpeg_argv("-i", str(video), "-i", str(bed), "-map", "0:v:0", "-map", "1:a:0", *vcodec, "-c:a", "copy",
                       "-movflags", "+faststart", "-f", "mp4", str(out), binary=binary)


def compose_base(project: Project, reel: int) -> Path:
    return reel_dir(project, reel) / "compose"


def load_draft(project: Project, reel: int) -> tuple[Path, dict]:
    """(live compose generation, its compose.json)."""
    gen = generations.current(compose_base(project, reel))
    if gen is None or not (gen / "compose.json").is_file() or not (gen / "draft.mp4").is_file():
        raise ComposeError(f"reel {reel} has no draft; run `editz compose {project.name} --reel {reel}`")
    return gen, read_json(gen / "compose.json")


def _sha(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _file_sha(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16] if path.is_file() else None


def _look(project: Project, plan: ReelPlan, cfg: Config) -> tuple[AppliedLook | None, str | None]:
    if plan.look is None:
        return None, None
    try:
        entry = load_entry(luts_root(cfg), plan.look)
        cube = cube_path(luts_root(cfg), plan.look)
    except LibraryError as e:
        raise ComposeError(str(e)) from e
    seed = look_seed(plan.look, salt=f"{project.name}/reel-{plan.reel}")
    return AppliedLook(plan.look, cube, entry.look.finish, seed), entry.cube_sha256


def run_compose(project: Project, reel: int, cfg: Config, mode: str | Point | None = None, replace_text: bool = False,
                no_text: bool = False, allow_off_beat: bool = False, force: bool = False,
                run: BytesRunner = run_bytes) -> dict:
    plan, camera = load_reel(project, reel)
    inputs = resolve_reel(project, plan, camera)
    rgen, rmeta = load_reframed(project, reel)
    for inp in inputs:
        cid = inp.clip.id
        meta = rmeta["clips"].get(cid)
        if meta is None or meta["fingerprint"] != reframe_fingerprint(inp, camera.clips[cid], cfg.reframe):
            raise ComposeError(f"clip {cid} changed since it was reframed; run `editz reframe {project.name} "
                               f"--reel {reel}`")
    size = (rmeta["width"], rmeta["height"])
    timings = reel_timeline([(i.clip, i.fps, i.f0, i.f1) for i in inputs], plan.fps, cfg.compose.base_blend,
                            cfg.compose.slow_blend)
    frames = sum(t.out_frames for t in timings)
    duration = frames / plan.fps
    try:
        track = resolve_track(music_root(cfg), plan.music.track)
        info = beats_for(track, cache_dir(music_root(cfg)))
        names = select_platforms(cfg, platforms=",".join(plan.platforms) or None, platform=plan.platform)
    except (MusicError, BeatsError, PlatformError) as e:
        raise ComposeError(str(e)) from e
    beats_ok, cuts = check_beats(cut_times(timings), info.beats, plan.music.start_s, plan.fps,
                                 cfg.compose.beat_tolerance_frames)
    if not beats_ok and not allow_off_beat:
        off = ", ".join(f"{c.t:g}s ({c.off_frames:+g} frames)" for c in cuts
                        if abs(c.off_frames) > cfg.compose.beat_tolerance_frames)
        raise ComposeError(f"cuts off the beat grid of {track.name} (start {plan.music.start_s:g}s, "
                           f"{info.bpm:g} BPM): {off}; fix the clip in/out points or pass --allow-off-beat")
    rect = safe_rect(safe_zone_for(cfg, names), *size)
    applied, cube_sha = _look(project, plan, cfg)
    look = look_filter(applied)
    text = "none" if not plan.cues else ("skipped" if no_text else "rendered")
    video_fp = _sha({"v": COMPOSE_VERSION, "clips": {c: m["fingerprint"] for c, m in rmeta["clips"].items()},
                     "timings": [[t.clip_id, t.out_frames, [vars(p) for p in t.pieces]] for t in timings],
                     "look": [plan.look, cube_sha, applied.seed if applied else None], "fps": plan.fps,
                     "compose": cfg.compose.model_dump(mode="json")})
    unplaced = plan.model_copy(update={"cues": [c.model_copy(update={"placed": None}) for c in plan.cues]})
    fp = _sha({"video": video_fp, "plan": unplaced.model_dump(mode="json"), "music": info.sha256,
               "fonts": _file_sha(catalog_path(fonts_root(cfg))), "mode": mode.model_dump() if isinstance(mode, Point)
               else mode, "text": text, "platforms": names, "rect": [rect.x0, rect.y0, rect.x1, rect.y1],
               "placement": cfg.placement.model_dump(mode="json"), "min_contrast": cfg.text.min_contrast})
    base = compose_base(project, reel)
    live = generations.current(base)
    if live and not force and not replace_text and (live / "draft.mp4").is_file() and (live / "compose.json").is_file():
        old = read_json(live / "compose.json")
        if old.get("fingerprint") == fp:
            return {**old, "cached": True}
    binary = "ffmpeg"
    if text == "rendered":
        try:
            binary = libass_ffmpeg(cfg.text.ffmpeg, run)
        except TextError as e:
            raise ComposeError(f"{e}; or pass --no-text for a draft without text") from e
    gen = generations.new(base)
    try:
        video = gen / "video.mp4"
        clip_files = [rgen / rmeta["clips"][i.clip.id]["file"] for i in inputs]
        graph = video_graph(timings, look)
        try:
            render_to(video, lambda t: video_cmd(clip_files, graph, t, plan.fps, cfg), run, timeout=TIMEOUT)
            got = count_frames(video, run)
        except (RasterError, MediaError) as e:
            raise ComposeError(f"compose video failed: {e}") from e
        if got != frames:
            raise ComposeError(f"compose video has {got} frames, the timeline {frames}")
        bed = gen / "music.m4a"
        try:
            audio = render_bed(track, plan.music, duration, bed, cfg.compose.loudness_lufs, cfg.compose.true_peak_db,
                               cfg.compose.audio_kbps, run)
        except AudioError as e:
            raise ComposeError(str(e)) from e
        captions = None
        if text == "rendered":
            subjects = subject_lookup(project, camera, inputs, timings, size)
            try:
                captions = build_captions(plan, cfg, fonts_root(cfg), video, video_fp, duration, rect, size,
                                          subjects, mode, replace_text, run)
            except CaptionError as e:
                raise ComposeError(str(e)) from e
            (gen / "text.ass").write_text(captions.ass)
        draft = gen / "draft.mp4"
        with tempfile.TemporaryDirectory(prefix="editz-compose-") as tmp:
            ass_file = fonts_dir = None
            if captions is not None:
                ass_file = Path(tmp) / "text.ass"
                ass_file.write_text(captions.ass)
                fonts_dir = Path(tmp) / "fonts"
                fonts_dir.mkdir()
                for k, f in enumerate(captions.fonts):  # only the fonts this reel uses (Plan 2c's rule)
                    os.symlink(f, fonts_dir / f"f{k}{f.suffix.lower()}")
            try:
                render_to(draft, lambda t: draft_cmd(binary, video, bed, t, ass_file, fonts_dir, cfg), run,
                          timeout=TIMEOUT)
                got = count_frames(draft, run)
                measured = loudness(draft, run)
            except (RasterError, MediaError, AudioError) as e:
                raise ComposeError(f"draft failed: {e}") from e
        if got != frames:
            raise ComposeError(f"draft has {got} frames, the timeline {frames}")
        report = {
            "version": COMPOSE_VERSION, "reel": reel, "fingerprint": fp, "video_fingerprint": video_fp,
            "draft": str(draft), "fps": plan.fps, "frames": frames, "duration_s": round(duration, 4),
            "size": list(size), "look": plan.look, "text": text, "renderer": binary,
            "clips": [{"id": t.clip_id, "start_s": round(t.start_s, 4), "end_s": round(t.end_s, 4),
                       "frames": t.out_frames, "pieces": [vars(p) for p in t.pieces]} for t in timings],
            "beats": {"ok": beats_ok, "track": track.name, "bpm": info.bpm, "start_s": plan.music.start_s,
                      "cuts": [vars(c) for c in cuts]},
            "music": {**audio, "track": str(track), "track_sha256": info.sha256, "draft_lufs": measured["lufs"],
                      "draft_true_peak": measured["true_peak"],
                      "short_by_s": round(max(0.0, plan.music.start_s + duration - info.duration_s), 3)},
            "platforms": names, "safe_rect": [rect.x0, rect.y0, rect.x1, rect.y1],
            "fits": {n: duration <= cfg.platforms[n].max_duration_s for n in names},
            "captions": captions.items if captions else [],
        }
        write_json(gen / "compose.json", report)
        generations.commit(base, gen)
    except BaseException:
        generations.discard(gen)
        raise
    if captions is not None and captions.placed:
        for idx, placed in captions.placed.items():
            plan.cues[idx].placed = placed
        save_model(plan_path(project, reel), plan)
    return report
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_compose.py -q`
Expected: PASS (`8 passed`). With no libass ffmpeg on the machine, the libass test skips: one fewer passed, one more skipped.

- [ ] **Step 6: Commit**

```bash
git add tests/test_compose.py editz/compose.py
git commit -m "feat: editz compose core: speed ramps, look, captions, music, draft"
```

---

### Task 11: `export`: per-platform files, silent twins, audio cue, conformance checks

**Files:**
- Create: `editz/export.py`
- Test: `tests/test_export.py`

- [ ] **Step 1: Decisions**

- One H.264 encode per platform from the draft, with the preset's level, bitrate, closed GOP (`-g` = `-keyint_min` = fps × gop_s, `-sc_threshold 0`, `-flags +cgop`, 2 B-frames), BT.709 tags, AAC-LC at the preset's bitrate and `+faststart`. The draft is scaled / re-timed only if the preset's size or fps differs.
- Audio keeps the draft's loudness when the targets match and is re-normalised (`audio.renormalise`, two-pass) when they don't.
- `<name>_silent.mp4` is a stream copy of the platform file without audio; `audio_cue.txt` names the track (catalogue title/artist when the id is in music.json), the start offset, length and BPM, with the instruction to add the sound in the app.
- A draft longer than a selected platform's cap fails before encoding; `--platforms` / `--platform` select targets (default: the plan's, else reels, shorts, tiktok).
- **Every file is checked with ffprobe** before the generation is published: codec H.264 + profile High, the level (41 for 4.1), size, `yuv420p`, `avg_frame_rate` and `r_frame_rate` = fps/1, duration within one frame of the draft and under the cap, `moov` before `mdat` (top-level MP4 atoms are read directly; `+faststart` gives `ftyp moov free mdat`), and AAC-LC 48 kHz stereo at the target ±1 LU, or no audio at all for the silent twin. Checked: tiny ultrafast clips report Constrained Baseline, the real preset (medium, `-profile:v high`) reports High, level 41.
- **Generation:** `reels/<n>/final/current.json` → `gen-<k>/{reels.mp4, reels_silent.mp4, …, audio_cue.txt, export.json}`; an unchanged run is cached.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_export.py`:

```python
import struct
from pathlib import Path

import pytest
from media import SID, click_track, equirect_clip, needs_ffmpeg
from reelfix import KEY_A, camera_dict, frames_entry, plan_dict, project_with_probe, write_reel

from editz.compose import run_compose
from editz.config import Config, PathsConfig, PlacementConfig, PlatformConfig, ReframeConfig, SafeZone
from editz.export import ExportError, atoms, export_cmd, faststart, gop, run_export, video_filter
from editz.mediainfo import count_frames, ffprobe_json
from editz.reframe import run_reframe

KF = [{"t": 0.0, "yaw": 0.0, "pitch": 0.0, "fov": 80.0}]
ZONE = SafeZone(top=0.1, bottom=0.1, left=0.1, right=0.1)


def test_atoms_and_faststart(tmp_path: Path):
    def box(kind: bytes, payload: bytes = b"") -> bytes:
        return struct.pack(">I4s", 8 + len(payload), kind) + payload

    good, bad = tmp_path / "good.mp4", tmp_path / "bad.mp4"
    good.write_bytes(box(b"ftyp", b"isom") + box(b"moov", b"x" * 20) + box(b"mdat", b"y" * 50))
    bad.write_bytes(box(b"ftyp", b"isom") + box(b"mdat", b"y" * 50) + box(b"moov", b"x" * 20))
    assert atoms(good) == ["ftyp", "moov", "mdat"] and faststart(good) and not faststart(bad)
    big = tmp_path / "big.mp4"  # a 64-bit size box
    big.write_bytes(box(b"ftyp") + struct.pack(">I4sQ", 1, b"mdat", 16 + 4) + b"zzzz" + box(b"moov"))
    assert atoms(big) == ["ftyp", "mdat", "moov"]


def test_export_command():
    p = PlatformConfig(safe_zone=ZONE)
    assert gop(p) == 15 and gop(PlatformConfig(safe_zone=ZONE, fps=25, gop_s=2)) == 50
    assert video_filter((1080, 1920), 30, p) == "format=yuv420p"
    assert video_filter((216, 384), 25, p) == "scale=1080:1920:flags=lanczos,setsar=1,fps=30,format=yuv420p"
    cmd = export_cmd(Path("d.mp4"), Path("o.mp4"), p, (1080, 1920), 30, None)
    for pair in (("-profile:v", "high"), ("-level:v", "4.1"), ("-b:v", "12000k"), ("-maxrate", "18000k"),
                 ("-bufsize", "24000k"), ("-g", "15"), ("-bf", "2"), ("-b:a", "192k"), ("-ar", "48000"),
                 ("-movflags", "+faststart")):
        assert cmd[cmd.index(pair[0]) + 1] == pair[1], pair
    assert "0:a:0" in cmd  # the draft's own (already normalised) music
    cmd = export_cmd(Path("d.mp4"), Path("o.mp4"), p, (1080, 1920), 30, Path("a.m4a"))
    assert cmd[cmd.index("-i", cmd.index("-i") + 1) + 1] == "a.m4a" and "1:a:0" in cmd


def _drafted(tmp_path: Path, **cfg_over) -> tuple:
    cfg = Config(paths=PathsConfig(music_dir=tmp_path / "music", luts_dir=tmp_path / "luts",
                                   fonts_dir=tmp_path / "fonts"),
                 reframe=ReframeConfig(interp="line", preset="ultrafast"),
                 placement=PlacementConfig(analysis_width=108), **cfg_over)
    project = project_with_probe(tmp_path, fps=10.0, duration_s=12.0)
    frames_entry(project, KEY_A, equirect_clip(tmp_path / "eq.mp4"), [(0, 120)])
    plan = plan_dict([{"id": "a", "source": SID, "frames": [0, 20]}, {"id": "b", "source": SID, "frames": [40, 60]}])
    plan["music"]["track"] = str(click_track(tmp_path / "click.mp3", bpm=120, seconds=16))
    write_reel(project, plan, camera_dict({"a": KF, "b": KF}))
    run_reframe(project, 1, cfg)
    run_compose(project, 1, cfg)
    return project, cfg


@needs_ffmpeg
def test_export_all_three_platforms(tmp_path: Path):
    project, cfg = _drafted(tmp_path)
    result = run_export(project, 1, cfg)
    gen = Path(result["dir"])
    assert sorted(p.name for p in gen.iterdir() if not p.name.startswith(".")) == [
        "audio_cue.txt", "export.json", "reels.mp4", "reels_silent.mp4", "shorts.mp4", "shorts_silent.mp4",
        "tiktok.mp4", "tiktok_silent.mp4"]
    for name in ("reels", "shorts", "tiktok"):
        checks = result["platforms"][name]["checks"]
        assert all(c["ok"] for c in checks["file"].values()) and all(c["ok"] for c in checks["silent"].values())
        assert checks["file"]["loudness"]["got"] == pytest.approx(-14.0, abs=1.0)
        assert count_frames(gen / f"{name}.mp4") == 120 == count_frames(gen / f"{name}_silent.mp4")
    video = next(s for s in ffprobe_json(gen / "reels.mp4")["streams"] if s["codec_type"] == "video")
    assert (video["profile"], video["level"], video["avg_frame_rate"], video["pix_fmt"]) == ("High", 41, "30/1",
                                                                                           "yuv420p")
    cue = (gen / "audio_cue.txt").read_text()
    assert "track: click" in cue and "start: 0.000 s into the track" in cue and "length: 4.000 s" in cue
    again = run_export(project, 1, cfg)
    assert again["cached"] and again["dir"] == result["dir"]


@needs_ffmpeg
def test_export_one_custom_platform(tmp_path: Path):
    square = PlatformConfig(safe_zone=ZONE, width=720, height=1280, fps=25, loudness_lufs=-16.0,
                            filename="vertical-25")
    project, cfg = _drafted(tmp_path, platforms={"custom": square})
    result = run_export(project, 1, cfg, platform="custom")
    (entry,) = result["platforms"].values()
    gen = Path(result["dir"])
    assert entry["file"] == "vertical-25.mp4" and count_frames(gen / "vertical-25.mp4") == 100
    assert entry["checks"]["file"]["loudness"]["got"] == pytest.approx(-16.0, abs=1.0)
    assert entry["checks"]["file"]["size"]["got"] == "720x1280"


@needs_ffmpeg
def test_export_refuses_a_draft_over_the_cap(tmp_path: Path):
    project, cfg = _drafted(tmp_path, platforms={"tiktok": {"max_duration_s": 3.0}})
    with pytest.raises(ExportError, match=r"longer than the cap of tiktok \(3s\)"):
        run_export(project, 1, cfg)
    assert run_export(project, 1, cfg, platforms="reels,shorts")["platforms"].keys() == {"reels", "shorts"}


def test_export_needs_a_draft(tmp_path: Path):
    project = project_with_probe(tmp_path)
    write_reel(project, plan_dict([{"id": "a", "source": SID, "frames": [0, 20]}]), camera_dict({"a": KF}))
    with pytest.raises(ExportError, match="no draft"):
        run_export(project, 1, Config())
```

- [ ] **Step 3: Run them to verify they fail**

Run: `uv run pytest tests/test_export.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.export'` (`1 error`).

- [ ] **Step 4: Implement**

Create `editz/export.py`:

```python
"""editz export: the draft -> one upload-ready MP4 per platform, a silent twin of each, and the audio cue.

Each platform's [platforms.<name>] preset (Plan 2c's table, extended here) sets the size, frame rate, H.264
High level and bitrate, closed GOP, AAC bitrate, loudness target and file name. Video is re-encoded once per
platform (scaled / re-timed only if the preset differs from the draft); the music keeps the draft's
loudness when the targets match (re-encoded at the preset's AAC bitrate) and is re-normalised (two-pass
loudnorm) when they don't. `<name>_silent.mp4` is the same video stream with no audio, for attaching the
track inside the app; `audio_cue.txt` says which track and from where.

Every file is checked with ffprobe before the generation is published: H.264 High at the preset's level,
yuv420p, size, constant frame rate, duration within one frame of the draft and under the platform's cap,
`moov` before `mdat` (+faststart), AAC-LC 48 kHz stereo at the target loudness +-1 LU, or no audio at all.

Layout: reels/<n>/final/current.json -> gen-<k>/{<name>.mp4, <name>_silent.mp4, audio_cue.txt, export.json}.
"""
import hashlib
import json
import struct
from pathlib import Path

from editz import generations
from editz.audio import AudioError, loudness, renormalise
from editz.compose import ComposeError, load_draft
from editz.config import Config, PlatformConfig, music_root
from editz.fsutil import write_json
from editz.mediainfo import MediaError, ffprobe_json
from editz.music import load_catalog
from editz.platforms import PlatformError, select_platforms
from editz.project import Project
from editz.raster import BytesRunner, RasterError, chain, ffmpeg_argv, render_to, run_bytes
from editz.reel import load_reel, reel_dir

EXPORT_VERSION = 1
TIMEOUT = 6 * 3600
LOUDNESS_TOLERANCE = 1.0  # LU


class ExportError(Exception):
    pass


def gop(p: PlatformConfig) -> int:
    return max(1, round(p.fps * p.gop_s))


def video_args(p: PlatformConfig) -> list[str]:
    k = p.video_kbps
    return ["-c:v", "libx264", "-preset", "medium", "-profile:v", "high", "-level:v", p.level,
            "-b:v", f"{k}k", "-maxrate", f"{k * 3 // 2}k", "-bufsize", f"{k * 2}k",
            "-g", str(gop(p)), "-keyint_min", str(gop(p)), "-sc_threshold", "0", "-bf", "2", "-flags", "+cgop",
            "-pix_fmt", "yuv420p", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
            "-color_range", "tv"]


def video_filter(size: tuple[int, int], fps: int, p: PlatformConfig) -> str:
    return chain(f"scale={p.width}:{p.height}:flags=lanczos,setsar=1" if size != (p.width, p.height) else "",
                 f"fps={p.fps}" if fps != p.fps else "", "format=yuv420p")


def export_cmd(draft: Path, out: Path, p: PlatformConfig, size: tuple[int, int], fps: int,
               audio: Path | None) -> list[str]:
    inputs = ["-i", str(draft)] + (["-i", str(audio)] if audio else [])
    amap = "1:a:0" if audio else "0:a:0"
    return ffmpeg_argv(*inputs, "-map", "0:v:0", "-map", amap, "-vf", video_filter(size, fps, p), *video_args(p),
                       "-c:a", "aac", "-b:a", f"{p.audio_kbps}k", "-ar", "48000", "-ac", "2",
                       "-movflags", "+faststart", "-f", "mp4", str(out))


def silent_cmd(src: Path, out: Path) -> list[str]:
    return ffmpeg_argv("-i", str(src), "-map", "0:v:0", "-c", "copy", "-an", "-movflags", "+faststart", "-f", "mp4",
                       str(out))


def atoms(path: Path) -> list[str]:
    """Top-level MP4 box types in file order."""
    out = []
    with path.open("rb") as f:
        while True:
            head = f.read(8)
            if len(head) < 8:
                break
            size, kind = struct.unpack(">I4s", head)
            skip = size - 8
            if size == 1:
                skip = struct.unpack(">Q", f.read(8))[0] - 16
            out.append(kind.decode("latin-1"))
            if size == 0 or skip < 0:
                break
            f.seek(skip, 1)
    return out


def faststart(path: Path) -> bool:
    a = atoms(path)
    return "moov" in a and "mdat" in a and a.index("moov") < a.index("mdat")


def check(path: Path, p: PlatformConfig, duration_s: float, silent: bool, run: BytesRunner = run_bytes) -> dict:
    """ffprobe the file against the preset: {check: {"ok", "got"}}."""
    try:
        info = ffprobe_json(path, run)
    except MediaError as e:
        raise ExportError(str(e)) from e
    v = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), {})
    a = [s for s in info.get("streams", []) if s.get("codec_type") == "audio"]
    dur = float(info.get("format", {}).get("duration", 0))
    level = round(float(p.level) * 10)
    got = {
        "codec": (v.get("codec_name") == "h264" and v.get("profile") == "High",
                  f"{v.get('codec_name')} {v.get('profile')}"),
        "level": (v.get("level") == level, v.get("level")),
        "size": ((v.get("width"), v.get("height")) == (p.width, p.height), f"{v.get('width')}x{v.get('height')}"),
        "pix_fmt": (v.get("pix_fmt") == "yuv420p", v.get("pix_fmt")),
        "fps": (v.get("avg_frame_rate") == f"{p.fps}/1" and v.get("r_frame_rate") == f"{p.fps}/1",
                v.get("avg_frame_rate")),
        "duration": (abs(dur - duration_s) <= 1 / p.fps + 0.03 and dur <= p.max_duration_s, round(dur, 3)),
        "faststart": (faststart(path), " ".join(atoms(path))),
    }
    if silent:
        got["audio"] = (not a, f"{len(a)} audio stream(s)")
    else:
        s = a[0] if a else {}
        got["audio"] = ((len(a), s.get("codec_name"), s.get("profile"), s.get("sample_rate"), s.get("channels"))
                        == (1, "aac", "LC", "48000", 2), f"{s.get('codec_name')} {s.get('sample_rate')} Hz "
                                                         f"{s.get('channels')} ch")
        try:
            lufs = loudness(path, run)["lufs"] if a else None
        except AudioError as e:
            raise ExportError(str(e)) from e
        got["loudness"] = (lufs is not None and abs(lufs - p.loudness_lufs) <= LOUDNESS_TOLERANCE, lufs)
    return {k: {"ok": bool(ok), "got": g} for k, (ok, g) in got.items()}


def audio_cue(plan, music_dir: Path, draft_report: dict) -> str:
    m = draft_report["music"]
    track = load_catalog(music_dir).find(plan.music.track)
    if track is not None:
        title = track.title + (f" - {track.artist}" if track.artist else "")
    else:
        title = Path(m["track"]).stem
    lines = [f"editz audio cue: reel {plan.reel}",
             f"track: {title}",
             f"id: {plan.music.track}",
             f"file: {m['track']}",
             f"start: {plan.music.start_s:.3f} s into the track",
             f"length: {draft_report['duration_s']:.3f} s",
             f"bpm: {draft_report['beats']['bpm']:g}",
             "",
             "Post a *_silent.mp4 and add this sound in the app starting at the offset above: the cuts sit on its "
             "beats, and an in-app sound counts towards the trend."]
    return "\n".join(lines) + "\n"


def final_base(project: Project, reel: int) -> Path:
    return reel_dir(project, reel) / "final"


def run_export(project: Project, reel: int, cfg: Config, platforms: str | None = None, platform: str | None = None,
               force: bool = False, run: BytesRunner = run_bytes) -> dict:
    plan, _ = load_reel(project, reel)
    try:
        draft_dir, report = load_draft(project, reel)
    except ComposeError as e:
        raise ExportError(str(e)) from e
    draft = draft_dir / "draft.mp4"
    try:
        if platforms or platform:
            names = select_platforms(cfg, platforms=platforms, platform=platform)
        else:
            names = select_platforms(cfg, platforms=",".join(plan.platforms) or None, platform=plan.platform)
    except PlatformError as e:
        raise ExportError(str(e)) from e
    duration = report["duration_s"]
    too_long = [f"{n} ({cfg.platforms[n].max_duration_s:g}s)" for n in names
                if duration > cfg.platforms[n].max_duration_s]
    if too_long:
        raise ExportError(f"the draft is {duration:g}s, longer than the cap of {', '.join(too_long)}; shorten the plan")
    stems = {n: cfg.platforms[n].filename or n for n in names}
    if len(set(stems.values())) != len(stems):
        raise ExportError(f"two platforms would write the same file name: {stems}")
    presets = {n: cfg.platforms[n].model_dump(mode="json") for n in names}
    blob = json.dumps({"v": EXPORT_VERSION, "draft": report["fingerprint"], "presets": presets,
                       "music": plan.music.model_dump(mode="json")}, sort_keys=True)
    fp = hashlib.sha256(blob.encode()).hexdigest()[:16]
    base = final_base(project, reel)
    live = generations.current(base)
    if live and not force and (live / "export.json").is_file():
        old = json.loads((live / "export.json").read_text())
        if old.get("fingerprint") == fp and all((live / f).is_file() for e in old["platforms"].values()
                                                for f in (e["file"], e["silent"])):
            return {**old, "cached": True}
    gen = generations.new(base)
    try:
        out: dict = {}
        size, fps = tuple(report["size"]), report["fps"]
        target = report["music"]["target_lufs"]
        for n in names:
            p = cfg.platforms[n]
            audio = None
            if abs(p.loudness_lufs - target) > 0.05:
                audio = gen / f".{stems[n]}.audio.m4a"
                try:
                    renormalise(draft, audio, p.loudness_lufs, p.true_peak_db, p.audio_kbps, run)
                except AudioError as e:
                    raise ExportError(str(e)) from e
            file, silent = gen / f"{stems[n]}.mp4", gen / f"{stems[n]}_silent.mp4"
            try:
                render_to(file, lambda t: export_cmd(draft, t, p, size, fps, audio), run, timeout=TIMEOUT)
                render_to(silent, lambda t: silent_cmd(file, t), run, timeout=TIMEOUT)
            except RasterError as e:
                raise ExportError(f"export for {n} failed: {e}") from e
            if audio:
                audio.unlink()
            checks = {"file": check(file, p, duration, False, run), "silent": check(silent, p, duration, True, run)}
            bad = [f"{which}.{k}: {v['got']}" for which, c in checks.items() for k, v in c.items() if not v["ok"]]
            if bad:
                raise ExportError(f"{n}: the export doesn't meet its preset: {'; '.join(bad)}")
            out[n] = {"file": file.name, "silent": silent.name, "checks": checks}
        (gen / "audio_cue.txt").write_text(audio_cue(plan, music_root(cfg), report))
        result = {"version": EXPORT_VERSION, "reel": reel, "fingerprint": fp, "draft": str(draft),
                  "duration_s": duration, "platforms": out, "audio_cue": "audio_cue.txt", "dir": str(gen)}
        write_json(gen / "export.json", result)
        generations.commit(base, gen)
    except BaseException:
        generations.discard(gen)
        raise
    return result
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_export.py -q`
Expected: PASS (`6 passed`)

- [ ] **Step 6: Commit**

```bash
git add tests/test_export.py editz/export.py
git commit -m "feat: editz export core: platform presets, silent twins, audio cue, ffprobe checks"
```

---

### Task 12: CLI: `editz schema`, `reframe`, `compose`, `export`

**Files:**
- Create: `editz/cli_reel.py`
- Modify: `editz/cli.py` (one line at the end)
- Modify: `config.toml` (commented keys)
- Test: `tests/test_cli_reel.py`

- [ ] **Step 1: Decisions**

- The edit commands live in `editz/cli_reel.py` and register on `editz.cli.app`; `cli.py` only gains one import at its end. This avoids editing `cli.py`'s import block, which Plans 2b and 2c both rewrite.
- Each stage records `status/<reel>/<stage>.status.json` with Plan 2a's `stage()`: `skipped` when every output is up to date, `failed` with the one-line error otherwise.
- `--reel N` (default 1). compose: `--captions auto|top|middle|bottom|x,y`, `--replace-text`, `--no-text`, `--allow-off-beat`, `--force`. export: `--platforms a,b` or `--platform x`, `--force`.

- [ ] **Step 2: Write the failing tests**

Create `tests/test_cli_reel.py`:

```python
import json
from pathlib import Path

import pytest
from media import SID, cli_new, click_track, equirect_clip, needs_ffmpeg, write_probe
from reelfix import KEY_A, camera_dict, frames_entry, plan_dict, write_reel
from typer.testing import CliRunner

import editz.config as config_mod
from editz.cli import app
from editz.cli_reel import parse_captions
from editz.edit import Point
from editz.project import load_project

runner = CliRunner()
KF = [{"t": 0.0, "yaw": 0.0, "pitch": 0.0, "fov": 80.0}]


def test_schema_command(tmp_path: Path):
    r = runner.invoke(app, ["schema", "plan"])
    assert r.exit_code == 0 and json.loads(r.output)["properties"]["version"]["const"] == 1
    r = runner.invoke(app, ["schema", "camera", "--out", str(tmp_path / "c.json")])
    assert r.exit_code == 0 and "CameraPath" in json.loads((tmp_path / "c.json").read_text())["$defs"]
    r = runner.invoke(app, ["schema", "nope"])
    assert r.exit_code == 1 and "unknown schema 'nope'" in r.output


def test_parse_captions():
    assert parse_captions("top") == "top" and parse_captions(None) is None
    assert parse_captions("0.5,0.25") == Point.model_validate_json('{"x": 0.5, "y": 0.25}')
    with pytest.raises(Exception):
        parse_captions("left")


def test_stage_errors_are_one_line(tmp_path: Path):
    cli_new(tmp_path)
    r = runner.invoke(app, ["reframe", "trip"])
    assert r.exit_code == 1 and "no plan for reel 1" in r.output
    r = runner.invoke(app, ["compose", "trip", "--reel", "2"])
    assert r.exit_code == 1 and "no plan for reel 2" in r.output
    status = json.loads((config_mod.REPO_ROOT / "projects/trip/status/2/compose.status.json").read_text())
    assert status["status"] == "failed"


@needs_ffmpeg
def test_reframe_compose_export_through_the_cli(tmp_path: Path):
    root = cli_new(tmp_path)
    config_mod.REPO_ROOT.joinpath("config.toml").write_text(
        f'[paths]\nmusic_dir = "{tmp_path / "music"}"\nfonts_dir = "{tmp_path / "fonts"}"\n'
        '[reframe]\nwidth = 216\nheight = 384\ninterp = "line"\npreset = "ultrafast"\n')
    project = load_project(root.parent, "trip")
    write_probe(project, fps=10.0, duration_s=12.0)
    frames_entry(project, KEY_A, equirect_clip(tmp_path / "eq.mp4"), [(0, 120)])
    plan = plan_dict([{"id": "a", "source": SID, "frames": [0, 20]}, {"id": "b", "source": SID, "frames": [40, 60]}])
    plan["music"]["track"] = str(click_track(tmp_path / "click.mp3", seconds=16))
    write_reel(project, plan, camera_dict({"a": KF, "b": KF}))
    r = runner.invoke(app, ["reframe", "trip"])
    assert r.exit_code == 0, r.output
    assert "a: 20 frames @ 10 fps (fixed view) -> " in r.output
    r = runner.invoke(app, ["compose", "trip"])
    assert r.exit_code == 0, r.output
    assert "2 clip(s), 120 frames, 4 s @ 30 fps; 1 cut(s) on the beat; music " in r.output
    r = runner.invoke(app, ["export", "trip", "--platforms", "reels,tiktok"])
    assert r.exit_code == 0, r.output
    assert "reels: " in r.output and "tiktok: " in r.output and "shorts" not in r.output
    r = runner.invoke(app, ["export", "trip", "--platforms", "reels,tiktok"])
    status = json.loads((root / "status/1/export.status.json").read_text())
    assert r.exit_code == 0 and status["status"] == "skipped"
```

- [ ] **Step 3: Run them to verify they fail**

Run: `uv run pytest tests/test_cli_reel.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'editz.cli_reel'` (`1 error`).

- [ ] **Step 4: Implement**

Create `editz/cli_reel.py`:

```python
"""CLI for the edit (Plan 2d): `editz schema`, `editz reframe`, `editz compose`, `editz export`.

Registered on editz.cli's app (cli.py imports this module at its end), so the edit commands live apart from the
analysis ones. Each stage records status/<reel>/<stage>.status.json (Plan 2a) and prints one line per output.
"""
import json
from pathlib import Path
from typing import Annotated

import typer

from editz.cli import ForceOpt, ProjectArg, _fail, _project, app
from editz.compose import ComposeError, run_compose
from editz.edit import SCHEMAS, EditError, Point, schema
from editz.export import ExportError, run_export
from editz.project import ProjectError
from editz.reel import ReelError
from editz.reframe import ReframeError, run_reframe
from editz.status import stage

ReelOpt = Annotated[int, typer.Option("--reel", min=1, help="Reel number (reels/<n>/).")]
ERRORS = (ReelError, ReframeError, ComposeError, ExportError, EditError, ProjectError)


@app.command("schema")
def schema_cmd(
    name: Annotated[str, typer.Argument(help=f"One of: {', '.join(sorted(SCHEMAS))}.")],
    out: Annotated[Path | None, typer.Option("--out", help="Write to a file instead of stdout.")] = None,
) -> None:
    """Print the JSON Schema of plan.json or camera.json (what the agents must emit)."""
    try:
        text = json.dumps(schema(name), indent=2) + "\n"
    except EditError as e:
        raise _fail(str(e)) from e
    if out is None:
        typer.echo(text, nl=False)
    else:
        out.write_text(text)
        typer.echo(f"wrote {out}")


@app.command()
def reframe(project_name: ProjectArg, reel: ReelOpt = 1, force: ForceOpt = False) -> None:
    """Stitched frames -> 9:16 clips steered by camera.json -> reels/<n>/reframe/."""
    cfg, project = _project(project_name)
    try:
        with stage(project.root, "reframe", reel=reel) as run:
            clips = run_reframe(project, reel, cfg, force=force)
            if all(c.reused for c in clips):
                run.skip("every clip is up to date")
    except ERRORS as e:
        raise _fail(str(e)) from e
    for c in clips:
        how = "reused" if c.reused else (f"{c.commands} camera command(s)" if c.commands else "fixed view")
        typer.echo(f"{c.id}: {c.frames} frames @ {c.fps:g} fps ({how}) -> {c.file}")


def parse_captions(text: str | None) -> str | Point | None:
    """--captions auto|top|middle|bottom|<x>,<y>"""
    if text is None:
        return None
    if text in ("auto", "top", "middle", "bottom"):
        return text
    try:
        x, y = (float(v) for v in text.split(","))
        return Point.model_validate_json(json.dumps({"x": x, "y": y}))
    except ValueError as e:
        raise typer.BadParameter("use auto, top, middle, bottom or x,y fractions (e.g. 0.5,0.3)") from e


@app.command()
def compose(
    project_name: ProjectArg,
    reel: ReelOpt = 1,
    captions: Annotated[str | None, typer.Option("--captions", help="auto|top|middle|bottom|x,y for cues "
                                                 "without a position.")] = None,
    replace_text: Annotated[bool, typer.Option("--replace-text", help="Place auto cues again.")] = False,
    no_text: Annotated[bool, typer.Option("--no-text", help="A draft without text (no libass needed).")] = False,
    allow_off_beat: Annotated[bool, typer.Option("--allow-off-beat", help="Report off-beat cuts, don't fail.")] = False,
    force: ForceOpt = False,
) -> None:
    """Reframed clips + speed ramps + look + text + music -> reels/<n>/compose/.../draft.mp4."""
    mode = parse_captions(captions)
    cfg, project = _project(project_name)
    try:
        with stage(project.root, "compose", reel=reel) as run:
            report = run_compose(project, reel, cfg, mode=mode, replace_text=replace_text, no_text=no_text,
                                 allow_off_beat=allow_off_beat, force=force)
            if report.get("cached"):
                run.skip("draft is up to date")
    except ERRORS as e:
        raise _fail(str(e)) from e
    beats = report["beats"]
    off = [c for c in beats["cuts"] if abs(c["off_frames"]) > cfg.compose.beat_tolerance_frames]
    typer.echo(f"{len(report['clips'])} clip(s), {report['frames']} frames, {report['duration_s']:g} s @ "
               f"{report['fps']} fps; {len(beats['cuts'])} cut(s) " + ("on the beat" if not off else
               f"with {len(off)} off the beat") + f"; music {report['music']['draft_lufs']:g} LUFS")
    for c in report["captions"]:
        typer.echo(f"  {c['role']}: {c['text']!r} {c['mode']} at {c['x']:.2f},{c['y']:.2f} ({c['style']}"
                   f"{', reused' if c['reused'] else ''}{'' if c['inside_safe_zone'] else ', OUTSIDE the safe zone'})")
    for name, fits in report["fits"].items():
        if not fits:
            typer.echo(f"  ! longer than {name}'s cap", err=True)
    typer.echo(f"{'draft up to date' if report.get('cached') else 'draft'}: {report['draft']}")


@app.command()
def export(
    project_name: ProjectArg,
    reel: ReelOpt = 1,
    platforms: Annotated[str | None, typer.Option("--platforms", help="Comma list (default: the plan's, else "
                                                  "reels,shorts,tiktok).")] = None,
    platform: Annotated[str | None, typer.Option("--platform", help="Just this platform.")] = None,
    force: ForceOpt = False,
) -> None:
    """The draft -> reels/<n>/final/.../<platform>.mp4 + <platform>_silent.mp4 + audio_cue.txt."""
    cfg, project = _project(project_name)
    try:
        with stage(project.root, "export", reel=reel) as run:
            result = run_export(project, reel, cfg, platforms=platforms, platform=platform, force=force)
            if result.get("cached"):
                run.skip("exports are up to date")
    except ERRORS as e:
        raise _fail(str(e)) from e
    folder = Path(result["dir"])
    for name, entry in result["platforms"].items():
        lufs = entry["checks"]["file"]["loudness"]["got"]
        typer.echo(f"{name}: {folder / entry['file']} ({lufs:g} LUFS) + {entry['silent']}")
    typer.echo(f"audio cue: {folder / result['audio_cue']}")
```

Append to the end of `editz/cli.py`:

```python


from editz import cli_reel  # noqa: E402,F401  (registers schema, reframe, compose, export)
```

Append to the end of `config.toml`:

```toml

# ---- Reframe, compose and export (Plan 2d) ------------------------------------------------------------------
[reframe]
# width = 1080
# height = 1920
# interp = "cubic"           # v360 interpolation: line | cubic | lanczos (each camera command costs ~22/29/41 ms)
# crf = 12                   # reframed clips are intermediates

[compose]
# base_blend = "none"        # frame-rate change at 1x or faster: none (repeat/drop) | blend | mci (motion-compensated)
# slow_blend = "blend"       # segments slower than 1x
# loudness_lufs = -14.0      # music bed of the draft (two-pass loudnorm)
# true_peak_db = -1.0
# beat_tolerance_frames = 1  # every cut must sit this close to a beat

[placement]
# mode = "auto"              # auto | top | middle | bottom (per reel: compose --captions; per cue: "position")
# align = "center"
# rows = 9                   # candidate heights inside the safe area
# hysteresis = 0.15          # a caption moves only when another spot is clearly better

# Export presets live in the platform tables, next to their safe zones (Plan 2c). Change one key at a time:
# [platforms.tiktok]
# max_duration_s = 600       # Reels and Shorts default to 180
# video_kbps = 12000
# audio_kbps = 192           # Shorts: 384
# loudness_lufs = -14.0
# fps = 30
```

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_cli_reel.py -q`
Expected: PASS (`4 passed`)

- [ ] **Step 6: Run the whole suite**

Run: `uv run pytest -q`
Expected: PASS (`659 passed, 13 skipped`). With no libass ffmpeg on the machine, the libass test skips: one fewer passed, one more skipped.

- [ ] **Step 7: Commit**

```bash
git add tests/test_cli_reel.py editz/cli_reel.py editz/cli.py config.toml
git commit -m "feat: editz schema, reframe, compose and export commands"
```

---

### Task 13: Opt-in real-sample reel, verified facts, full suite

**Files:**
- Create: `tests/test_reel_sample.py`
- Modify: `docs/spike/2026-10-18-results.md` (append)

- [ ] **Step 1: Decisions**

- Two opt-in tests on the real X5 file (`EDITZ_SAMPLE_INSV`; local only, never committed):
  - `test_real_reel_from_ffmpeg_frames`: three 2 s ranges (frames 25–75, 150–200, 275–325) projected with ffmpeg (Plan 2b's two-stream `dfisheye` geometry) and written as one Plan 2a frames entry with three ranges; then eased pans, cuts on a 120 BPM click, two captions with synthetic fonts (when a libass ffmpeg is present), and exports for all three platforms with every check passing. **Run while planning: passed in about a minute.**
  - `test_real_reel_from_mediasdk_frames`: the same reel from Plan 2a's `stitch-frames` in the container (also needs `EDITZ_CONTAINER_TESTS=1` and `editz build-image`). **Not run while planning** (container time; the SDK decodes every frame up to the last one asked, ~1 s each per Plan 2b).

- [ ] **Step 2: Add the opt-in tests**

Create `tests/test_reel_sample.py`:

```python
"""Opt-in: a whole reel from a real Insta360 .insv (local only; the file is never committed).

EDITZ_SAMPLE_INSV=~/Movies/editz/samples/downloaded/VID_20250416_143628_00_005.insv uv run pytest \
    tests/test_reel_sample.py -v
(X5, two 3840x3840 HEVC streams in one file, 611 frames @ 25 fps.)

- test_real_reel_from_ffmpeg_frames: stands in for the stitch with ffmpeg (Plan 2b's two-stream dfisheye
  projection), written as a Plan 2a frames entry with three ranges, then reframe -> compose -> export x3.
- test_real_reel_from_mediasdk_frames: the real path, Plan 2a's stitch-frames in the container (also needs
  EDITZ_CONTAINER_TESTS=1 and `editz build-image`); slow: the SDK decodes every frame up to the last one asked.
"""
import os
import subprocess
from pathlib import Path

import pytest
from fontfix import make_font
from media import click_track, needs_ffmpeg
from reelfix import KEY_A, camera_dict, write_reel

from editz.compose import run_compose
from editz.config import Config, PathsConfig
from editz.export import run_export
from editz.fonts import add_font
from editz.fsutil import write_json
from editz.probe import SourceProbe, load_probe, run_probe
from editz.project import create_project
from editz.reframe import run_reframe
from editz.stitch import StitchJob, StitchParams, run_stitch_jobs
from editz.textpreview import TextError, libass_ffmpeg

INSV = os.environ.get("EDITZ_SAMPLE_INSV")
RANGES = [(25, 75), (150, 200), (275, 325)]  # three 2 s clips at 25 fps
pytestmark = [pytest.mark.needs_video, pytest.mark.skipif(not INSV, reason="set EDITZ_SAMPLE_INSV"), needs_ffmpeg]


def _project(tmp_path: Path):
    src = Path(INSV).expanduser()
    card = tmp_path / "card"
    card.mkdir()
    (card / src.name).symlink_to(src)
    project, _ = create_project(tmp_path / "projects", "real", [card])
    return project, project.manifest.sources[0].id


def _cfg(tmp_path: Path) -> Config:
    return Config(paths=PathsConfig(music_dir=tmp_path / "music", fonts_dir=tmp_path / "fonts",
                                    luts_dir=tmp_path / "luts"))


def _reel(tmp_path: Path, project, sid: str, key: str) -> dict:
    """Plan three clips on the beat, pan the camera, reframe, compose and export for all three platforms."""
    clips = [{"id": f"c{i}", "source": sid, "stitched": key, "frames": list(r)} for i, r in enumerate(RANGES)]
    plan = {"reel": 1, "clips": clips, "music": {"track": str(click_track(tmp_path / "click.mp3", seconds=16)),
                                                "fade_out_s": 0.5}}
    try:
        libass_ffmpeg(None)
        has_text = True
    except TextError:
        has_text = False
    if has_text:  # synthetic block fonts: the point is placement and libass, not typography
        fonts = tmp_path / "fonts"
        add_font(fonts, make_font(tmp_path / "D.ttf", family="Test Display"), ["bold"], ["display"])
        add_font(fonts, make_font(tmp_path / "B.ttf", family="Test Body", advance=500), ["calm"], ["body"])
        plan["fonts"] = {"display": "Test Display", "body": "Test Body"}
        plan["cues"] = [{"role": "hook", "text": "RIDE ON", "start_s": 0.0, "end_s": 2.0},
                        {"role": "caption", "text": "spring roads", "start_s": 2.0, "end_s": 6.0}]
    pan = {f"c{i}": [{"t": a / 25, "yaw": -30.0 + 40 * i, "pitch": -5.0, "fov": 75.0, "ease": "ease"},
                     {"t": (b - 1) / 25, "yaw": 0.0 + 40 * i, "pitch": 0.0, "fov": 65.0}]
           for i, (a, b) in enumerate(RANGES)}
    write_reel(project, plan, camera_dict(pan, sid=sid, smoothing_s=0.25))
    cfg = _cfg(tmp_path)
    clips_out = run_reframe(project, 1, cfg)
    assert [c.frames for c in clips_out] == [50, 50, 50]
    report = run_compose(project, 1, cfg, no_text=not has_text)
    assert (report["frames"], report["duration_s"], report["beats"]["ok"]) == (180, 6.0, True)
    assert all(c["inside_safe_zone"] for c in report["captions"])
    result = run_export(project, 1, cfg)
    for name, entry in result["platforms"].items():
        for which in ("file", "silent"):
            assert all(c["ok"] for c in entry["checks"][which].values()), (name, which, entry["checks"][which])
    return result


def test_real_reel_from_ffmpeg_frames(tmp_path: Path):
    project, sid = _project(tmp_path)
    probe = load_probe(project)
    probe.sources[sid] = SourceProbe(id=sid, kind="video", ok=True, width=7680, height=3840, fps=25.0,
                                     duration_ms=24440, frame_count=611, inputs=sorted(project.source(sid).files))
    write_json(project.probe_path, probe.model_dump(mode="json"))
    entry = project.root / "stitched" / KEY_A
    (entry / "frames").mkdir(parents=True)
    for a, b in RANGES:  # Plan 2b's projection of the two lens streams, frames named by source index like the SDK
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(Path(INSV).expanduser()), "-filter_complex",
                        f"[0:v:0][0:v:1]hstack,v360=input=dfisheye:output=e:ih_fov=193:iv_fov=193:w=1920:h=960,"
                        f"trim=start_frame={a}:end_frame={b}", "-q:v", "3", "-start_number", str(a),
                        str(entry / "frames" / "%d.jpg")], check=True)
    indices = [i for a, b in RANGES for i in range(a, b)]
    params = StitchParams(output_width=1920, output_height=960)
    write_json(entry / "job.json", {"job": {"source": sid, "frame_ranges": [list(r) for r in RANGES],
                                            "params": params.model_dump(mode="json")}, "key": KEY_A})
    write_json(entry / "result.json", {"ok": True, "kind": "frames", "key": KEY_A, "source": sid,
                                       "frame_range": [RANGES[0][0], RANGES[-1][1]],
                                       "frame_ranges": [list(r) for r in RANGES], "frames": len(indices),
                                       "files": [f"{i}.jpg" for i in indices],
                                       "frame_map": [{"file": f"{i}.jpg", "frame": i} for i in indices]})
    _reel(tmp_path, project, sid, KEY_A)


@pytest.mark.container
@pytest.mark.skipif(os.environ.get("EDITZ_CONTAINER_TESTS") != "1", reason="set EDITZ_CONTAINER_TESTS=1")
def test_real_reel_from_mediasdk_frames(tmp_path: Path):
    project, sid = _project(tmp_path)
    cfg = _cfg(tmp_path)
    run_probe(project, cfg.sdk)
    job = StitchJob(source=sid, frame_ranges=RANGES, params=StitchParams(output_width=1920, output_height=960))
    (result,) = run_stitch_jobs(project, cfg.sdk, [job])
    assert result["frames"] == 150 and [m["frame"] for m in result["frame_map"]][:2] == [25, 26]
    _reel(tmp_path, project, sid, result["key"])
```

- [ ] **Step 3: Without the sample it skips**

Run: `uv run pytest tests/test_reel_sample.py -q`
Expected: `2 skipped`

- [ ] **Step 4: Run it on the real X5 file**

Run: `EDITZ_SAMPLE_INSV=~/Movies/editz/samples/downloaded/VID_20250416_143628_00_005.insv uv run pytest tests/test_reel_sample.py -v`
Expected: `test_real_reel_from_ffmpeg_frames PASSED` and `test_real_reel_from_mediasdk_frames SKIPPED` (`1 passed, 1 skipped`), about a minute. The exports land in pytest's temp folder: open `reels/1/final/gen-1/reels.mp4` there to look at it.

- [ ] **Step 5: Record what Plan 2d verified**

Append to the end of `docs/spike/2026-10-18-results.md`:

```markdown
## Plan 2d: reframe, compose, export facts (ffmpeg 9.0.1 / 9.0.2, Homebrew; ffmpeg-full 9.0.2 for libass)

Verified while planning (synthetic media, and the real X5 file via an ffmpeg stand-in for the stitch):
- `v360`'s yaw, pitch, roll, h_fov, v_fov and d_fov are runtime commands. With `reset_rot=1` a command sets an
  absolute angle and the others keep their values; with the default `reset_rot=0` commands accumulate as
  relative rotations (yaw 30 then yaw 40 looked 70 degrees right). One `d_fov` command sets the zoom.
- Dots drawn at known angles land within 1.5 px of editz's projection (incl. roll: +roll turns the picture
  anticlockwise, applied after yaw and pitch) across the +-180 seam, at fov 60-90.
- sendcmd fires on the first frame at or after a command's time; timing frame k's commands at (k - 0.5)/fps makes
  the output frame-accurate: a camera turning 2.1 degrees a frame lands within 1.5 px on every frame, and the
  same test fails (7-8 px) when the commands are timed half a frame late.
- Each command rebuilds v360's remap table: about 22 / 29 / 41 ms per command (line / cubic / lanczos) at
  1080x1920 on an M4 Pro; a fixed view costs ~5 ms a frame. editz sends only changed values. Real X5 frames
  (3840x1920 JPG) with two commands per frame: 50 frames in 3.7 s.
- JPEG frames decode as full-range yuvj444p; `format=yuv420p` alone keeps full range, so reframe converts with
  `scale=out_range=tv` first. x264 reports Constrained Baseline for tiny ultrafast test clips; real exports
  (preset medium, `-profile:v high`) report High, level 41.
- loudnorm prints its JSON at info level (`-loglevel error` hides it). In linear mode it falls back to dynamic
  when the gain would break the true-peak ceiling; measured results stay within 0.7 LU of -14 (click tracks,
  peaky by design). `-movflags +faststart` gives `ftyp moov free mdat`.
- A real reel: three 2 s ranges of VID_20250416_143628_00_005.insv projected with ffmpeg (Plan 2b's two-stream
  dfisheye), reframed with eased pans, composed on a 120 BPM click (cuts on the beat), captions placed and drawn
  by ffmpeg-full's libass, exported for reels/shorts/tiktok: every preset check passed (-14.3 LUFS, 6.0 s,
  moov first) in about a minute.

Still to verify when the clips exist:
- The same reel from MediaSDK frames (`tests/test_reel_sample.py::test_real_reel_from_mediasdk_frames`,
  container), and Plan 2b's coordinate-contract acceptance test: a subject tracked with
  `editz track --stitched <key>` stays framed after reframe.
- Placement on real footage with tracked subjects: without a track file the rider is not avoided (on the test
  reel the caption landed on the glove, the calmest spot that stage could see).
```

- [ ] **Step 6: Run the whole suite**

Run: `uv run pytest -q`
Expected: PASS (`659 passed, 15 skipped`). With no libass ffmpeg on the machine, the libass test skips: one fewer passed, one more skipped.

- [ ] **Step 7: Commit**

```bash
git add tests/test_reel_sample.py docs/spike/2026-10-18-results.md
git commit -m "test: opt-in real-sample reel; docs: plan 2d verified facts"
```

---

## Spec gaps and changes found while planning

1. **Output paths are generations.** The spec has `reels/<n>/draft.mp4` and `reels/<n>/final/<platform>.mp4`; here they are `reels/<n>/compose/gen-<k>/draft.mp4` and `reels/<n>/final/gen-<k>/<platform>.mp4` behind `current.json` (Plan 2b's pattern, deviation 5 there), so a failed or interrupted re-run never leaves a half-written draft or a mix of old and new exports. The commands print the paths; Plan 3's checkpoint page should link them. Stable `draft.mp4` / `final/<platform>.mp4` symlinks are an easy follow-up if wanted.
2. **No separate `grade` stage in the reel pipeline.** The spec's flow is `reframe → grade → compose`; compose applies the plan's look itself (Plan 2c's `look_filter`), so a look change re-runs only compose and no graded intermediates are kept. Plan 2c's standalone `editz grade` stays for stills and one-off clips. The spec's `grade.json` (the Colorist's options) is Plan 3's; the edit only records the chosen look name.
3. **"Duck optional".** Voiceover is out of scope and stitched frames carry no audio, so ducking is music volume automation over reel time ranges (`music.duck`). Mixing the clips' own sound would need audio from the `.insv` (not in any plan yet).
4. **Hook on the first drop, end on a phrase.** Only cuts are enforced (±1 frame of a beat). Whether the hook starts on a drop and the reel ends on a phrase boundary is the Director's job (Plan 3); compose reports the BPM and every cut's offset.
5. **`placement = …` in config.toml** is `[placement] mode` here (alignment and max width sit next to it), and the per-reel override is `editz compose --captions`.
6. **Frame rate (decided).** The X5 records 25 fps and Reels, Shorts and TikTok accept it, so the draft and exports keep the source rate by default (`fps = "source"` in the plan and the presets, held as an exact rational: 30000/1001 stays 30000/1001). An integer converts (e.g. 30), with `[compose] base_blend` choosing repeat / blend / mci.
7. **Duration caps fail, never trim.** A draft longer than a selected platform's cap stops export with the cap named; the Director must plan within the shortest cap (spec: "keeps the reel within the shortest duration cap").
8. **Loudness and audio specs are not published** by Instagram or TikTok; −14 LUFS / −1 dBTP and 192 kbps are defaults, Shorts' 384 kbps is YouTube's recommendation.
9. **Subjects need a track.** Placement avoids only subjects in the camera path's `track` file. On the real-sample reel (no track) the caption landed on the rider's glove, the calmest spot it could see. Plan 3's Cameraman must pass the stitched-space track it used.
10. **libass is required for text** (Plan 2c's gap 1). Compose stops with the install hint, and `--no-text` gives a textless draft.
11. **Music is required in a plan** (the spec cuts every reel to a track). A silent reel would need `music` to become optional and export to skip the `_silent` twins.
12. **MediaSDK path still unverified end to end.** `test_real_reel_from_mediasdk_frames` (container) and Plan 2b's coordinate-contract acceptance test (a tracked subject stays framed after reframe) are listed in the spike notes.

## Self-Review

**Spec coverage** (the brief's items and the spec's reframe / compose / export / text / music / platforms sections):

| Requirement | Task |
| --- | --- |
| Edit data models: CameraPath (keyframes t → yaw/pitch/fov/roll, easing, smoothing, `space: "stitched"` only), ClipPlan (source, stitched key or frames, in/out, speed segments), TextCue (role, times, style ref, position auto/top/middle/bottom/{x,y}), ReelPlan (clips, cues, track + offset, look, font pair, platforms); strict pydantic, versioned, `editz schema` | 2, 12 |
| `editz reframe`: stitched frames (frame_map) or imported clip.mp4 → 1080×1920 via `v360=e:flat` + sendcmd; interpolation + smoothing; frame count == input; sendcmd support verified (no fallback needed); reuses 2b's View maths | 3, 5, 6, 12 |
| Dynamic caption placement: candidates in the safe-zone intersection, avoid subject boxes from stitched-space tracks mapped through the camera path, edge density / contrast over the cue, stable within a cue, move only for clear gain, hook best spot, CTA centre/lower middle, written back (repeatable), mode overrides | 8, 9, 10, 12 |
| `editz compose`: concatenation, speed ramps (setpts + fps/framerate/minterpolate), look via 2c (LUT + grain + vignette), ASS via 2c's ass.py with the libass ffmpeg, cuts ±1 frame of 2b's beat grid, music trim/fades/duck, −14 LUFS two-pass loudnorm, draft.mp4 in a reel generation | 4, 7, 9, 10 |
| `editz export`: `[platforms.<name>]` presets (max duration, bitrate, profile/level, fps, LUFS, filename), `final/<platform>.mp4` + `_silent.mp4` + `audio_cue.txt`, `--platforms` / `--platform`, ffprobe validation (resolution, fps, duration ≤ cap, codec, faststart, loudness) | 1, 11, 12 |
| Golden tests on synthetic media: frame counts, durations, cuts vs beats, loudness, text inside the safe zone (libass opt-in, structure checks otherwise), export conformance | 6, 7, 9, 10, 11 |
| Opt-in real-sample end to end (EDITZ_SAMPLE_INSV): a few short ranges, simple path, synthetic beat track, all three platforms | 13 (ffmpeg stand-in run; MediaSDK variant written, not run) |
| 2a safety patterns (atomic writes, source_dir, named-container runners) and 2b generations for reel outputs | 2 (`save_model`), 5 (`source_dir`, `cached_result`), 6, 10, 11 (generations), 13 (container work only through 2a's `run_stitch_jobs`) |

**Placeholder scan:** none. Every code step shows the whole file or the exact text to replace or append; every run step shows its command and the output the replay produced.

**Type and name consistency** (checked by the replay; each task imports only what earlier tasks or Plans 2a–2c define):
- `Pose`, `poses_for`, `sendcmd_script`, `v360_filter`, `frame_point` (Task 3) are what `reframe.py` (6), `captions.subject_lookup` (9) and the tests use.
- `ClipTiming` / `reel_timeline` / `cut_times` / `check_beats` (4) feed `compose.py` (10) and `captions.py` (9).
- `ClipInput` / `resolve_reel` / `load_reel` / `reel_dir` / `plan_path` (5) are what reframe, captions and compose take.
- `fingerprint` and `load_reframed` (6) are what compose checks against; `load_draft` (10) is what export reads.
- `render_bed`, `renormalise`, `loudness` (7) are used by compose (10) and export (11).
- `Spot`, `Sample`, `spots`, `score`, `choose`, `crop_region`, `overlap`, `subject_boxes` (8) are what captions (9) uses.
- `Captions.placed` holds `edit.Placed` (2), which compose writes back with `save_model` (2).
