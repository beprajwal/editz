# Changelog

All notable changes to editz are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- **Plan `sfx` cues and anchors (#92).** `plan.sfx` places `sound` assets at reel seconds or at anchors
  (`cut:`, `beat:`, `downbeat:`, `drop:`, `cue:`, `ramp:`) with `align` start/peak/end, gain and pan. Anchors
  resolve on the composed timeline (`editz.sfxcue`); authored cues replace automatic ones on the same moment.
- **Synth interpreter and seeded sounds (#90, #91).** `sound` assets (engine `synth`) are patches of bounded
  nodes that `editz/sfx.py` renders in NumPy at 48 kHz: seeded noise, sample-exact lengths in seconds or beats,
  a true-peak ceiling and a WAV cache. Ten seeded sounds (whooshes, swish, risers, swell, impacts, sub drop,
  snap, tick) with audio and waveform previews; numeric gates G0/G1/G7/G8/G9 replace the visual gates.
  `editz library preview <sound> -o x.wav|x.png` renders one; the review page plays them.
- **Sfx bus, ducking and master integration (#94).** Compose places every cue sample-accurately on a stereo bus,
  limits it, sidechain-ducks the music under it and masters the mix through the existing chain (-14 LUFS, -1 dBTP,
  AAC retry). `_silent` exports keep the sfx stem and drop only the music (decision 8); `audio_cue.txt` lists the
  cues. New `[sfx]` settings.
- **Auto-sfx (#93).** `[sfx] auto = "subtle" | "bold" | "off"` (default subtle) adds whooshes on non-cut
  transitions, risers into speed-ramp ends and impacts on flashes and drops to `plan.expanded.json`; authored
  cues replace them.
- **Audio QA (#95).** compose.json reports each cue's short-term loudness against the music (BS.1770, 3 s) and
  the bus's loudest moment; a cue more than 6 LU over the music or two cues overlapping by more than half become
  automatic QA issues. The checkpoint-2 page plays the sfx stem with its cue table.
- **Crafter sound authoring (#96).** The Director may request `sound` assets and place them as `sfx` cues; the
  Crafter drafts synth patches (`asset_schema` lists the nodes, bounds and three worked examples), previews them as
  a waveform image plus stats (peak time, per-tenth envelope, true peak) and saves them through the numeric gates;
  sounds skip the visual G10 review. Seeded sounds can be forked.
- **Recipes (#83).** A plan's `recipes` bind a recipe's slots to clips; `editz expand` turns its closed ops
  (`set_speed`, `set_transition`, `add_effect`, `trim`, `add_cue`, `add_graphic`, `add_sfx`, `duck`,
  `set_camera_hint`) into today's primitives. Op values are bounded expressions over the recipe's params and
  the slots' timing (`in`, `out`, `start`, `end`, `dur`, `beat_period`, ...). Expansion is deterministic and
  keeps every clip's frame count and cut; `set_speed` re-solves the clip's out point. At most one recipe may set
  a clip field. `expansion.json` records which op changed which clip field. The Director has
  `recipe_expand_preview` (plan diff and affected span).
- **Formats (#84).** `plan.format` + `sections` follow a library format: section order and coverage, duration
  shares (±10%), clip counts, required cues (waived for a text-free reel), transition and recipe palettes, the
  drop and the closing phrase. check_plan lists each section problem. Four seeded formats:
  `hook-build-peak-outro`, `pov-story`, `before-after`, `countdown`. Recipes and formats are validated against
  a 12-clip, 120 BPM reference reel (G8) and offered in the Director's library digest.
- **Director authoring of recipes and formats (#86).** The Director drafts recipes (`macro`) and formats
  (`format`) inline with `asset_schema` (schema, timing variables, worked examples), `asset_draft` (checked at
  once against the reference reel; a recipe's uses are pinned for it), `asset_validate`, `asset_save` (published
  at once: no picture, no visual QA) and `asset_fork`. A recipe or format authored in the run while the library
  has one with mostly the same tags must be justified in `invention.why` by name. `reuse_rate` and an opt-in
  live eval measure how often the Director reuses fitting library structures.
- **Little planet (#89).** A camera keyframe's `projection: "planet"` and a clip's `planet: {hold_s, unroll_s}`
  intro open a shot as a stereographic little planet and unroll it smoothly into the flat camera path. Reframe
  renders such clips through a second (stereographic) v360 mixed by sendcmd; the stereographic view converges
  on the flat view's direction and centre scale before a short crossfade. Clips without a planet keep their
  reframe fingerprints and render exactly as before.
- **Seeded recipes (#85).** `speed-ramp-reveal`, `match-cut-on-lean` (a whip with horizon-roll hints for the
  Cameraman), `tiny-planet-intro` (the little-planet primitive) and `beat-drop-whip-montage`, each validated
  on the reference reel with a golden expansion (`tests/golden/recipes/`). `set_camera_hint` gains `roll` and
  `planet`. Stitching, tracking and the Cameraman work on the expanded plan, so a re-timed clip is stitched in full.
- **Text styles (#88).** `CueStyle.animation` accepts a `text-style` asset ref. A text style is a whitelisted
  ASS override-tag program (≤ 12 keyframes of `\fscx \fscy \frz \frx \fry \alpha \1a-\4a \blur \bord
  \shad \fsp`, plus `move`, `clip` and `org` relative to the text block, per line or per word with a
  stagger) with numeric bounds; editz compiles it to `\t()` tags and never accepts free ASS text. The native
  presets are seeded as `text-pop`, `text-slide`, `text-fade`, `text-typewriter`, `text-words`,
  `text-bounce` and `text-mask`, which lower to the existing animations unchanged.
- **Graphic templates v2 (#87).** A template's number params may be `animatable`, and its manifest may carry
  `keyframes` (seconds after the graphic starts) that animate them; a plan graphic's own keyframes replace the
  template's. Keyframed graphic assets render a frame sequence in previews and validation, so the contact sheet
  shows the motion at nine fixed progress points. Templates are still sanitised raw and after every fill; SVG
  animation elements stay forbidden.

### Fixed

- **Looks no longer turn blue skies grey.** ffmpeg's `colorbalance` with `pl=1` (preserve lightness) maps any colour
  with a channel at full scale to grey: after a look's saturation boost, a clear sky at (115, 187, 255) came out
  (183, 183, 183), so the ride reel's skies looked posterised. Looks now bake colour balance without it, and a
  library look baked from another chain than its colour gives today is re-baked the first time it is used.
- **A vehicle-mounted ride is action footage (#46, #25).** Without GPS speed, gyro variance alone called the owner's
  motorbike rides travel (0.20 / 0.08 vs 0.5). `[candidates] action_gyro_sustained` (0.2 rad/s) now also makes a
  source action when even its calmest tenth of seconds keeps turning (0.30 / 0.26 on those rides); a handheld shot
  with still moments stays travel.
- **No golden hour at noon (#46).** Without GPS time, a candidate shot between 10:30 and 14:30 by the camera's
  local clock (Insta360 file name) is never golden hour (`golden_basis: "clock"`); warm subjects in midday light
  had flagged 38 of 40 candidates.
- **`editz probe` shows the real picture size (#45).** For a pre-stitched X5 `.insv` it printed the SDK's logical
  1920x1920; it now prints the 3264x2176 stream with the SDK size in brackets. Nothing downstream used the SDK
  size for these files (stitching, footage listing and import already read the stream).

- **Bike forward per moment (#65).** `editz heading` measures, every half second, where the bike points in a
  pre-stitched (world-stabilised) source: gyro heading change corrected by an ego-template match on a small sampled
  equirect. The Cameraman sees each clip's bike forward and may give bike-relative yaws (`yaw_ref: "bike"`), which
  editz bakes into stitched keyframes that follow the drifting heading; shot variety is judged against it.
- **The rider rule (#65).** `[camera] rider` (`auto` | `avoid` | `allow`): for a tank/handlebar mount the
  Cameraman's submit is refused while a clip's frames look into the rider zone in any format (`rider_mean`,
  `rider_peak`), and QA re-checks the saved camera paths as major brief issues.

### Changed

- **`--auto` does not export over a major brief issue (#65).** QA marks issues that miss the brief (`brief: true`);
  one that is still major after the send-backs stops the run at checkpoint 2 with the issues listed.

## [0.7.0] - 2026-10-20

This milestone release contains source and release notes only. The v0.5.0 standalone binaries remain the
latest binary release; install this version from source.

### Added

- **Generative asset library (#70–82).** Immutable, content-addressed transitions, effects, filters, looks and
  graphics, with strict manifests, parameter schemas, dependency pins, project overlays and rebuildable search.
  Owner reviews, favourites, rejection, deletion and restore are preserved in an audit log; deleted assets
  remain readable by existing locked plans, while rejection blocks reuse.
- **Bounded Tier 1 rendering.** Typed filter graphs and transition expressions compile through a whitelist.
  Synthetic reference renders check frames, endpoints, black frames, flicker, determinism and render cost;
  a separate bounded visual review checks intent and near copies. Eleven built-in transitions/effects retain
  their existing behavior. A graph can extend the native spherical whip without changing its camera sweep.
- **Crafter and Colorist authoring.** The Director can request assets with required fallbacks. Crafter drafts,
  previews and validates them before checkpoint 1; Colorist can publish looks and filters. Draft limits,
  the shared authoring budget, completed results and frozen library suggestions survive resumes.
  `--invent off|low|normal|bold` controls invention; the default is `low`.
- **Plan expansion and owner controls.** Asset references, parameter keyframes, effect stacks and reel filters
  resolve into `plan.expanded.json` and `assets.lock.json`. `editz expand`, the `editz library` commands, an
  offline review page and “New this run” checkpoint panels expose previews, validation, usage and cost.
  `editz checkpoint <project> --reject-asset <ref>` persists rejection and reviews the fallback.
- **Legacy migration.** `editz library migrate` imports existing LUT and SVG libraries without overwriting
  them, validates imports and seeds built-ins. Existing plans and legacy look grain retain their behavior.

### Compatibility

- The exact packaged push-in and whip keep their native camera renderer. Its measured cost is reported
  separately from filter limits; all newly authored processing remains subject to strict limits, including
  filters layered on a native whip. Previewing an authored whip on arbitrary 2D clips is unsupported; its
  reference preview uses genuine spherical camera motion.
- Renderer plugins, new generated graphics workflows and custom agent roles remain later milestones.

## [0.5.0] - 2026-10-19

The first full release with standalone binaries: the binaries, `install.sh` and the Homebrew formula are published to the
public tap (`beprajwal/homebrew-tap`). It carries the v0.4.0 (reel quality, run brief) and v0.5.0 (graphics,
transitions, effects) milestones: SVG graphics, beat-snapped transitions and a 360 whip pan, effects and kinetic
text, a run brief with footage selection by capture time, phone-sized text, shot variety, a moving hook and
true-peak-safe exports.

### Added
- **Standalone binaries on the public tap.** `curl -fsSL https://raw.githubusercontent.com/beprajwal/homebrew-tap/main/install.sh | bash` or `brew install beprajwal/tap/editz`; the platforms built and smoke-tested for this release are listed in its notes. On a platform without a binary, `install.sh` and the formula stop with a clear message (`install.sh --uv` installs the wheel).
- **Effects and kinetic text (#38).** A clip's `effects`: `push_in` (fov push in reframe), `vignette_pulse` (on the beat), `flash` (a drop), `glow`, seeded `grain`; all opt-in, deterministic and one filter each. New text `animation`s: `words` (per-word beat reveal), `bounce`, `mask` (masked reveal).
- **Transitions (#37).** A clip's `transition` (into it): `dissolve`, `slide`, `zoom`, `blur` (xfade with held-frame handles) or `whip` (a 360 yaw sweep between clips of the same source, made in reframe, with motion blur). Centred on the cut and snapped to beats (`frames` or `beats`), so cut times, frame counts and A/V sync are unchanged. The Director uses them sparingly.
- **No black frames.** Compose records and export refuses any black frame (`blackdetect`, one frame is enough) or black edge band in a video; QA sees compose's result.
- **Graphics (#36).** A `graphics` list in plan.json puts SVG templates on screen (title card, lower-third, location tag, sticker, speed/altitude callout from GPS telemetry, GPS route badge), rendered with resvg in the reel's fonts, placed in each format's safe zone (anchor, point or `auto`), animated (`fade`, `slide`, `pop`, keyframed params rendered as a PNG sequence) and drawn under the captions. `editz graphics list|preview`; your own templates in `[paths] graphics_dir`. Every SVG is sanitised against a whitelist (no script, foreignObject, external refs, event handlers, DTD/entities; size and element caps). The Director may pick graphics (checked by `check_plan`); QA flags graphics outside the safe zone or over text; `editz doctor` reports the renderer.
- **Run brief and footage selection (#59).** `editz run --brief "<text>"` / `--brief-file <md>` gives every agent the creative direction as a trusted, escaped `<user_brief>` block (Scout: what to look for; Director: story, hook, captions, music, clips; Colorist: mood; Cameraman: what to favour; QA: does the draft deliver it); saved with the run options, so `--resume` keeps it. `--since` / `--until` pick footage by capture time (Insta360 file name, else container `creation_time`, else mtime; local time; a date-only `--until` covers the day), combined with `--use`. `editz footage list <project> [--since --until --use] [--json]` shows each source's capture time and its origin, duration and resolution.
- **Start-of-run intake.** On a terminal, `editz run` without `--brief`/`--auto`/`--resume` asks a short, skippable questionnaire (direction, mood, audience, footage, moments, length, reels, platforms, formats, text, music, look, auto-approve); answers become flags and a structured brief. The `/editz-reel` skill and the Codex instructions ask everything up front, write `projects/<p>/brief.md`, show the resolved footage and settings and start once the user confirms.

### Fixed
- **`editz doctor` in the standalone binary** reports the bundled SVG renderer: the resvg check renders a probe SVG and reads the module's own version (a Nuitka build has no package metadata). The binary smoke tests cover `doctor` and `graphics list`.
- **A brief can ask for no text.** With `--brief`/`--brief-file`, the Director may submit a reel with no cues at all; `check_plan` no longer demands a hook cue then (a reel with text still needs its hook).
- **Export true peak on every preset (#53).** Audio is mastered with a band-limited, 4x-oversampled true-peak limiter below the ceiling, the AAC file is measured after the encode and redone with more headroom while it overshoots; export re-masters the draft's audio for each preset (192 kbps reels/tiktok failed at +0.1 dBTP before). The true-peak check has no slack left.
- **Beat tracker octave errors (#56).** Tempo estimates are halved or doubled towards 110 BPM when the onsets between the beats say so (Funkorama: 200.8 -> 101 BPM); local tempo windows stay in the global octave. Beats cache version 5; `music scan` refreshes the BPM of unchanged files.
- **"Caption covers the subject" false positives (#58).** The camera's own rider/vehicle (a ~95° track on a bike-mounted 360 camera) is no longer a caption obstacle unless the Cameraman names it in `subjects`.

### Changed
- **Text sizes for phones (#55).** Defaults: hook 176 px (9% of a 1920 frame), captions 104 (5.4%), CTA 116 (6%); the hook gets a heavy outline + drop shadow unless it needs a box; landscape frames scale text to 0.6 of the short-side rule (the same share of their height).
- **Shot variety (#54).** The Cameraman states each clip's `forward_yaw` and its paths are checked: several angle classes (forward, look-back, side, up/down, moving reveal), at most half static forward views, at least one move, no near-identical consecutive views, still 9:16 views at most 80° wide (default fov 62).
- **The hook opens on motion (#57).** The Director sees each candidate's hook energy/rank (gyro, scene change, look over its best opening) and `check_plan` refuses a first clip below the top tier or calmer than the source's median second; the hook clip's camera must move in its first second.
- Music catalog: free-form tags, moods and genres; an `attribution` field (printed in `audio_cue.txt` with the licence).

## [0.3.0] - 2026-10-19

### Added
- **Output formats.** 9:16 stays the default; one edit can also render 16:9, 4:5, 1:1, 4:3 or a custom `W:H` (`editz run --aspects 9:16,16:9,4:5`, `--aspect` on reframe/compose/export). New export presets: `youtube` (16:9), `feed` (4:5, 1:1), `master` (any). Each format keeps the 9:16 vertical field of view (wide formats capped at 120° horizontal), has its own safe zones, caption sizes, generations and fingerprints; agents plan, frame, QA and approve every format.
- **Pre-stitched footage.** Sources already stitched by the camera/app (EAC cubemap or equirect `.insv`) are detected at probe time and stitched with ffmpeg `v360` instead of MediaSDK (`[sources.<id>] layout` overrides).

### Fixed
- Resume freshness uses the same per-format fingerprint as compose (safe zones, fonts, placement, sizes…); QA needs real frames for every format; the SDK path fails loudly on flat single-colour output.

## [0.2.0] - 2026-10-19

### Added
- **No-API-key agent runners.** `editz run --runner claude-code` uses your existing Claude Code login; `--runner codex` uses your Codex (ChatGPT) login; `--runner auto` (default) picks claude-code → codex → sdk. Sessions are locked down: built-in tools off, only editz's MCP tools allowed, user settings/hooks/memory not loaded.
- **`editz mcp-serve`**: a stdlib-only stdio MCP server exposing each agent call's tools and `submit_result`, with `--selftest`.
- **Interactive mode** (`--runner interactive`): exits 10 for a pending agent task and 11 for a checkpoint; `/editz-reel` skill, `.claude/agents/` and `.codex/agents/` definitions generated from one source by `editz agents export-defs`; `editz checkpoint`, `editz agents pending`, `editz agents codex`.
- `editz run --resume` reuses the saved run options (budget, runner, …); changed flags need `--override-options`.

### Changed
- Budgets: subscription logins (confirmed claude.ai / ChatGPT) are enforced by tokens, turns and time; API-key or unknown logins are always charged (estimate or per-call cap), never $0. `usage.json` records `auth` and `cost_source` per call.

### Fixed / hardened
- Process supervision for external CLIs (group-wide escalation, repeated Ctrl-C, blocked stdin, hung tools holding locks), task tokens binding interactive submissions, durable checkpoint feedback, image-content digests in request identity, and many more from independent review (#21).

## [0.1.1] - 2026-10-19

### Added

- Standalone binary tooling (Nuitka): `scripts/build-binary.sh` builds `editz-bin` for macOS arm64 and Linux (about 60 MB tarball with a sha256; linux-arm64 and macos-arm64 validated locally), `install.sh` installs it by default (sha256-verified, unique install dir, atomic launcher switch, no uv; `--uv/--wheel/--extras` keeps the Python wheel path) and the Homebrew formula template for `beprajwal/homebrew-tap` uses the same files. **No binaries, wheel or tap release are published for this version**: artifacts come with the first full (`--local-publish`) release; until then install from source or use the v0.1.0 wheel.
- `scripts/ci-local.sh`: local CI (shellcheck, macOS and Linux-container suites, optional binary builds and smoke tests) with a summary block and `results.json`.
- `scripts/release.sh --local-publish`: validate, tag, push, private release, public tap release and formula from this machine; only validated platforms are advertised.
- `scripts/release.sh --notes-only`: tag, push and a GitHub release with the changelog notes and no files (artifacts come only with the full release); `docs/RELEASING.md` documents the procedure, timings and gotchas.
- `editz agents check` explains that the standalone binary has no SDK runner.

### Changed

- GitHub Actions workflows are manual-only (`workflow_dispatch`) and pinned to ubuntu-24.04; local CI is the source of truth.
- Beat analysis (`editz beats`, music, compose) runs on editz's own numpy-only backend (onset strength, tempo autocorrelation with a log-normal prior, Ellis dynamic-programming beat tracking, tempo-change aware) instead of librosa. Results match librosa on test material (BPM within 1%, beat F-measure >= 0.9 at 70 ms). `[music] beat_backend = "auto" | "editz" | "librosa"`; librosa (with numba and scipy) is now an optional extra (`uv sync --extra librosa`) and no longer a core dependency. Beat times are refined onto the actual attack (sample-accurate, within about 5 ms) with a bass-bed-proof detector. Beat caches are keyed per backend (analysis version 4), so existing caches are recomputed.

## [0.1.0] - 2026-10-19

First tagged release.

### Added

- Plan 1: editz foundation, the Insta360 SDK container image (`editz build-image`, `editz sdk`, `editz doctor`) and the stitch spike.
- Plan 2a: projects, C++ SDK shims, `probe`, `telemetry`, `stitch-frames` and `import-stitched`.
- Plan 2b: analysis with `proxy`, `candidates`, `beats`, `music` and `track`.
- Plan 2c: looks, the `.cube` LUT library, the font library and text previews.
- Plan 2d: `reframe`, `compose` (dynamic captions, beat sync) and `export` for several platforms.
- Plan 3: agent orchestrator with five subagents, checkpoints, `editz run` (`--reels`, `--auto`) and `editz agents check|eval`.
- Short-form vertical video focus, new brand, README and brand assets.
- Packaging: `uv build` wheel and sdist ship the container context and agent prompts; `build-image --vendor <dir>` and `[paths] vendor_dir` for installed wheels.
- CI workflow and tag-driven release workflow, `scripts/release.sh`.
- `install.sh` (curl-able installer, also a release asset).

### Changed

- `[sdk] runtime` defaults to `auto` (apple/container if installed and running on macOS, else `docker`, else `podman` on Linux) and accepts `podman`; `editz doctor` is OS-aware (Rosetta and apple/container checks only on macOS; Docker/Podman engine, context and amd64 emulation checks with engine-specific hints).
- Outside a git checkout (installed wheel) projects, music, models, luts and fonts default to the current directory instead of the package directory.

### Fixed

- Peak picking treats a run of equal scores as one plateau, so float noise at the end of a flat descending tail no longer adds a spurious highlight window (differed between FFmpeg builds); candidates are recomputed on resume (`CANDIDATES_VERSION` 3).
- Linux portability: `gradients speed=0` is out of range on ffmpeg 6.1; source-extension detection no longer depends on `Path.suffix` semantics of dotted names (changed in Python 3.14).
- Stage completion is verified against artifacts; untrusted retry notes and tool results; unknown cost is never free.
- Forced scout rescoring, send-back hygiene, budget hard stop, scout cache, compose send-back and resume hints.
- Beat-snap, loudness trimming, exact frame rates and cache invalidation in the reel pipeline; strict edit schemas.
