# Releasing editz

GitHub Actions is manual-only (the private repo has no usable Actions minutes), so releases are made from a
developer machine. Local CI is the source of truth; the scripts below are tested offline with fake `gh`/`git`/`uv`/CI
(`tests/test_release_local.py`, `test_publish_manifest.py`, `test_ci_local.py`, `test_install_release.py`).

## Two kinds of release

| Command | What it does | Artifacts |
| --- | --- | --- |
| `scripts/release.sh <bump> --notes-only` | bump version, roll `[Unreleased]` into a dated CHANGELOG section, commit `release: vX.Y.Z`, tag that exact SHA, push, create the GitHub release with the changelog section as notes | none |
| `scripts/release.sh <bump> --local-publish` | the full release: validate, build, tag, push, private release with files, public tap release, formula | wheel, sdist, binaries, checksums, `install.sh`, `validated.json` |

Intermediate versions are notes-only. Artifacts (and the tap) come only with a full release, so builds happen once.
`<bump>` is `major|minor|patch|X.Y.Z`. Both modes refuse a dirty tree, a branch other than `main`, and a `main` that is
behind or ahead of `origin/main`; HEAD and the tree must stay unchanged between the steps. To resume after a partial
failure re-run with the explicit version (`scripts/release.sh 0.1.1 --notes-only`): every step is idempotent (an
existing tag at the release commit is accepted, an existing release gets its notes refreshed or its assets re-uploaded
with `--clobber`).

## Before any release

1. Notes under `## [Unreleased]` in `CHANGELOG.md` (the script refuses an empty section).
2. Everything merged to `main`, each PR with the `scripts/ci-local.sh` summary block in a comment.
3. `gh auth status` logged in as the owner (it must reach both `beprajwal/editz` and `beprajwal/homebrew-tap`).

## The full release, step by step

```bash
EDITZ_REQUIRE=macos-arm64,linux-arm64 scripts/release.sh patch --local-publish
```

`EDITZ_REQUIRE` lists the platforms that MUST have a validated binary (the run fails before tagging otherwise);
whatever is built and smoke-tested is what the formula and release notes advertise, nothing else.

1. **Bump and commit locally** (no tag). This commit is the one that gets tested and tagged.
2. **Validate**: `scripts/ci-local.sh --binaries` on that commit. It takes a frozen copy (`git archive <sha>`) and runs
   everything from it: shellcheck (pinned 0.11.0), the macOS suites (core and `--extra agents`), the Linux suites in
   an Ubuntu 24.04 container (core and agents), the macOS arm64 binary build + smoke tests, the Linux binary build +
   smoke tests in an Ubuntu 22.04 container (glibc 2.35, so the binary runs on current LTS distros). Smoke tests run
   from a temp dir with isolated configs (`tests/test_binary.py`, `EDITZ_BIN=...`), including the wheel-vs-binary
   beats parity. `build/ci-local/results.json` records SHA, tree hash, per-step results and each binary's sha256.
3. `scripts/validated.py make` checks the results and the files in `dist/` and writes `dist/validated.json`.
4. **Identity gates** run before building, tagging, pushing, the private release and the tap release: HEAD is still the
   release commit, the tree is clean, and the results are for exactly that SHA and tree. On drift the script stops and
   prints why; it never resets or discards anything. A failed validation takes back the release commit only if it is
   still HEAD and the tree is clean (`git reset --keep`), otherwise it tells you what to undo.
5. **Tag** the tested SHA, **push** `<sha>:refs/heads/main` and the tag.
6. **Private release**: `gh release create vX.Y.Z` with wheel, sdist, `install.sh`, binary tarballs + `.sha256`,
   `validated.json`, notes = the changelog section.
7. **Public tap** (`beprajwal/homebrew-tap`): release `editz-vX.Y.Z` with the binaries and `install.sh`, then
   `Formula/editz.rb`, `install.sh`, `README.md` on `main`. `scripts/validated.py verify` re-checks the manifest, the
   requested tag and the sha256 of every artifact and sidecar before any upload.

Release candidates (`vX.Y.Z-rc1`) become prereleases and never touch the stable formula or `install.sh`'s "latest".

### Timings (Apple silicon laptop, native arm64 Linux container)

| Step | Time |
| --- | --- |
| macOS suite, core / agents | about 4 min each |
| Linux suites in the container (apt, uv sync, both variants) | about 12 min |
| macOS binary, cold / with warm ccache | 10 min / 4 min |
| Linux arm64 binary in the container, cold | about 15-20 min |
| Whole `ci-local.sh --binaries` | 45-60 min |
| linux-x86_64 binary in an amd64 container (apple/container, Rosetta), cold | about 17 min |

linux-x86_64 (v0.5.0): `ci-local.sh --binaries` builds one Linux arch per run, so the amd64 binary is built in a second
container from the same frozen copy, while or after the main run, writing into the same `build/ci-local`:

```bash
O=build/ci-local   # after ci-local.sh has created $O/frozen
container run --rm -m 6g -c 4 --arch amd64 -e LABEL=linux-x86_64 -v "$PWD/$O/frozen:/src:ro" -v "$PWD/$O:/out" \
  ubuntu:22.04 bash /src/scripts/ci-local-linux.sh binary
```

