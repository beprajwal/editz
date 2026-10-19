#!/usr/bin/env bash
# Publish a release to the public Homebrew tap: scripts/publish-tap.sh vX.Y.Z [--dist dist] [--notes file]
# Creates/updates release editz-vX.Y.Z on the tap with the binary tarballs (+ .sha256) and install.sh, then pushes
# Formula/editz.rb, install.sh and README.md to the tap's main branch.
# Needs GH_TOKEN (or an authenticated gh) with contents:write on the tap repo.
set -euo pipefail

usage() { echo "Usage: scripts/publish-tap.sh vX.Y.Z [--dist <dir>] [--notes <file>]" >&2; }

tag=""
dist="dist"
notes=""
tap="${EDITZ_TAP:-beprajwal/homebrew-tap}"
while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --dist) dist="${2:?}"; shift 2 ;;
    --notes) notes="${2:?}"; shift 2 ;;
    v[0-9]*) tag="$1"; shift ;;
    *) usage; exit 2 ;;
  esac
done
[ -n "$tag" ] || { usage; exit 2; }

root="$(cd "$(dirname "$0")/.." && pwd)"
dist="$(cd "$dist" && pwd)"
rtag="editz-${tag}"
files=()
for target in macos-arm64 linux-arm64 linux-x86_64; do
  for f in "$dist/editz-${tag}-${target}.tar.gz" "$dist/editz-${tag}-${target}.tar.gz.sha256"; do
    [ -f "$f" ] || { echo "missing $f" >&2; exit 1; }
    files+=("$f")
  done
done
files+=("$root/install.sh")

notes_args=(--notes "editz ${tag}: standalone binaries for macOS arm64 and Linux x86_64/arm64, plus install.sh.")
[ -z "$notes" ] || notes_args=(--notes-file "$notes")

# vX.Y.Z-rc1 and friends: a prerelease on the tap; the stable formula, install.sh and README stay untouched, and
# install.sh's "latest" never picks a prerelease (an explicit --version vX.Y.Z-rc1 still works).
pre=()
case "$tag" in *-*) pre=(--prerelease) ;; esac

if gh release view "$rtag" --repo "$tap" >/dev/null 2>&1; then
  gh release upload "$rtag" "${files[@]}" --repo "$tap" --clobber
else
  gh release create "$rtag" "${files[@]}" --repo "$tap" --title "editz ${tag}" "${pre[@]}" "${notes_args[@]}"
fi

if [ "${#pre[@]}" -gt 0 ]; then
  echo "prerelease ${tag}: published the release assets only; Formula/editz.rb and install.sh unchanged"
  exit 0
fi

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
cd "$work"
git init -q -b main repo
cd repo
git remote add origin "https://github.com/${tap}.git"
if [ -n "${GH_TOKEN:-}" ]; then
  git config http.https://github.com/.extraheader "AUTHORIZATION: basic $(printf 'x-access-token:%s' "$GH_TOKEN" | base64 | tr -d '\n')"
else
  gh auth setup-git >/dev/null 2>&1 || true
fi
if git fetch -q origin main 2>/dev/null; then git reset -q --hard FETCH_HEAD; fi
mkdir -p Formula
"$root/scripts/render-formula.sh" "$tag" --dist "$dist" > Formula/editz.rb
cp "$root/install.sh" install.sh
cp "$root/packaging/homebrew/tap-README.md" README.md
git add -A
if git diff --cached --quiet; then
  echo "tap already up to date"
else
  git -c user.name="editz release" -c user.email="noreply@github.com" commit -q -m "editz ${tag}"
  git push -q origin HEAD:main
  echo "pushed Formula/editz.rb, install.sh and README.md to ${tap}@main"
fi
