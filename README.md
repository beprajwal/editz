<p align="center">
  <img src="docs/assets/banner.svg" alt="editz: 360° footage → short-form vertical video" width="100%">
</p>

<p align="center">
  <img alt="status: early development" src="https://img.shields.io/badge/status-early%20development-FF5F6D">
  <img alt="Python 3.12" src="https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white">
  <img alt="macOS Apple silicon" src="https://img.shields.io/badge/macOS%2026-Apple%20silicon-000000?logo=apple&logoColor=white">
  <img alt="apple/container 1.5.0" src="https://img.shields.io/badge/apple%2Fcontainer-1.5.0-8B5CF6">
  <img alt="Insta360 MediaSDK 3.1.5" src="https://img.shields.io/badge/Insta360%20MediaSDK-3.1.5-FFC15E">
  <img alt="ffmpeg" src="https://img.shields.io/badge/ffmpeg-9-007808?logo=ffmpeg&logoColor=white">
  <img alt="Claude Agent SDK" src="https://img.shields.io/badge/Claude-Agent%20SDK-D97757">
  <img alt="uv" src="https://img.shields.io/badge/uv-managed-DE5FE9?logo=uv&logoColor=white">
</p>

# <img src="docs/assets/logo.svg" alt="" width="40" align="top"> editz

Turn Insta360 X5 360° footage into ready-to-post short-form video: Instagram Reels, YouTube Shorts and TikTok from one edit, in 9:16 by default and in 16:9, 4:5, 1:1, 4:3 or any W:H from the same edit.

A team of Claude subagents works over a deterministic media CLI:

- **Scout** finds the interesting moments.
- **Director** plans a beat-synced 30 s edit with hook text and captions.
- **Colorist** grades the clips and saves each look as a reusable `.cube` LUT.
- **Cameraman** frames the shot inside the 360° sphere (9:16 by default; every other format follows the same path).
- **Editor/QA** checks the result.

