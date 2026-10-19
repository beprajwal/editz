# editz — Agentic 360° → Short-Form Vertical Video Pipeline

**Date:** 2026-10-18
**Status:** Approved design, pending implementation plan

## Goal

Turn a folder of Insta360 X5 360° footage into finished short-form videos (Instagram Reels, YouTube Shorts, TikTok, and from the same edit 16:9, 4:5, 1:1 or any other format) with minimal manual work. editz is platform-neutral: the edit is made once, 9:16 by default; each output format gets its own reframe, captions and safe zones, and per-(platform, format) presets handle the differences. A loop of specialised AI subagents finds interesting moments, plans the edit, frames the shots, grades, and QA-checks the result. Deterministic tools do the media work: Insta360 MediaSDK for stitching and cleanup, and ffmpeg for reframing, grading, composing, and export.

## Scope

**In scope**
- Insta360 X5 `.insv` input (with or without `.LRV` proxies)
- Travel/landscape and action/sports content
- Output: an edit plan, on-screen text (hook, captions, CTA), and cuts synced to music (no-copyright library tracks or trending audio)
- Two human checkpoints, skippable with `--auto`
- Runs locally on an Apple silicon Mac (macOS 26+), with MediaSDK inside a Linux amd64 container

**Out of scope (for now)**
- Voiceover / TTS
- Posting to any platform (uploading stays manual)
- GPU or cloud stitching (not planned; everything runs locally)
- Other camera models

## Constraints and key facts

- **MediaSDK 3.1.5** (Linux x86_64 only) stitches whole files only. There is no trim API. `VideoStitcher::SetExportFrameSequence()` with `SetImageSequenceInfo()` exports only chosen frame indices as a JPG/PNG sequence, and this is how we stitch only the selected ranges.
- MediaSDK outputs **equirectangular** frames only. It does not reframe to 9:16, so reframing is our job (ffmpeg `v360`).
- MediaSDK has built-in stitch types (TEMPLATE, OPTFLOW, DYNAMICSTITCH, AI), FlowState stabilisation, direction lock, denoise, deflicker, defringe, ColorPlus, cooling-shell removal, and base colour controls (exposure, highlights, shadows, contrast, brightness, blackpoint, saturation, vibrance, warmth, tint, definition).
- **InsMetaDataSDK 2.0.2** (Linux x86_64) reads GPS, gyro, exposure, and timelapse PTS data from `.insv` files, plus the camera type, firmware, and serial number.
- Compute: no NVIDIA GPU. MediaSDK runs on the CPU under Rosetta. Full-resolution X5 stitches will be slow, so the expensive work runs only on the selected footage.
- Music: any track in `music/` (no-copyright library tracks and trending audio alike); no licensing checks.

## Architecture

Approach: **a deterministic Python CLI (`editz`) plus a Claude Agent SDK orchestrator.** The orchestrator never touches media directly. It calls `editz <cmd>` and reads the JSON results. Agents output only JSON checked against Pydantic schemas.

### Repository layout (`~/projects/mine/editz/`)

```
editz/            # Python package + typer CLI (deterministic media tools)
agents/           # Agent SDK orchestrator + subagent prompts + schemas
container/        # Containerfile: ubuntu amd64 + MediaSDK .deb + InsMetaDataSDK + small C++ shims
music/            # music library: tracks + music.json catalog (gitignored)
luts/             # reusable look library: <name>.cube + <name>.json (gitignored)
fonts/            # font library: synced OFL fonts + your own, with fonts.json catalog (gitignored)
projects/<name>/  # per-job state (gitignored)
tests/            # unit, golden, evals
config.toml       # runtime, resources, models, scoring weights, output spec
```

### Project folder = state

Each stage writes its outputs to the project folder and checks whether they already exist, so re-running resumes where it stopped.

