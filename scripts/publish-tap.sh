#!/usr/bin/env bash
# Publish a release to the public Homebrew tap:
#   scripts/publish-tap.sh vX.Y.Z (--manifest dist/validated.json | --dist <dir>) [--notes file]
# Creates (or updates) release editz-vX.Y.Z on the tap with the validated binary tarballs (+ .sha256) and install.sh,
# then pushes Formula/editz.rb, install.sh and README.md to the tap's main branch. Only platforms in the manifest
# (or, with --dist, the tarballs found there) are published and advertised. Safe to re-run after a partial failure.
# vX.Y.Z-rc1 and friends: a prerelease on the tap only; the stable formula and install.sh are left alone.
# Needs GH_TOKEN (or an authenticated gh) with contents:write on the tap repo.
# Environment: EDITZ_GH (gh), EDITZ_GIT (git), EDITZ_TAP (default beprajwal/homebrew-tap).
set -euo pipefail

PY="${EDITZ_PYTHON:-python3}"   # the interpreter for the small JSON helpers (validated.py and friends)
require_python() {
  command -v "$PY" > /dev/null 2>&1 || { echo "error: python3 is required (put it on PATH or set EDITZ_PYTHON)" >&2; exit 1; }
}

usage() { echo "Usage: scripts/publish-tap.sh vX.Y.Z (--manifest <validated.json> | --dist <dir>) [--notes <file>]" >&2; }

work=""

main() {
  require_python
  local tag="" dist="" manifest="" notes="" tap="${EDITZ_TAP:-beprajwal/homebrew-tap}"
  local gh="${EDITZ_GH:-gh}" git="${EDITZ_GIT:-git}"
  while [ $# -gt 0 ]; do
    case "$1" in
      -h|--help) usage; exit 0 ;;
      --dist) dist="${2:?}"; shift 2 ;;
      --manifest) manifest="${2:?}"; shift 2 ;;
      --notes) notes="${2:?}"; shift 2 ;;
      v[0-9]*) tag="$1"; shift ;;
      *) usage; exit 2 ;;
    esac
  done
  [ -n "$tag" ] || { usage; exit 2; }
  [ -n "$manifest" ] || [ -n "$dist" ] || { usage; exit 2; }

  # Every path becomes absolute before anything is changed or entered (the tap checkout below changes directory).
  local root
  root="$(cd "$(dirname "$0")/.." && pwd)"
  if [ -n "$manifest" ]; then manifest="$(cd "$(dirname "$manifest")" && pwd)/$(basename "$manifest")"; fi
  if [ -n "$notes" ]; then notes="$(cd "$(dirname "$notes")" && pwd)/$(basename "$notes")"; fi
  if [ -n "$manifest" ]; then
    # nothing is uploaded unless the manifest, the requested tag and every artifact on disk agree
    "$PY" "$root/scripts/validated.py" verify "$manifest" "$tag" || exit 1
  fi
  local -a files=() platforms=() render_args=()
  local target f
  if [ -n "$manifest" ]; then
    dist="$(cd "$(dirname "$manifest")" && pwd)"
    while IFS= read -r target; do platforms+=("$target"); done < <("$PY" "$root/scripts/validated.py" platforms "$manifest")
    render_args=(--manifest "$manifest")
  else
    dist="$(cd "$dist" && pwd)"
    for target in macos-arm64 linux-arm64 linux-x86_64; do
      if [ -f "$dist/editz-${tag}-${target}.tar.gz" ]; then platforms+=("$target"); fi
    done
    render_args=(--dist "$dist")
  fi
  [ "${#platforms[@]}" -gt 0 ] || { echo "no platforms to publish" >&2; exit 1; }
  for target in "${platforms[@]}"; do
    for f in "$dist/editz-${tag}-${target}.tar.gz" "$dist/editz-${tag}-${target}.tar.gz.sha256"; do
      [ -f "$f" ] || { echo "missing $f" >&2; exit 1; }
      files+=("$f")
    done
  done

  work="$(mktemp -d)"
  trap 'rm -rf "${work:-}"' EXIT
  local supported="${platforms[*]}"
  cp "$root/install.sh" "$work/install.sh"
  chmod +x "$work/install.sh"
  files+=("$work/install.sh")

  local -a notes_args=(--notes "editz ${tag}: standalone binaries for ${supported}, plus install.sh.")
  if [ -n "$notes" ]; then notes_args=(--notes-file "$notes"); fi
  local -a pre=()
  case "$tag" in *-*) pre=(--prerelease) ;; esac

  local rtag="editz-${tag}"
  if "$gh" release view "$rtag" --repo "$tap" > /dev/null 2>&1; then
    "$gh" release upload "$rtag" "${files[@]}" --repo "$tap" --clobber
  else
    "$gh" release create "$rtag" "${files[@]}" --repo "$tap" --title "editz ${tag}" ${pre[@]+"${pre[@]}"} "${notes_args[@]}"
  fi

  if [ "${#pre[@]}" -gt 0 ]; then
    echo "prerelease ${tag}: published the release assets only; Formula/editz.rb and install.sh unchanged"
    return 0
  fi

  mkdir "$work/checkout"
  cd "$work/checkout"
  "$git" init -q -b main repo
  cd repo
  "$git" remote add origin "https://github.com/${tap}.git"
  if [ -n "${GH_TOKEN:-}" ]; then
    "$git" config http.https://github.com/.extraheader "AUTHORIZATION: basic $(printf 'x-access-token:%s' "$GH_TOKEN" | base64 | tr -d '\n')"
  else
    "$gh" auth setup-git > /dev/null 2>&1 || true
  fi
  if "$git" fetch -q origin main 2> /dev/null; then "$git" reset -q --hard FETCH_HEAD; fi
  mkdir -p Formula
  "$root/scripts/render-formula.sh" "$tag" "${render_args[@]}" > Formula/editz.rb
  cp "$work/install.sh" install.sh
  cp "$root/packaging/homebrew/tap-README.md" README.md
  "$git" add -A
  if "$git" diff --cached --quiet; then
    echo "tap already up to date"
  else
    "$git" -c user.name="editz release" -c user.email="noreply@github.com" commit -q -m "editz ${tag}"
    "$git" push -q origin HEAD:main
    echo "pushed Formula/editz.rb, install.sh and README.md to ${tap}@main"
  fi
}

main "$@"
