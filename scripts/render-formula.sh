#!/usr/bin/env bash
# Render packaging/homebrew/editz.rb.tmpl: scripts/render-formula.sh vX.Y.Z [--sdist <file>] > Formula/editz.rb
# The url points at the sdist attached to the public tap release (editz-vX.Y.Z on TAP_REPO); the sha256 comes
# from the local sdist (default dist/editz-X.Y.Z.tar.gz) or, without one, a download of that public URL.
set -euo pipefail

usage() { echo "Usage: scripts/render-formula.sh vX.Y.Z [--sdist <file>]" >&2; }

tag=""
sdist=""
tap="${EDITZ_TAP:-beprajwal/homebrew-tap}"
while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --sdist) sdist="${2:?--sdist needs a file}"; shift 2 ;;
    v[0-9]*) tag="$1"; shift ;;
    *) usage; exit 2 ;;
  esac
done
[ -n "$tag" ] || { usage; exit 2; }

root="$(cd "$(dirname "$0")/.." && pwd)"
version="${tag#v}"
url="https://github.com/${tap}/releases/download/editz-${tag}/editz-${version}.tar.gz"
if [ -z "$sdist" ]; then
  sdist="$root/dist/editz-${version}.tar.gz"
  if [ ! -f "$sdist" ]; then
    tmp="$(mktemp -d)"
    trap 'rm -rf "$tmp"' EXIT
    curl -fsSL "$url" -o "$tmp/sdist.tar.gz"
    sdist="$tmp/sdist.tar.gz"
  fi
fi
sha="$(shasum -a 256 "$sdist" | cut -d' ' -f1)"
sed -e "s|@URL@|${url}|" -e "s|@SHA256@|${sha}|" "$root/packaging/homebrew/editz.rb.tmpl"
