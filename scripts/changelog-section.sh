#!/usr/bin/env bash
# Print the CHANGELOG.md section body for one version: scripts/changelog-section.sh 0.1.0
set -euo pipefail

version="${1:?usage: changelog-section.sh X.Y.Z}"
root="$(cd "$(dirname "$0")/.." && pwd)"

body="$(awk -v v="$version" '
  /^## \[/ { if (found) exit; if (index($0, "## [" v "]") == 1) { found = 1; next } }
  found { print }
' "$root/CHANGELOG.md")"

if [ -z "$(printf '%s' "$body" | tr -d '[:space:]')" ]; then
  echo "no CHANGELOG.md section (or it is empty) for ${version}" >&2
  exit 1
fi
printf '%s\n' "$body"