Stitching, cleanup and stabilisation run through the official **Insta360 MediaSDK**. It's a Linux x86_64 library, so editz runs it in a lightweight amd64 container (Apple's [`container`](https://github.com/apple/container), under Rosetta) on an Apple silicon Mac. Everything runs locally, and no GPU is needed.

> **Status: early development.** The local reel pipeline includes analysis, agent planning, framing, grading,
> composition and export. v0.7 adds a reusable generative asset library. This milestone ships source and release
> notes only; v0.5.0 remains the latest standalone binary release. See [Roadmap](#roadmap).

## How it works

```
.insv footage ──► probe · telemetry · proxy ──► candidates ──► Scout ──► Director ──► ★ checkpoint 1
                                                                                         │
final/<platform>.mp4 ◄── export ◄── ★ checkpoint 2 ◄── QA ◄── compose ◄── grade ◄── reframe ◄── Cameraman ◄── stitch selected frames
```

- **Cheap until you approve.** Analysis runs on low-res proxies (`.LRV` or a fast stitch). Gyro, GPS and exposure telemetry shortlist the moments, so the vision models only judge candidates.
- **Stitch only what's used.** MediaSDK has no trim API, so editz exports just the frames in the approved plan, at full quality.
- **Two checkpoints.** You approve the plan before the slow stitch, and the draft before export. `--auto` skips both.
- **Resumable.** Every stage writes its output into `projects/<name>/`. Re-running skips finished work.

The design is in [`docs/superpowers/specs/2026-10-18-editz-design.md`](docs/superpowers/specs/2026-10-18-editz-design.md).

## Requirements

- macOS (Apple silicon) or Linux (x86_64 or arm64), Python 3.12 (uv installs it), ffmpeg
- A container runtime for the Insta360 SDK image (amd64), picked by `[sdk] runtime = "auto"`:

  | Host | Runtime used |
  | --- | --- |
  | macOS | [apple/container](https://github.com/apple/container/releases) when installed and running (needs Rosetta: `softwareupdate --install-rosetta --agree-to-license`); otherwise the `docker` CLI against its current context (Docker Desktop, Colima, OrbStack, Rancher Desktop, ...) |
  | Linux | `docker` (any engine its context points at), else `podman` |

  Set `runtime = "container" | "docker" | "podman"` to force one. x86_64 hosts run the amd64 image natively; arm64 hosts need amd64 emulation (Rosetta, `colima start --arch x86_64`, or qemu-user-static/binfmt on Linux). `editz doctor` checks all of this and prints the fix.
- For text (`text-preview`, `compose`): an ffmpeg with libass. On macOS Homebrew's `ffmpeg` has none: `brew install ffmpeg-full` adds a keg-only build that editz finds by itself (or set `[text] ffmpeg`). Distro ffmpeg packages on Linux include libass.
- The Insta360 Linux SDK zip (`Linux_CameraSDK-2.1.8_MediaSDK-3.1.5.zip`), from Insta360's developer program
- About 50 GB of free disk for the first image build. The image is ~12 GB unpacked, and the builder cache needs room while it builds.

## Quick start

```bash
uv sync
scripts/vendor-sdks.sh ~/Downloads/Linux_CameraSDK-2.1.8_MediaSDK-3.1.5.zip   # → container/vendor/ (gitignored)
uv run editz build-image        # builds editz-sdk:3.1.5
uv run editz doctor             # checks runtime, Rosetta, image, ffmpeg, MediaSDK, software GL
uv run editz build-image --fx   # optional: the Tier 2 sandbox image (docs/tier2-sandbox.md)
```

Run any SDK binary inside the container:

```bash
uv run editz sdk -m ~/Movies/editz/samples:/in:ro -m ./out:/out -- \
  MediaSDKTest -inputs /in/clip.insv -output /out/clip.mp4 -stitch_type optflow -disable_cuda
```

Work with a project:

```bash
uv run editz new trip ~/Movies/editz/footage/        # links .insv/.lrv/.insp, writes projects/trip/project.json
uv run editz add trip ~/Movies/editz/more-footage/   # adds new recordings; `editz relink` if footage moves
uv run editz probe trip                              # frames, fps, duration per source
uv run editz telemetry trip                          # gyro / exposure / GPS → parquet
uv run editz stitch-frames trip --job job.json       # full-quality stitch of selected frames → stitched/<key>/
```

Analyse footage and music:

```bash
uv run editz proxy trip                 # low-res equirect proxies (LRV or ffmpeg on the .insv)
uv run editz candidates trip            # scored 2–8 s moments + keyframes from telemetry, scenes, look
uv run editz music scan                 # catalog music/ (BPM, beats, energy, tags)
uv run editz beats <track>              # beat grid for one track
uv sync --extra vision                  # optional: YOLO + ByteTrack (AGPL-3.0)
uv run editz track trip <source-id>     # subject tracks; add --stitched <key> for final-frame space
```

Looks, fonts and text:

```bash
uv run editz bake-lut look.json                      # colour params -> luts/<name>.cube + .json (+ thumbnail)
uv run editz looks                                   # the LUT library; `editz looks thumb <name>` re-renders one
uv run editz grade-preview still.jpg --look warm-film --out p.png        # agent tool (prints JSON)
uv run editz grade clip.mp4 --look warm-film --out graded.mp4             # LUT + grain + vignette
uv run editz fonts sync                              # curated Google Fonts set -> fonts/ (pinned, sha256-checked)
uv run editz fonts add MyFont.ttf --tags bold,playful --role display
uv run editz text-preview still.jpg --font "Anton,Inter" --hook "Into the clouds" --caption "Day 3" --show-safe-zone --out t.png
```

Build a reel from a plan (Plan 3's agents write these files; you can hand-write them too):

```bash
uv run editz schema plan --out plan.schema.json     # JSON schema for reels/<n>/plan.json (also: camera)
uv run editz reframe trip --reel 1                  # stitched frames + camera.json → clips in each format
uv run editz compose trip --reel 1                  # speed ramps, look, captions (libass), music → draft.mp4
uv run editz export trip --reel 1 --platforms reels,shorts,tiktok
uv run editz export trip --reel 1 --aspects 16:9    # just one of the plan's formats (plan.json "formats")
```

Output formats: 9:16 (1080×1920) is the default. A plan can add others (`"formats": ["16:9", "4:5"]`, or
`editz run --aspects 9:16,16:9,4:5`); each is reframed, captioned and exported on its own, from the same edit:

| Format | Size | Exported for (default) |
| --- | --- | --- |
| 9:16 | 1080×1920 | `reels`, `shorts`, `tiktok` |
| 16:9 | 1920×1080 | `youtube` (`youtube.mp4`) |
| 4:5, 1:1 | 1080×1350, 1080×1080 | `feed` (`feed.mp4`, `feed-1x1.mp4`) |
| 4:3, any W:H | 1440×1080, short side 1080 | `master` (`master-4x3.mp4`) |

Sizes live in `[output.sizes]`; each platform lists the formats it takes and a safe zone per format. A camera
keyframe's `fov` is the horizontal field of a 9:16 frame: other formats keep its vertical field (16:9 is capped
at 120° wide), and `camera.json` may give a format its own keyframes (`overrides`).

Let the agents make the reels. They can run four ways (`[agents] runner`, or `editz run --runner`):

| Runner | Pays with | Needs | Isolation of the agent sessions |
| --- | --- | --- | --- |
| `claude-code` | your Claude Code login | `claude` logged in | no built-in tools, only editz's MCP tools, no user settings/hooks/plugins/CLAUDE.md (checked from the session's init message); runs under your `~/.claude` login |
| `codex` | your Codex login | `codex` logged in | `--ignore-user-config`, read-only sandbox, approvals never, shell/web/image tools off, only editz's MCP tools (code-mode host and a blocked apply_patch remain) |
| `sdk` | `ANTHROPIC_API_KEY` | `uv sync --extra agents` | the strictest: `--bare`, its own config dir, no built-in tools |
| `interactive` | the Claude Code or Codex session you're in | Claude Code or Codex | subagents get only their editz MCP tools; the session itself keeps its own permission settings |

`auto` (the default) picks `claude-code`, else `codex`, else `sdk`, whichever is installed and logged in.

```bash
uv sync --extra agents                  # Claude Agent SDK 0.2.163, for the sdk runner
uv run editz agents check               # which runner each agent gets; logins, extras, models, budgets (no model calls)
uv run editz run trip                   # stops at two checkpoints: review/plan.html, review/reel-<n>.html
uv run editz run trip --runner codex --auto --reels 3 --length 25 --platforms reels,shorts
uv run editz run trip --aspects 9:16,16:9,4:5      # one edit, three formats (add one later the same way)
uv run editz run trip --from cameraman  # redo from a stage (finished stages are skipped otherwise)
uv run editz agents eval trip --runs 3  # Scout + Director evals (real model calls, capped by --budget-usd)
```

Tell the agents what you want, and which footage to use:

```bash
uv run editz footage list trip          # capture time (and its origin: filename/metadata/mtime), duration, resolution
uv run editz footage list trip --since 2025-07-12 --until 2025-07-12 --json
uv run editz run trip --brief "Golden-hour ride with friends, chill; English captions; end on the lake" \
  --since 2025-07-12T16:00 --until 2025-07-12 --use 'VID_*_00_*'
uv run editz run trip --brief-file brief.md        # a longer, structured brief (Markdown)
```

- `--brief "<text>"` / `--brief-file <path>` (one or the other): the creative direction (idea, story arc, mood,
  audience, hook, captions and their language, exact text, CTA, music mood, look, effects, moments to include or
  avoid). Every agent gets it as your trusted intent: Scout scores for it, the Director builds the story, hook,
  captions, music and clips around it, the Colorist matches its mood, the Cameraman favours what it asks for, and
  QA checks the draft delivers it. It is saved with the run, so `--resume` keeps it.
- `--since` / `--until`: only footage shot in that range (ISO date or datetime, local time; a date-only `--until`
  covers that whole day). The capture time comes from the Insta360 file name (`VID_YYYYMMDD_HHMMSS_*`), else the
  container's `creation_time`, else the file's mtime. Combines with `--use` (both must match); a range that
  matches nothing is an error. (`editz footage list` also takes them as `--from` / `--to`; on `editz run`,
  `--from` is the stage to redo from.)
- Run `editz run` in a terminal without `--brief`, `--auto` or `--resume` and it first asks a short
  questionnaire: idea, mood and audience, footage (words, globs, dates), moments, length, reels, platforms,
  formats, hook/captions/CTA, music and audio, look and style, and whether to auto-approve the checkpoints.
  Enter skips any question (the default, or the agents decide). Answers become the run's flags plus a
  structured brief (saved as `runs/<ts>/brief.md`). It never asks with `--auto`, when stdin isn't a terminal,
  or with the `interactive` runner.

Inside a Claude Code session, `/editz-reel trip` first asks you everything up front (one or two batches of
questions with defaults: direction, footage, formats, text, music, look, budget, auto-approve), writes the brief
to `projects/trip/brief.md`, shows the footage it resolved (`editz footage list`) and the settings, and starts
once you confirm (Codex does the same from `AGENTS.md`). Then it runs everything there: `editz run trip --runner interactive`
exits with code 10 when an agent task waits (the skill dispatches the matching `editz-<agent>` subagent, which
talks to `editz mcp-serve --interactive` from `.mcp.json`) and 11 at a checkpoint (it shows you the plan or the
draft and records your answer with `editz checkpoint trip --approve | --edit | --feedback "..." | --look <name>`),
then carries on with `editz run trip --resume` (same options, budget and runner) until the export is done.
`editz agents pending trip` shows what is waiting. In Codex, start the session with `uv run editz agents codex`
and follow `AGENTS.md`. Outside this repo (an installed editz or the standalone binary), run
`editz agents export-defs` in the folder you open Claude Code in: it writes the subagents and Codex roles, the
`/editz-reel` skill, editz's section of `AGENTS.md`, and merges the `editz_<agent>` servers into that folder's
`.mcp.json` (your other servers and instructions stay as they are).

The runners work the same on macOS and Linux (x86_64 and arm64): `claude` and `codex` are found on PATH or in
their installers' usual folders, the MCP server is editz itself (`editz mcp-serve`, standard library only, so the
standalone binary needs nothing extra), and `editz agents check` runs `editz mcp-serve --selftest`.

Budgets are hard stops per run (`[agents] max_usd_per_run`, `max_tokens_per_run`) and per call (`max_usd`,
`max_tokens`, `max_turns`, `timeout_s`). What they mean depends on the runner:

| Runner | Dollars | Hard limits |
| --- | --- | --- |
| `sdk` (API key, billed per call) | the SDK's estimate; if missing, tokens × `[agents.prices]`, else the call's whole `max_usd`: unknown cost is never free | dollars, tokens, turns, time |
| `claude-code`, `codex` with a login **confirmed as a subscription** (claude.ai / ChatGPT) | `$0` billed per call (`cost_source: "subscription"`) unless you price the model in `[agents.prices]`: then tokens × price (`"estimated"`) also counts against the dollar budget | tokens (`max_tokens`, `max_tokens_per_run`), turns, time; plus dollars if priced |
| `claude-code`, `codex` with an API-key or unidentified login | billed like `sdk`: the CLI's figure, else tokens × `[agents.prices]`, else the call's whole `max_usd`; `cost_source` is `estimated` or `cap`, never `$0` | dollars, tokens, turns, time |
| `interactive` | not counted: editz can't see the session | the session's own limits |

editz detects each run, from `claude auth status` and `codex login status`, whether the login is a subscription,
an API key (`api_key`) or unknown; only a positively confirmed subscription is `$0` (it never charges the
per-call dollar cap for an unpriced model, which would stop a run early for no real cost). `usage.json` records
each call's `cost_source` and `auth` (`subscription`, `api_key`, `unknown`), and `editz agents check` shows both
the billing of each login and these semantics. Only prices you write in `[agents.prices]` count as yours for a
subscription. `editz agents check` prints all of this for your config. Using a consumer subscription or login through automated, headless CLI calls may be
governed by the provider's terms of use and plan limits; check Anthropic's and OpenAI's current terms for your
plan before relying on it.

### Vehicle-mounted footage: bike forward and the rider

Footage the camera or app already stitched (an X5 `.insv` stored as an EAC cubemap) is world-stabilised: the horizon
stays level and the picture holds the world's heading, so the bike's direction of travel drifts around the 360
frame as the road turns. `editz heading <project>` (run automatically before the Cameraman, cached in
`heading/<source>/heading.json`) measures where the bike points every half second: the gyro's heading change,
corrected against a template of everything that rides along (tank, handlebars, rider) matched in a small
equirect sampled from the file. The Cameraman sees each clip's bike forward and can give yaws relative to it
(`yaw_ref: "bike"`): editz then turns the view with the bike, so a forward shot stays on the road.

With the camera on the tank, the rider is centimetres away and any view to the side or back is a close-up of an
arm or a jacket. `[camera] rider` (`auto` by default: on whenever a heading was measured; `avoid` or `allow` to
force it) keeps the rider out: the Cameraman's submit is refused, naming the clip, the format and the moment,
while more than `rider_mean` (10%) of a clip's frames or `rider_peak` (35%) of any moment looks into the rider
zone in any format, and QA reports the same check on the saved `camera.json`. With `--auto`, a major QA issue
against the brief (or this rule) that the send-backs did not fix stops the run before export instead of being
approved. Raw dual-fisheye sources have no stitched space to sample, so they get no estimate (the Cameraman states
forward per clip as before); set `rider = "allow"` for a selfie-stick shot where the rider is the subject.

### Generative asset library

The Director can reuse an existing asset or request a transition, effect or filter with a required fallback.
Crafter builds and validates requests before checkpoint 1. Colorist publishes its look proposals and can
author additional looks or reel filters. Every new asset passes numeric render checks and a bounded visual
review before publication. Invention defaults to `low`; `off` keeps reuse and the usual three Colorist look
proposals while disabling optional asset creation.

```bash
uv run editz run trip --invent normal
uv run editz library migrate                         # validate/import legacy libraries and seed built-ins
uv run editz library list --kind effect --json
uv run editz library show glow@1
uv run editz library preview glow@1 --params strength=0.2 -o glow.mp4
uv run editz library review --open                    # local, offline owner review page
uv run editz library fav glow@1
uv run editz library reject glow@1 --note "Too strong"
uv run editz expand trip --reel 1                     # inspect resolved plan and immutable pins
uv run editz checkpoint trip --reject-asset glow@1    # reject during a checkpoint and review its fallback
```

Assets live at `$EDITZ_LIBRARY`, `[paths] library_dir`, or the XDG data directory (`~/.local/share/editz/library`
by default). A project's `library/` directory overlays that shared library. References use `name@version`
with an optional `#hash` pin. Expansion writes `plan.expanded.json`, `assets.lock.json` and provenance while
preserving the authored `plan.json`. Deletion moves an object to trash; existing locked plans can still read
it. Rejection blocks it immediately. `library restore`, `diff`, `reindex`, `calibrate` and `gc --dry-run` support
maintenance; garbage collection deletes eligible tombstones only with `--apply`.

```json
{
  "transition": {"type": "asset", "asset": {"ref": "dissolve@1"}, "frames": 12},
  "effects": {"stack": [{"ref": "glow@1", "params": {"strength": 0.2}}]}
}
```

Reel-wide `filters` use the same `{ref, params, keyframes}` shape. Numeric parameter keyframes use progress
`p` from 0 to 1. Existing native effects run before the asset stack. Drafts, quotas, visual-review inputs and
completed request outcomes persist across resumes; “New this run” panels show previews, status and costs.
The library's default authoring share is 35% of the run's dollar budget.
The agent-facing `asset_schema` tool includes three worked examples for each supported visual engine.
Published assets record the request, known runner/model and a hash of the actual system and task text;
the hash excludes image bytes, and unknown runner defaults remain unset.

New processing is capped at 120 ms per 1080p frame for transitions, 40 ms for effects/filters and 25 ms for
reel-wide filters, plus a total reel allowance. The exact packaged push-in and whip preserve their native
spherical camera renderer, with its cost reported separately. A graph with `base: "whip"` keeps that camera
motion while its added processing remains capped. Its preview uses spherical reference footage; an arbitrary
2D `--on` clip cannot supply the required camera context.

For migration with the interactive runner, use `library migrate --project trip --runner interactive` and
resume that same command after each pending QA task. Legacy LUT/SVG files remain intact. Future milestones
cover additional graphics authoring, renderer plugins and custom agent roles.

### Graphics

Plans can put SVG graphics on screen: a title card, lower-third, location tag, sticker, a speed/altitude callout
(from GPS telemetry with `"@speed"` / `"@altitude"`) and a GPS route badge. They are rendered with resvg
(`resvg-py`, bundled; `editz doctor` checks it) in the reel's font pair, placed in the format's safe zone and
drawn under the captions, so they work in every output format.

```bash
uv run editz graphics list
uv run editz graphics preview callout --param value=64 --param label=SPEED --aspect 9:16 -o callout.png
```

```json
"graphics": [{"template": "location-tag", "params": {"label": "Baglung highway"}, "start_s": 0.5, "end_s": 3.0},
             {"template": "callout", "params": {"value": 0}, "start_s": 8.0, "end_s": 11.0, "animation": "pop",
              "keyframes": [{"t": 0, "params": {"value": 0}}, {"t": 0.8, "params": {"value": 62}}]}]
```

`placement` is an anchor (`top-left` … `bottom-right`), a point `{"x", "y"}`, `auto` (the least busy corner,
clear of subjects and text) or unset (the template's own); `animation` is `fade` (default), `slide`, `pop` or
`none`. Your own templates go in the graphics library (`[paths] graphics_dir`, default `graphics/`) as
`<name>.svg` + `<name>.json` (copy a built-in from `editz/graphics_templates/`). Every SVG is treated as untrusted
and sanitised against a whitelist: no scripts, `foreignObject`, images, styles, event handlers, external
`href`/`url()`, DOCTYPE or entities, and capped in size and element count.

### Transitions

Cuts are hard cuts unless a clip names a `transition` (into it from the clip before): `dissolve`, `slide`
(`direction`), `zoom`, `blur` (ffmpeg `xfade`) or `whip`, a 360-native whip pan: between two clips of the same
source, reframe sweeps the camera fast out of the first clip's view and into the second's (never round the back of
the sphere, where a bike-mounted camera sees the rider) and compose adds motion blur.
Every transition is centred on its cut, so cuts stay on the beat and the reel keeps its exact frame count and
sync; the length is `frames` (even) or `beats` of the track (default half a beat, a quarter for whip).

```json
{"id": "c04", "source": "VID_..._055", "in_s": 45.0, "out_s": 47.4, "transition": {"type": "whip", "direction": "right"}}
```

### Effects and kinetic text

Opt-in, subtle and deterministic: a clip's `effects` can push in through the field of view (`push_in`, a real
optical push on the sphere), pulse a vignette on the beat (`vignette_pulse`), brighten briefly on a drop
(`flash`), add a soft glow (`glow`) or seeded film grain (`grain`). Text styles add kinetic `animation`s: `words`
(each word appears on its own beat), `bounce` (scale bounce) and `mask` (a masked slide-up reveal).

```json
{"id": "c03", "source": "VID_..._054", "in_s": 14.0, "out_s": 16.4, "effects": {"push_in": 0.1, "vignette_pulse": true}}
"styles": {"hook": {"font": "display", "animation": "words"}}
```

### Sound effects

A plan's `sfx` list puts synthesised sound effects (library assets of kind `sound`) on the reel. Each cue names
its `sound` (an asset use: `ref`, optional `params`), `at` (reel seconds or an anchor), `align` (`start`, `peak`
(default) or `end`: which point of the sound lands on `at`), `gain_db` (-30..+6) and `pan` (-1..1). Anchors keep a
cue on its moment when the edit is retimed:

| Anchor | Lands on |
|---|---|
| `cut:<clip>` | the cut into that clip (the first clip's is 0 s) |
| `beat:<n>`, `downbeat:<n>`, `drop:<n>` | the n-th (1-based) beat / downbeat / drop of the music from reel time 0 |
| `cue:<hook\|caption\|cta>[:<n>]` | the start of the n-th text cue of that role |
| `ramp:<clip>[:<n>]` | the n-th speed change inside that clip (where a ramp ends) |

```json
"sfx": [{"sound": {"ref": "whoosh-air@1"}, "at": "cut:c04"},
        {"sound": {"ref": "riser-soft@1", "params": {"len_beats": 2}}, "at": "ramp:c03", "align": "end", "gain_db": -3},
        {"sound": {"ref": "impact-sub@1"}, "at": "drop:1", "align": "start"}]
```

Sounds are synthesised by editz itself (`editz/sfx.py`: NumPy, seeded, sample-exact, no samples or downloads)
from a small patch of nodes (oscillators, seeded noise, envelopes, filter sweeps, pan, drive, delay, reverb,
reverse). The library ships `whoosh-air`, `whoosh-low`, `swish`, `riser-soft`, `riser-tension`, `swell` (a
reversed cymbal-like wash), `impact-sub`, `sub-drop`, `hit-snap` and `glitch-tick`; lengths are seconds
(`len_s`) or beats (`len_beats`, so a riser ends exactly on its anchor). Every sound passes numeric gates
(exact length, true peak <= -1 dBTP, no DC, deterministic). Listen with
`editz library preview riser-soft@1 --param len_beats=4 --bpm 96 -o riser.wav` (or `-o riser.png` for the
waveform).

**Auto-sfx** (`[sfx] auto = "subtle"`, the default; `"bold"` or `"off"`): expansion adds a whoosh whose peak
lands on every non-cut transition (`whoosh-low` under a whip), a `riser-soft` ending where each slow-motion
stretch speeds up again, and an `impact-sub` on every `flash` and on the music's first drop (`bold`: the first
three, and louder). They are written into `plan.expanded.json` with `"auto": true`, so a re-run repeats them, and a
rejected sound is simply left out.

**Mixing.** Compose renders every cue sample-accurately into a stereo sfx bus (`sfx.wav` in the draft's folder),
sets the music to `[sfx] bed_lufs`, ducks it under the bus (`sidechaincompress`), limits the bus at
`bus_limit_db` and masters the mix exactly like the music alone: -14 LUFS, the 4x-oversampled true-peak limiter
at -1 dBTP and the AAC retry loop, on every export preset. A `_silent` export keeps the sfx (only the music is
removed, so the in-app track plays under the whooshes): its audio is the bus at its level in the master, under
the same ceiling. `audio_cue.txt` lists the cues.

An anchor that isn't on the reel is a plan error. `auto` marks the cues the auto-sfx pass writes into
`plan.expanded.json`; an authored cue on the same anchor (or within 0.25 s) replaces the automatic one.

Compose and export check every video for black frames (`blackdetect`) and black edges; export refuses a file
that has any.

Measure stitch speed on your machine:

```bash
scripts/spike.sh ~/Movies/editz/samples/clip.insv
```

## Configuration

`config.toml` is looked up in this order: `$EDITZ_CONFIG`, then `./config.toml`, then the repo root.

```toml
[sdk]
runtime = "auto"        # auto | container | docker | podman
image = "editz-sdk:3.1.5"
cpus = 8
memory = "16g"
gl = "xvfb"             # or "egl"
# rosetta = false
```

## Install

editz runs on macOS (Apple silicon) and Linux. The editz repository is private, so full releases are published to the public tap repo `beprajwal/homebrew-tap`; installing needs no login.

Standalone binaries (Python and all libraries bundled) are published from v0.5.0 for **macOS arm64** (~63 MB download), **Linux arm64** (~135 MB) and **Linux x86_64** (~145 MB), glibc 2.35+ (Ubuntu 22.04 or newer). Each release lists its platforms; on one without a binary, `install.sh` and `brew` stop with a clear message (use `install.sh --uv`).

```bash
curl -fsSL https://raw.githubusercontent.com/beprajwal/homebrew-tap/main/install.sh | bash
curl -fsSL https://raw.githubusercontent.com/beprajwal/homebrew-tap/main/install.sh | bash -s -- --version v0.5.0 --dry-run
brew install beprajwal/tap/editz        # Homebrew (macOS and Linuxbrew), same binaries
```

`install.sh` downloads the binary tarball for your OS/arch, verifies its sha256, unpacks it to `<prefix>/share/editz/<version>-<id>` (default prefix `~/.local`, `--prefix <dir>`) and points `<prefix>/bin/editz` at it. A failed (up)grade never replaces a working install. It needs no uv and no sudo, and it reports missing runtime tools (ffmpeg, `ffmpeg-full` for libass text on macOS, a container runtime, Rosetta or qemu) with the commands to install them, without installing anything itself.

Python wheel instead (the source repo is private: `gh auth login` or `GITHUB_TOKEN` first):

```bash
curl -fsSL https://raw.githubusercontent.com/beprajwal/homebrew-tap/main/install.sh | bash -s -- --uv --extras agents,vision
gh release download v0.5.0 --repo beprajwal/editz --pattern '*.whl' && uv tool install ./editz-*.whl
```

The standalone binary has no agent SDK runner (`editz agents check` says so); use the wheel with `--extras agents` for that. `EDITZ_TAP`, `EDITZ_REPO`, `EDITZ_PREFIX` and `EDITZ_RELEASE_URL` override the tap, fallback repo, prefix and download base; `install.sh --help` lists everything. Binaries downloaded with a browser carry macOS's quarantine flag: `xattr -dr com.apple.quarantine <dir>` (curl and Homebrew downloads do not).

**From source**

```bash
git clone git@github.com:beprajwal/editz.git && cd editz
uv sync --extra agents && uv run editz --version
```

Notes for an installed wheel or binary: projects, music, models, luts and fonts default to the current directory (a checkout uses the repo root). `editz build-image` needs your own Insta360 SDK files: `editz build-image --vendor <dir>` (or `[paths] vendor_dir` in `config.toml`); the directory holds `mediasdk.deb`, `metadatasdk/` and `mediasdk-dev/include/` as produced by `scripts/vendor-sdks.sh`.

## Development

```bash
uv run pytest           # unit tests; no container or footage needed
EDITZ_NETWORK_TESTS=1 uv run pytest -m network   # real `fonts sync` from GitHub (~1 min)
EDITZ_LIVE_AGENTS=1 uv run pytest -m live_agents   # real Claude calls, one tiny reel, capped at $1 (needs ANTHROPIC_API_KEY)
EDITZ_BIN=<path to editz-bin> uv run pytest -m binary tests/test_binary.py   # smoke-test a standalone binary
EDITZ_LIVE_CLAUDE_CODE=1 uv run pytest -m live_claude_code   # the same reel through your Claude Code login
EDITZ_LIVE_CODEX=1 uv run pytest -m live_codex                # the same reel through your Codex login
```

- `editz/` is the CLI (typer + pydantic). It contains pure argv builders, injectable runners, and Ctrl-C handling that stops containers cleanly. Beat analysis is numpy-only (`editz/beatnp.py`); librosa is an optional comparison backend.
- `container/` holds the amd64 SDK image (Ubuntu 22.04, MediaSDK, InsMetaDataSDK, Mesa llvmpipe, Xvfb, tini) and the C++ shims.
- `docs/superpowers/` holds the design spec and implementation plans. `docs/spike/` holds measured results.

PRs merge with rebase or squash.

### Local CI is the source of truth

GitHub Actions is manual-only (`workflow_dispatch`): the private repo has no usable Actions minutes, and the workflows are kept for when that changes (or the repo goes public). Before merging, run

```bash
scripts/ci-local.sh                 # shellcheck, macOS suites (core + agents), Linux suites in an Ubuntu 24.04 container
scripts/ci-local.sh --binaries      # also build + smoke-test the standalone binaries (host and Linux, Ubuntu 22.04 base)
scripts/ci-local.sh --amd64         # run the Linux container as linux/amd64 (emulated on arm64 hosts: slow)
```

It needs a clean tree, uses apple/container, docker or podman (`EDITZ_CONTAINER`), exits non-zero on failure and prints a summary block (SHA, OS/arch, counts per suite): paste it into the PR body. It also writes `build/ci-local/results.json`, which `release.sh --local-publish` consumes.

### Releasing

See [docs/RELEASING.md](docs/RELEASING.md) for the full procedure, timings and gotchas. In short, with a clean, up-to-date `main` and notes under `## [Unreleased]` in `CHANGELOG.md`:

```bash
scripts/release.sh minor --notes-only      # bump, tag, push, GitHub release with the changelog notes, no files
scripts/release.sh patch --local-publish   # the full release: local CI + binaries, private release, public tap
```

Brand assets live in `docs/assets/`: `logo.svg`, `banner.svg` (README header), `cover.svg`, and `social-preview.png` (1280×640, for GitHub's social preview).

## Roadmap

| Plan | Scope | State |
| --- | --- | --- |
| 1 | Container foundation, `build-image` / `sdk` / `doctor`, stitch spike | ✅ done — GO, ~0.9 fps DYNAMICSTITCH+FlowState at 3840×1920 (10-frame sample) |
| 2a | Projects, C++ SDK shims, `probe` / `telemetry` / `stitch-frames` / `import-stitched` | ✅ done (real X5 video verified) |
| 2b | `proxy`, `candidates`, `beats`, `music`, `track` | ✅ done (real X5 proxy + tracking verified) |
| 2c | Looks and `.cube` LUT library, font library, text previews | ✅ done |
| 2d | `reframe`, `compose` (dynamic captions, beat sync), `export` | ✅ done (real X5 reel exported for all three platforms) |
| 3 | Agent orchestrator, five subagents, checkpoints, `--reels` / `--auto` | ✅ done (scripted agents end to end; live run opt-in) |
| 4 | Agents without an API key: `claude-code`, `codex` and `interactive` runners, `editz mcp-serve`, `/editz-reel` | ✅ done (v0.2.0) |
| 5 | Output formats: 9:16 default, 16:9, 4:5, 1:1, 4:3, custom W:H from one edit | ✅ done (9:16 + 16:9 + 4:5 from one real X5 edit) |

## Notes

- The Insta360 SDK binaries and headers are proprietary and are **not** in this repo. `scripts/vendor-sdks.sh` extracts them locally from your own SDK download.
- Platforms: each output format keeps its text inside every selected platform's safe zone for that format, and `export` writes one file per (platform, format) from presets in `config.toml`.
- Music: editz cuts to whatever is in `music/`. Each export also comes as a silent version plus an audio cue, so you can attach a trending sound inside the app.
