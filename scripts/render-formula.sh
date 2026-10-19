#!/usr/bin/env bash
# Render packaging/homebrew/editz.rb.tmpl: scripts/render-formula.sh vX.Y.Z [--dist dist] > Formula/editz.rb
# Reads the three tarball checksums (editz-vX.Y.Z-<os>-<arch>.tar.gz.sha256) from --dist (default dist/);
# urls point at the public tap release editz-vX.Y.Z.
set -euo pipefail

usage() { echo "Usage: scripts/render-formula.sh vX.Y.Z [--dist <dir>]" >&2; }

tag=""
dist="dist"
tap="${EDITZ_TAP:-beprajwal/homebrew-tap}"
while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --dist) dist="${2:?--dist needs a dir}"; shift 2 ;;
    v[0-9]*) tag="$1"; shift ;;
    *) usage; exit 2 ;;
  esac
done
[ -n "$tag" ] || { usage; exit 2; }

root="$(cd "$(dirname "$0")/.." && pwd)"
text="$(cat "$root/packaging/homebrew/editz.rb.tmpl")"
text="${text//@VERSION@/${tag#v}}"
for target in macos-arm64 linux-arm64 linux-x86_64; do
  name="editz-${tag}-${target}.tar.gz"
  sumfile="$dist/${name}.sha256"
  [ -f "$sumfile" ] || { echo "missing $sumfile" >&2; exit 1; }
  sha="$(cut -d' ' -f1 "$sumfile")"
  key="$(printf '%s' "$target" | tr 'a-z-' 'A-Z_')"
  text="${text//@URL_${key}@/https://github.com/${tap}/releases/download/editz-${tag}/${name}}"
  text="${text//@SHA_${key}@/${sha}}"
done
printf '%s\n' "$text"