```
projects/<name>/
  sources/          # symlinks to .insv / .LRV
  probe.json        # duration, fps, resolution, media type per clip
  telemetry/        # gyro/gps/exposure per clip (.parquet)
  proxy/<id>/       # 1920x960 equirect proxies: current.json -> gen-<n>/{proxy.mp4,meta.json}
  candidates/       # current.json -> gen-<n>/{candidates.json, keyframes/}: telemetry/scene-ranked windows
  scout.json        # vision scores, tags, best yaw/pitch, description
  stitched/         # shared cache of full-quality frame sequences, keyed by
                    #   hash(source, in, out, stitch + base colour params)
  reels/<n>/        # one folder per reel (n = 1 by default)
    plan.json       # ★ CHECKPOINT 1
    camera.json     # yaw/pitch/fov keyframes per clip
    grade.json      # MediaSDK colour params + ffmpeg look chain
    draft.mp4       # ★ CHECKPOINT 2
    final/<platform>.mp4   # reels.mp4, shorts.mp4, tiktok.mp4 (+ _silent variants)
  status/<stage>.status.json   # per-reel stages: status/<n>/<stage>.status.json
```

### Multiple footage files per reel

A project holds any number of `.insv` files (different clips, days, or shoots), and one reel draws from all of them: candidates are ranked across every source, and the Director mixes clips from different files in one plan. Each plan clip names its source file, so a reel can cut between several files. Options:

- `--use <glob>` limits a reel to some of the sources (e.g. `--use 'VID_20261012*'`).
- `--must <file>[@in-out]` forces a file, or a time range in it, into the reel.
- The Colorist sets base params per clip (sources shot at different times need different correction), then one look for the whole reel, so mixed footage matches.
- Clips are ordered by the Director's story; by default it groups by shoot date/GPS location and keeps chronological order within a group.

### Text and fonts

- **Font library:** `editz fonts sync` downloads a curated set of open-licence (SIL OFL) Google Fonts into `fonts/`, so they're safe for commercial posts. The starting set covers common short-form styles:
    - Bold display: Bebas Neue, Anton, Archivo Black, Oswald, Bungee
    - Clean modern: Montserrat, Poppins, Inter, Space Grotesk, Syne
    - Elegant serif: Playfair Display, DM Serif Display, Abril Fatface
    - Handwritten / playful: Caveat, Permanent Marker, Pacifico, Lobster, Righteous