Its `binary-linux-x86_64.tsv` row (status, tarball, sha256) is then appended to the steps in `results.json` (only when
ok; `ok` is recomputed) and `EDITZ_REQUIRE=macos-arm64,linux-arm64,linux-x86_64 scripts/release.sh X.Y.Z
--local-publish` reuses those results. Under Rosetta the build and its 11 smoke tests pass; the full test suite is not
run on x86_64 (`ci-local.sh --amd64` does that, slowly). If the amd64 build fails, delete its tarball from
`build/ci-local/bin` before publishing: the formula then gets `depends_on arch: :arm64` on Linux and `install.sh` says
the release has no linux-x86_64 binary.

## End-to-end check after a full release (on the Mac, leaving the user's setup untouched)

```bash
# 1. curl install into a scratch prefix
curl -fsSL https://raw.githubusercontent.com/beprajwal/homebrew-tap/main/install.sh | bash -s -- --prefix "$TMPDIR/e2e"
"$TMPDIR/e2e/bin/editz" --version && "$TMPDIR/e2e/bin/editz" doctor
# 2. beats parity on a synthetic click track against the wheel (same numbers, 120.2 BPM, drop at 8.0 s)
# 3. Homebrew
brew install beprajwal/tap/editz && editz --version && brew test editz
brew uninstall editz && brew untap beprajwal/tap    # leave Homebrew clean (and any dependencies it pulled in)
```

## Gotchas met on the way

- **Homebrew's uutils `arch`** shadows `/usr/bin/arch` and breaks Nuitka (it runs `arch -arm64`).
  `scripts/build-binary.sh` puts `/usr/bin` first on macOS when it detects that.
- **ccache only hits with a stable build path**: the build runs in `build/binary` (wiped each time, not `mktemp`).
  A cold Nuitka compile of the dependency tree is about 47 CPU-minutes; warm is under 5 minutes of wall time.
- **Do not edit a script while it runs**: bash reads scripts incrementally, so an edit mid-build corrupted a 10-minute
  build at packaging time. Long scripts are wrapped in `main() { ...; }; main "$@"`; for experiments run a copy.
- **librosa/numba cannot be bundled by Nuitka** (compiled functions have no bytecode for numba; `cache=True` needs
  source files and still fails). Beat analysis is numpy-only (`editz/beatnp.py`); librosa, numba, scipy and sklearn
  are excluded from the binary (`--nofollow-import-to`), which also took the tarball from 158 MB to 61 MB.
- **The binary executable is `editz-bin`**, not `editz`: the package-data directory is called `editz` and Nuitka
  refuses a conflicting name. The installer and the formula link `editz` to it.
- **Isolated `PATH` in tests hides a managed Python** on minimal hosts (Ubuntu containers have no system python3,
  uv's is not on the fixture's PATH). The scripts take their interpreter from `EDITZ_PYTHON` (default `python3`) and
  `tests/sandbox.py: python_env()` sets it for every fixture that builds its own PATH. A minimal-Ubuntu run of the
  release/install tests (`ubuntu:24.04` + uv only) catches this before the long matrix does.
- **Shared hosts**: another agent's broad `pkill -f ci-local`/`pytest` silently killed two of my multi-minute
  `ci-local.sh` runs (no output, no summary). Run long matrices under a distinct process name (e.g. a symlink
  `scripts/zz-run.sh` -> `ci-local.sh`, listed in `.git/info/exclude`) and check the PID file before waiting on one.
- **`container run` does not forward signals** (apple/container #1941). Killing the script that started a container
  leaves the container running: stop it by ID (`container ls`, `container kill <id>`). Stop only processes you
  started; never `pkill -f pytest` (it kills other people's test runs).
- **Python 3.14+ changes `Path('...insv').suffix`**; the repo pins `.python-version` to 3.12 and `project.py` no longer
  depends on it. Ubuntu 24.04's ffmpeg 6.1 rejects `gradients speed=0` (fixed).
- **Colima** only mounts `$HOME` and has a fixed CPU count: `editz doctor` reports `[sdk] cpus` above the engine's
  CPUs. Images loaded from apple/container may need `docker tag <id> editz-sdk:<ver>` before the engine finds them.
- **Browser downloads** carry the macOS quarantine flag (`xattr -dr com.apple.quarantine <dir>`); curl and Homebrew
  downloads do not. Developer ID signing and notarization are not set up.
- **An empty tap repo** cannot hold a release (no commit to tag): the first publish needed one seed commit
  (`README.md`) on the tap's `main` before `publish-tap.sh` could create `editz-v0.5.0`.
- **Linux tarballs are about twice the macOS one** (135-145 MB vs 63 MB): unpacked, `pyarrow/` is 138 MB on Linux
  against 15 MB on macOS (the Arrow shared libraries appear to be copied twice), plus numpy's OpenBLAS (#67).
- **`TAP_GITHUB_TOKEN`** (issue #19) is only for the manual `release.yml` workflow; `--local-publish` uses the local
  `gh` login. A fine-grained PAT with Contents read/write on `beprajwal/homebrew-tap` only, stored with
  `gh secret set TAP_GITHUB_TOKEN -R beprajwal/editz`.
