# Changelog

All notable changes to editz are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Changed

- Beat analysis (`editz beats`, music, compose) runs on editz's own numpy-only backend (onset strength, tempo autocorrelation with a log-normal prior, Ellis dynamic-programming beat tracking, tempo-change aware) instead of librosa. Results match librosa on test material (BPM within 1%, beat F-measure >= 0.9 at 70 ms). `[music] beat_backend = "auto" | "editz" | "librosa"`; librosa (with numba and scipy) is now an optional extra (`uv sync --extra librosa`) and no longer a core dependency. Beat caches are keyed per backend (analysis version 2), so existing caches are recomputed.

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
