#!/usr/bin/env bash
# Render packaging/homebrew/editz.rb.tmpl for a release: scripts/render-formula.sh vX.Y.Z > editz.rb
# Copy the output to Formula/editz.rb in https://github.com/beprajwal/homebrew-tap.
# Downloads the release sdist (gh release download; needs `gh auth login` while the repo is private)
# and fills in the version and sha256. Output goes to stdout.
set -euo pipefail

usage() { echo "Usage: scripts/render-formula.sh vX.Y.Z [--repo owner/name]" >&2; }

tag=""
repo="${EDITZ_REPO:-beprajwal/editz}"
while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --repo) repo="${2:?--repo needs a value}"; shift 2 ;;
    v[0-9]*) tag="$1"; shift ;;
    *) usage; exit 2 ;;
  esac
done
[ -n "$tag" ] || { usage; exit 2; }

root="$(cd "$(dirname "$0")/.." && pwd)"
version="${tag#v}"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

gh release download "$tag" --repo "$repo" --pattern "editz-${version}.tar.gz" --dir "$tmp" >&2
sha="$(shasum -a 256 "$tmp/editz-${version}.tar.gz" | cut -d' ' -f1)"
sed -e "s/@VERSION@/${version}/g" -e "s/@SHA256@/${sha}/g" "$root/packaging/homebrew/editz.rb.tmpl"
