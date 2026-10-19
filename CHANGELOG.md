# Changelog

All notable changes to editz are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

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
- `install.sh` (curl-able installer, also a release asset) and a Homebrew formula (tap `beprajwal/homebrew-tap`) with `scripts/render-formula.sh` and `scripts/publish-tap.sh`.

### Changed

- Outside a git checkout (installed wheel) projects, music, models, luts and fonts default to the current directory instead of the package directory.

### Fixed

- Stage completion is verified against artifacts; untrusted retry notes and tool results; unknown cost is never free.
- Forced scout rescoring, send-back hygiene, budget hard stop, scout cache, compose send-back and resume hints.
- Beat-snap, loudness trimming, exact frame rates and cache invalidation in the reel pipeline; strict edit schemas.
