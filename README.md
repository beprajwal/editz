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

Turn Insta360 X5 360° footage into ready-to-post short-form vertical video: Instagram Reels, YouTube Shorts and TikTok from one edit.

A team of Claude subagents works over a deterministic media CLI:

- **Scout** finds the interesting moments.
- **Director** plans a beat-synced 30 s edit with hook text and captions.
- **Colorist** grades the clips and saves each look as a reusable `.cube` LUT.
- **Cameraman** frames the 9:16 shot inside the 360° sphere.
- **Editor/QA** checks the result.

Stitching, cleanup and stabilisation run through the official **Insta360 MediaSDK**. It's a Linux x86_64 library, so editz runs it in a lightweight amd64 container (Apple's [`container`](https://github.com/apple/container), under Rosetta) on an Apple silicon Mac. Everything runs locally, and no GPU is needed.

> **Status: early development.** The container foundation and the project/probe/telemetry/stitch commands work, verified on a real X5 clip. Analysis, look/text, compose and the agent loop come next. See [Roadmap](#roadmap).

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

- Apple silicon Mac on macOS 26+, with Rosetta (`softwareupdate --install-rosetta --agree-to-license`)
- [apple/container](https://github.com/apple/container/releases) 1.5.0 (`container system start`), or Docker/Colima as a fallback
- [uv](https://docs.astral.sh/uv/), Python 3.12 (uv installs it), ffmpeg
- For text (`text-preview`, later `compose`): an ffmpeg with libass. Homebrew's `ffmpeg` has none; `brew install ffmpeg-full` adds a keg-only build that editz finds by itself (or set `[text] ffmpeg`)
- The Insta360 Linux SDK zip (`Linux_CameraSDK-2.1.8_MediaSDK-3.1.5.zip`), from Insta360's developer program
- About 50 GB of free disk for the first image build. The image is ~12 GB unpacked, and the builder cache needs room while it builds.

## Quick start

```bash
uv sync
scripts/vendor-sdks.sh ~/Downloads/Linux_CameraSDK-2.1.8_MediaSDK-3.1.5.zip   # → container/vendor/ (gitignored)
uv run editz build-image        # builds editz-sdk:3.1.5
uv run editz doctor             # checks runtime, Rosetta, image, ffmpeg, MediaSDK, software GL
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
uv run editz reframe trip --reel 1                  # stitched frames + camera.json → 9:16 clips
uv run editz compose trip --reel 1                  # speed ramps, look, captions (libass), music → draft.mp4
uv run editz export trip --reel 1 --platforms reels,shorts,tiktok
```

Let the agents make the reels (needs `ANTHROPIC_API_KEY` in the environment):

```bash
uv sync --extra agents                  # Claude Agent SDK 0.2.163 (bundles its own Claude Code CLI)
uv run editz agents check               # SDK, API key, models and budgets (no API calls)
uv run editz run trip                   # stops at two checkpoints: review/plan.html, review/reel-<n>.html
uv run editz run trip --auto --reels 3 --length 25 --platforms reels,shorts --budget-usd 8
uv run editz run trip --from cameraman  # redo from a stage (finished stages are skipped otherwise)
uv run editz agents eval trip --runs 3  # Scout + Director evals (real API calls, capped by --budget-usd)
```

Measure stitch speed on your machine:

```bash
scripts/spike.sh ~/Movies/editz/samples/clip.insv
```

## Configuration

`config.toml` is looked up in this order: `$EDITZ_CONFIG`, then `./config.toml`, then the repo root.

```toml
[sdk]
runtime = "container"   # or "docker"
image = "editz-sdk:3.1.5"
cpus = 8
memory = "16g"
gl = "xvfb"             # or "egl"
# rosetta = false
```

## Install

editz targets macOS on Apple silicon. The editz repository is private, so release files are published to the public tap repo `beprajwal/homebrew-tap`; installing needs no login.

```bash
curl -fsSL https://raw.githubusercontent.com/beprajwal/homebrew-tap/main/install.sh | bash
curl -fsSL https://raw.githubusercontent.com/beprajwal/homebrew-tap/main/install.sh | bash -s -- --version v0.1.0 --extras agents,vision --dry-run
brew install beprajwal/tap/editz        # Homebrew alternative (no extras)
```

The script installs uv if needed, then the release wheel with `uv tool install`, and finally reports missing runtime tools (ffmpeg, `ffmpeg-full` for libass text, apple/container, Rosetta) with the commands to install them; it installs none of them itself. If the tap is unreachable it falls back to the private source repo through `gh auth login` or `GITHUB_TOKEN`.

`EDITZ_TAP`, `EDITZ_REPO` and `EDITZ_RELEASE_URL` override the tap, fallback repo and download base; `install.sh --help` lists everything.

**From a release wheel**

```bash
gh release download v0.1.0 --repo beprajwal/editz --pattern '*.whl'   # or from the tap: gh release download editz-v0.1.0 --repo beprajwal/homebrew-tap
uv tool install ./editz-0.1.0-py3-none-any.whl            # add extras: "editz[agents] @ ./editz-0.1.0-py3-none-any.whl"
```

**From source**

```bash
git clone git@github.com:beprajwal/editz.git && cd editz
uv sync --extra agents && uv run editz --version
```

Notes for an installed wheel: projects, music, models, luts and fonts default to the current directory (a checkout uses the repo root). `editz build-image` needs your own Insta360 SDK files: `editz build-image --vendor <dir>` (or `[paths] vendor_dir` in `config.toml`); the directory holds `mediasdk.deb`, `metadatasdk/` and `mediasdk-dev/include/` as produced by `scripts/vendor-sdks.sh`.

The Homebrew formula (`packaging/homebrew/editz.rb.tmpl`, rendered by `scripts/render-formula.sh`) installs editz and its PyPI wheels into a libexec virtualenv with `uv pip`, since building librosa/numba/pyarrow as Homebrew resources is impractical; it needs network at install time.

## Development

```bash
uv run pytest           # unit tests; no container or footage needed
EDITZ_NETWORK_TESTS=1 uv run pytest -m network   # real `fonts sync` from GitHub (~1 min)
EDITZ_LIVE_AGENTS=1 uv run pytest -m live_agents   # real Claude calls, one tiny reel, capped at $1 (needs ANTHROPIC_API_KEY)
```

- `editz/` is the CLI (typer + pydantic). It contains pure argv builders, injectable runners, and Ctrl-C handling that stops containers cleanly.
- `container/` holds the amd64 SDK image (Ubuntu 22.04, MediaSDK, InsMetaDataSDK, Mesa llvmpipe, Xvfb, tini) and the C++ shims.
- `docs/superpowers/` holds the design spec and implementation plans. `docs/spike/` holds measured results.

PRs merge with rebase or squash.

### Releasing

Add notes under `## [Unreleased]` in `CHANGELOG.md` as you merge. With a clean, up-to-date `main`:

```bash
scripts/release.sh minor        # or major | patch | X.Y.Z; add --push to push main and the tag
git push origin main vX.Y.Z     # what the script prints otherwise
```

The script bumps `editz/__init__.py` (the single version source), rolls `[Unreleased]` into a dated section, commits `release: vX.Y.Z` and tags it. Pushing the tag runs `.github/workflows/release.yml`: it checks the tag equals the package version, runs the tests, `uv build`s, and creates the GitHub Release with the wheel, sdist, `install.sh` and the changelog section as notes, then publishes the same files to the tap release `editz-vX.Y.Z` and updates the tap's `Formula/editz.rb` and `install.sh` (needs the `TAP_GITHUB_TOKEN` secret: a fine-grained PAT with Contents read/write on `beprajwal/homebrew-tap` only; `gh secret set TAP_GITHUB_TOKEN -R beprajwal/editz`; without it that step is skipped; publish by hand with `GH_TOKEN=$(gh auth token) scripts/publish-tap.sh vX.Y.Z`). CI (`ci.yml`) runs the tests on Linux for every PR.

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

## Notes

- The Insta360 SDK binaries and headers are proprietary and are **not** in this repo. `scripts/vendor-sdks.sh` extracts them locally from your own SDK download.
- Platforms: one 9:16 master keeps text inside every selected platform's safe zone, and `export` writes one file per platform from presets in `config.toml`.
- Music: editz cuts to whatever is in `music/`. Each export also comes as a silent version plus an audio cue, so you can attach a trending sound inside the app.