- **Catalog:** `fonts/fonts.json` tags each font with mood (bold, energetic, elegant, calm, playful, adventurous, minimal), role (hook/display or caption/body), and weights. Your own `.ttf`/`.otf` files dropped into `fonts/` are added with `editz fonts add <file> --tags ...`.
- **Choosing from the video:** the Director picks a **font pair** (display for the hook, body for captions) and a text style from the reel's content and mood: Scout's tags, footage type (travel vs action), the pacing, and the Colorist's base palette. Examples: fast action leans on condensed bold (Anton + Inter); golden-hour travel leans on serif or script (Playfair Display + Montserrat). `plan.json` records the pair with a one-line reason.
- **Style presets:** text colour picked to contrast with the frame behind it, with outline/shadow or a soft box for legibility; entry animations (pop, slide, typewriter, fade); timing them to beats is the Director's job (it sets the cue times; compose only checks the cuts); sizes fixed for 1080×1920 (hook ≥ 72 px, captions ≥ 48 px).
- **Safe zones:** each target platform has its own UI overlay (captions, buttons, progress bar), defined per platform in `config.toml` (`[platforms.<name>.safe_zone]`, defaults for `reels`, `shorts`, `tiktok`). By default text stays inside the **intersection** of the selected platforms' safe areas (roughly: avoid the top ~14%, bottom ~22% and right ~15%), so one master works everywhere; `--platform <name>` uses just that platform's zone. Zones are tunable when an app's UI changes.
- **Dynamic caption placement (default `auto`):** for each caption, `compose` scores candidate positions inside the safe zone and picks the best one:
    - keeps clear of the subject (from the Cameraman's tracked box, mapped into the 9:16 frame) and of the horizon/key detail
    - prefers calm, low-detail, high-contrast areas of the frames behind it (edge density + luminance sampled over the caption's duration)
    - stays put for the whole caption; moves between captions only when the score clearly improves, so text doesn't jump around
    - the hook gets the strongest spot; the CTA defaults to centre or lower-middle
- **Configurable placement:** `placement = "auto" | "top" | "middle" | "bottom" | {x, y}` (fractions of the frame) as a project default in `config.toml`, per reel with `--captions <mode>`, or per caption in `plan.json` (`"position": "top"` or `{x, y}`) after editing at checkpoint 1. Alignment (left/centre/right) and max line width are configurable the same way. Positions chosen by `auto` are written back into the plan, so a re-run is repeatable.
- **QA:** checks on sampled frames that every caption is legible, inside the safe zone, and not covering the subject; failures send `compose` back for re-placement.
- **Preview and override:** checkpoint 1 shows the hook rendered on a real still in the chosen fonts. `--font "<display>[,<body>]"` overrides the pick.

### Music

- **Library:** `music/` holds any audio files. `editz music scan` builds `music/music.json`: BPM, beat grid, energy curve, duration, mood/genre tags, and a `trending` or `no-copyright` tag.
- **No-copyright tracks:** `editz music fetch --mood <mood> [--bpm <range>]` pulls Creative Commons tracks from the Jamendo API (free client ID in `config.toml`) into the library. Files you get elsewhere (YouTube Audio Library, Pixabay, NCS) are dropped into `music/` and picked up by `scan`.
- **Trending audio:** drop the track into `music/trending/`, or add it with `editz music add <file> --trending [--platforms reels,shorts,tiktok]`. None of the platforms has a public trending-audio API, so the trending list is whatever you add; a track's optional `platforms` list says where it's trending (empty = anywhere).
- **Choosing:** the Director picks the track from the reel's mood, pacing and length (matching BPM and energy to the cut), preferring `trending` tracks when one fits. `--music <name>` forces a track. The plan records the track, the start offset into it, and why.
- **Cut to the song:** cuts land on beats, the hook lands on the first drop or downbeat, and the reel ends on a phrase boundary, with a fade if needed.
- **Exports per platform:** `final/<platform>.mp4` has the music mixed in, and `final/<platform>_silent.mp4` has none, plus `final/audio_cue.txt` (track name + start offset). Use the silent one to attach the same trending sound inside the app: the cuts already sit on its beats, and in-app sounds count towards the trend on all three platforms.

### Target platforms

- `[platforms.<name>]` presets in `config.toml` for `reels`, `shorts` and `tiktok`: safe zone, max duration, video bitrate, audio loudness target, and file naming. Defaults: 1080×1920, the footage's own frame rate (`fps = "source"`: 25 fps for the X5, all three platforms accept it; an integer such as 30 converts instead), H.264 High + AAC 48 kHz, `+faststart`, −14 LUFS.
- `--platforms reels,shorts,tiktok` (default: all three) picks which exports to write; the edit itself is shared. `--platform <name>` optimises the edit for one platform (its safe zone, its duration cap).
- The Director keeps the reel within the shortest duration cap among the selected platforms (the 30 s default is under all of them).
- **Output formats (Plan 5).** `plan.json` has `aspect` (default `"9:16"`, the format the edit is composed for) and optional `formats` (more formats from the same edit); `editz run --aspects 9:16,16:9,4:5` sets them, `[output] default_aspect` is the default for new plans, `[output.sizes]` holds each format's size (9:16 1080×1920, 16:9 1920×1080, 4:5 1080×1350, 1:1 1080×1080, 4:3 1440×1080; another W:H gets a 1080 short side). A platform lists the formats it takes and a safe zone per format: `reels`/`shorts`/`tiktok` 9:16, `youtube` 16:9 (15 min, 384 kbps audio), `feed` 4:5 + 1:1 (140 s), `master` any format (60 min). Safe zones outside 9:16 are estimates from SMPTE ST 2046-1's 90% title-safe area. A camera keyframe's `fov` is the horizontal field of a 9:16 frame; every format keeps that frame's vertical field (h_fov = 2·atan(tan(v/2)·W/H), capped at 120°), and `camera.json` may give a format its own keyframes (`overrides`) when the shared path loses a subject (editz checks that with the tracks). Text sizes scale with each format's short side. Each format has its own reframe and compose generations and fingerprints, so adding or changing one format leaves the others' files untouched; export writes one file per (platform, format) and fails rather than publish a subset.

### Multiple reels

One reel per project by default; `editz run --reels N` makes N reels from the same footage. Analysis (probe → telemetry → proxy → candidates → Scout) runs once and is shared. The Director is called once with N and returns N plans that keep clip overlap between reels low (each reel gets a distinct hook and clip set; the same moment is reused only when the shortlist is too small). Checkpoint 1 reviews all N plans on one page. A clip range reused across reels hits the `stitched/` cache when its params match, so it is stitched once. Running `editz run --reels N` later on a finished project adds reels `k+1…N` without redoing earlier ones.

### Flow

```
probe → telemetry → proxy → candidates → [Scout] → [Director] → ★1
→ [Colorist: base grade on proxy stills] → stitch-frames (container, slow)
→ [Cameraman] → reframe → [Colorist: look] → grade
→ compose → [Editor/QA] ─(send back to a stage, ≤2×)─► ★2 → export
```

The Colorist runs in two passes. Pass one picks the MediaSDK base parameters from proxy stills before stitching, because those parameters are baked in during the stitch. Pass two picks the ffmpeg look (LUT, grain, vignette) on reframed frames, so the look can change without re-stitching.

### Looks and the LUT library

- **Options, not one answer:** pass two proposes **3 looks** for the reel (e.g. "warm film", "clean punchy", "moody teal"), each mixing fresh ideas and fitting looks from the `luts/` library. It marks one as recommended, with a one-line reason per look.
- **Each look is baked to a `.cube`:** a look's colour part (curves, `eq`, `colorbalance`, hue/saturation) is rendered through an identity HALD CLUT with ffmpeg and converted to a 33³ `.cube`. Grain and vignette can't live in a LUT, so they're stored as params next to it. Each look is saved as `luts/<name>.cube` + `luts/<name>.json` (name, tags, params, grain/vignette, source project/reel, date). Names are unique; a near-duplicate of an existing look reuses that entry, not a new file.
- **Choosing:** checkpoint 2 shows the draft in the recommended look plus side-by-side stills of all 3 options. Picking another look re-runs only `grade → compose` (seconds, no re-stitch). With `--auto`, the recommended look is used.
- **Reuse:** `editz run --look <name>` skips the proposals and applies a library look. `editz looks` lists the library with thumbnails. Base params (pass one) are still chosen per clip, so a saved look gives the same result on new footage.

## Container runtime

- Default runtime: **apple/container** (`container run --arch amd64`, x86_64 under Rosetta, one lightweight VM per run). Docker/Colima is the fallback. Selected with `runtime = "container" | "docker"` in `config.toml`.
- One `Containerfile` works for both runtimes. `editz` builds the same run command for either: arch, bind mounts (sources read-only, project folder read-write), `--cpus` and `--memory` (default 8 CPUs / 16 GB; the apple/container default of 1 GB is too low).
- Pin the apple/container version used, since its CLI is still under active development.
- The image contains MediaSDK (installed from its `.deb` to `/opt/MediaSDK-3.1.5-linux/`, including models), InsMetaDataSDK, Mesa software OpenGL/EGL (llvmpipe), and small C++ shim binaries that:
  - `ins-probe`: wraps `GetMediaFileInfo` and outputs JSON
  - `ins-telemetry`: wraps InsMetaDataSDK and outputs JSON/CSV for gyro/gps/exposure
  - `ins-stitch-frames`: a `VideoStitcher` with `SetExportFrameSequence`, all cleanup and colour parameters, progress callback to stdout, error callback mapped to `SDKErrorCode`, a `GetFeatureStatusMap()` report, and `CancelStitch()` on SIGTERM

**Biggest risk:** MediaSDK needs an offscreen GL context (`E_CREATE_OFFSCREEN`), and inside the VM it only has software GL. The first implementation task is a spike that tests this before anything else is built. No cloud GPU is planned, so the fallbacks stay local, tried in order:

1. Other software-GL setups in the container: Mesa llvmpipe via EGL surfaceless, then OSMesa, then GLX on a virtual X server (Xvfb).
2. The same image under Docker/Colima, in case the apple/container VM is the problem.
3. **Manual stitch import:** you export the chosen ranges from Insta360 Studio on the Mac (equirectangular MP4), and `editz import-stitched` drops them into `stitched/`. Everything else in the pipeline is unchanged; checkpoint 1 lists the exact ranges to export.

If the spike passes but is too slow, the pipeline still works: the stitch runs only on selected frames, and it can run overnight.

## CLI commands

| Command | Runs on | Purpose |
|---|---|---|
| `editz new <name> <src>...` | Mac | Create the project folder and link the sources (any mix of `.insv` files and folders) |
| `editz add <name> <src>...` | Mac | Add more footage to an existing project; only the new clips are analysed |
| `editz doctor` | Mac | Check runtime, Rosetta, image, offscreen GL, ffmpeg, librosa, models |
| `editz probe` | container | Read media info per clip → `probe.json` |
| `editz telemetry` | container | Extract gyro/GPS/exposure → `telemetry/*.parquet` |
| `editz proxy` | Mac (container only with `[proxy] no_lrv = "sdk"`) | ffmpeg `v360` → 1920×960 from the LRV, or, without one, straight from the `.insv` (an X5 stores its two lenses as two video streams). `no_lrv = "sdk"` restores the MediaSDK TEMPLATE stitch (about 25× slower than real time). Proxies are scouting-only: camera-frame, unstabilised |
| `editz candidates` | Mac | Score over time, find peaks, output 2–8s windows plus 4–6 flat keyframes each → `candidates/gen-<n>/candidates.json` (published behind `candidates/current.json`; recomputed when inputs, proxies or config change) |
| `editz music scan` / `fetch` / `add` | Mac | Build the music catalog (librosa BPM, beats, energy, tags); fetch CC tracks from Jamendo; add a track, optionally tagged `--trending` |
| `editz beats` | Mac | Beat grid + energy curve for one track (cached; agent tool) |
| `editz preview-view` | Mac | Render a flat view (yaw/pitch/fov) of a proxy at time t (agent tool) |
| `editz track` | Mac | YOLO + ByteTrack on four flat views → subject yaw/pitch over time (agent tool). On a proxy it writes `space: "proxy"` (scouting hints); `--stitched <key>` tracks the final stitched frames and writes `space: "stitched"` (authoritative) |
| `editz grade-preview` | Mac | Render a still with base and look settings applied (agent tool) |
| `editz stitch-frames` | container | For each `plan.json` clip: in/out → frame indices → `ins-stitch-frames` with DYNAMICSTITCH + FlowState + cleanup + base colour → JPG (default) or PNG sequence in `stitched/` |
| `editz reframe` | Mac | ffmpeg `v360=e:flat` driven by a sendcmd script from `camera.json` (eased, smoothed) → clips per output format (1080×1920 for 9:16; `--aspects` picks formats) |
| `editz grade` | Mac | ffmpeg look chain: the look's `.cube` LUT (`lut3d`), grain, vignette |
| `editz bake-lut` | Mac | Bake a look's colour params to a 33³ `.cube` via identity HALD CLUT; save it to `luts/` |
| `editz looks` | Mac | List the LUT library with thumbnails |
| `editz fonts sync` / `fonts add` | Mac | Download the curated OFL font set; add your own fonts with tags to `fonts/fonts.json` |
| `editz text-preview` | Mac | Render hook/caption text on a still with a font pair and style (agent tool) |
| `editz import-stitched` | Mac | Fallback: import equirectangular MP4s exported from Insta360 Studio into `stitched/` |
| `editz compose` | Mac | Concatenate clips, speed ramps (`setpts` + frame blending), ASS text via libass, music mix (fades, −14 LUFS) → `draft.mp4` |
| `editz export` | Mac | One file per selected (platform, format) from its `[platforms.<name>]` preset (the format's size, H.264 High, source frame rate (25 fps for the X5; 30 optional), ~12 Mbps, AAC 48 kHz, `+faststart`) → `final/<platform>[-<format>].mp4` + `_silent` twins + `final/audio_cue.txt` |
| `editz run [--from <stage>] [--auto] [--length 30] [--reels 1] [--use <glob>] [--must <file>[@in-out]] [--look <name>] [--font <display>[,<body>]] [--captions <mode>] [--music <name>] [--platforms <list>] [--platform <name>] [--aspects <list>]` | Mac | Run the orchestrator end to end; target reel length in seconds (default 30) and number of reels (default 1) |

### Candidate scoring

Per-second score, smoothed, then peak-picked:

```
score = w_gyro·gyro_energy + w_speed·gps_speed_peak + w_scene·scene_change + w_look·exposure_colour_appeal
```

Defaults: travel `{0.15, 0.15, 0.30, 0.40}`, action `{0.35, 0.25, 0.20, 0.20}`, set in `config.toml`. The content type per clip comes from telemetry (sustained speed or gyro variance above a threshold means action). Golden hour is the sun's elevation (−4° to +6°) at the GPS fix when the GPS gives UTC; otherwise it falls back to warm, moderately exposed frames (warmth and luma over the window). Only the top 40 candidates go to Scout.

## Agents

All agents are defined in `agents/` with a prompt, a tool allowlist, and a Pydantic output schema. The orchestrator (`agents/orchestrator.py`) is a plain Python loop. Agents never call each other.

| Agent | Default model | Input | Tools | Output |
|---|---|---|---|---|
| Scout | claude-sonnet-5-5 | `candidates.json` + keyframes | image viewing | `scout.json`: score 0–10, tags (reveal, jump, speed, golden-hour, …), best yaw/pitch, one-line description |
| Director | claude-opus-5-5 | `scout.json`, music catalog, font catalog, target length (default 30 s), reel count N | `editz beats`, `editz text-preview` | one `plan.json` per reel: ordered clips (source, in/out, speed ramp), beat-aligned cuts, hook text, captions, CTA, font pair + text style, track, intent per clip |
| Colorist | claude-sonnet-5-5 | 3 stills per clip | `editz grade-preview` | `grade.json`: pass 1 MediaSDK base params per clip; pass 2 three look options (one recommended), each baked to `luts/<name>.cube` |
| Cameraman | claude-sonnet-5-5 | proxy per clip, Scout yaw/pitch hints, Director intent | `editz track`, `editz preview-view` | `camera.json`: yaw/pitch/fov keyframes per clip |
| Editor/QA | claude-sonnet-5-5 | `draft.mp4` sampled at 2 fps, `plan.json` | image viewing | pass/fail + issues `{stage, clip, time, issue}` |

**Coordinate contract.** Yaw/pitch measured on a proxy are scouting hints only (Scout, keyframes, Director intent): proxies are unstabilised camera-frame views, while final frames are stitched with FlowState. The Cameraman therefore stitches a low-res FlowState preview of the chosen range, runs `editz track --stitched <key>` on it and writes `camera.json` from that. Reframe consumes only `space: "stitched"` angles.

Models are set per agent in `config.toml`.

### Loop rules

- QA issues send work back to the named stage. Each stage can be redone **at most 2 times** per run. Issues still open after that go to checkpoint 2.
- If the schema check fails, retry once with the validation error in the prompt. If it fails again, the stage fails.

### Checkpoints

- **★1 (after Director, before stitching):** generates `review/plan.html` (contact sheet of the chosen clips with keyframes, timings, text, track). The user approves, edits `plan.json` by hand, or gives plain-language feedback, and the Director then redoes the plan.
- **★2 (after QA):** shows `draft.mp4` plus any open QA issues. The user approves, or gives feedback that names a stage to redo.
- `--auto` skips both checkpoints and approves automatically.

## Error handling

- Every stage writes `status/<stage>.status.json` (`ok | failed | skipped`, error, duration). The orchestrator stops at the first failure and prints the re-run command (`editz run --from <stage>`).
- The shim maps MediaSDK `SDKErrorCode` to clear messages. `GetFeatureStatusMap()` is logged, so a feature that is quietly skipped or fails (e.g. a missing model) is visible.
- Stitch progress streams from the SDK callback. Ctrl-C sends SIGTERM to the container → `CancelStitch()`.
- Container resource exhaustion (OOM) is detected from the exit code and reported with a hint to raise `--memory`.

## Testing

- **Unit:** scoring maths, frame-index maths, beat snapping, `v360`/sendcmd script generation, schema checks. No media or models.
- **Golden:** one 10 s X5 sample clip (Git LFS). Proxy, reframe, grade, compose, and export run against it, with checks on frame count, duration, resolution, codec, and loudness.
- **Container smoke:** `editz doctor`, plus a TEMPLATE stitch of the sample at small size.
- **Agent evals (on demand, not CI):** fixed `candidates.json` and keyframes → Scout and Director outputs must pass the schema, the reel must be 25–35 s long, cuts must land within ±1 frame of beats, and the hook must be ≤ 2.5 s.

## Build order

1. **Spike:** build the container image, run `MediaSDKTest` on a short X5 clip (TEMPLATE, small output) under apple/container with software GL, and time it. Go/no-go for the local-stitch approach.
2. Phase 1, the `editz` CLI: `new`, `doctor`, `probe`, `telemetry`, `proxy`, `candidates`, `beats`, `stitch-frames`, `reframe`, `grade`, `compose`, `export`. Validate end to end on one clip with a hand-written `plan.json` and `camera.json`.
3. Phase 2, agents: schemas → Scout → Director + checkpoint 1 → Colorist → Cameraman (+ `track`) → QA loop + checkpoint 2 → `--auto`.
