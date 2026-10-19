#!/usr/bin/env bash
# Render packaging/homebrew/editz.rb.tmpl: scripts/render-formula.sh vX.Y.Z --manifest dist/validated.json > Formula/editz.rb
# Only platforms listed in the validation manifest (built AND smoke-tested) appear in the formula; a platform without
# a binary gets a `depends_on arch:` (the `without-<platform>` blocks) so brew refuses it cleanly.
# (Without --manifest, --dist <dir> reads the .sha256 files of whichever tarballs are there: for manual use.)
set -euo pipefail

PY="${EDITZ_PYTHON:-python3}"   # the interpreter for the small JSON helpers (validated.py and friends)
require_python() {
  command -v "$PY" > /dev/null 2>&1 || { echo "error: python3 is required (put it on PATH or set EDITZ_PYTHON)" >&2; exit 1; }
}

usage() { echo "Usage: scripts/render-formula.sh vX.Y.Z (--manifest <validated.json> | --dist <dir>)" >&2; }

main() {
  require_python
  local tag="" dist="" manifest="" tap="${EDITZ_TAP:-beprajwal/homebrew-tap}"
  while [ $# -gt 0 ]; do
    case "$1" in
      -h|--help) usage; exit 0 ;;
      --dist) dist="${2:?--dist needs a dir}"; shift 2 ;;
      --manifest) manifest="${2:?--manifest needs a file}"; shift 2 ;;
      v[0-9]*) tag="$1"; shift ;;
      *) usage; exit 2 ;;
    esac
  done
  [ -n "$tag" ] || { usage; exit 2; }
  [ -n "$manifest" ] || [ -n "$dist" ] || { usage; exit 2; }

  local root
  root="$(cd "$(dirname "$0")/.." && pwd)"
  local -a platforms=() shas=()
  local target
  if [ -n "$manifest" ]; then
    while IFS= read -r target; do
      platforms+=("$target")
      shas+=("$("$PY" "$root/scripts/validated.py" sha256 "$manifest" "$target")")
    done < <("$PY" "$root/scripts/validated.py" platforms "$manifest")
  else
    for target in macos-arm64 linux-arm64 linux-x86_64; do
      if [ -f "$dist/editz-${tag}-${target}.tar.gz.sha256" ]; then
        platforms+=("$target")
        shas+=("$(cut -d' ' -f1 "$dist/editz-${tag}-${target}.tar.gz.sha256")")
      fi
    done
  fi
  [ "${#platforms[@]}" -gt 0 ] || { echo "no validated platforms: nothing to render" >&2; exit 1; }

  "$PY" - "$root/packaging/homebrew/editz.rb.tmpl" "$tag" "$tap" "${platforms[@]}" -- "${shas[@]}" <<'PY'
import sys

path, tag, tap = sys.argv[1:4]
rest = sys.argv[4:]
split = rest.index("--")
platforms, shas = rest[:split], rest[split + 1:]
keep = set(platforms)
if any(p.startswith("macos-") for p in platforms):
    keep.add("macos")
if any(p.startswith("linux-") for p in platforms):
    keep.add("linux")
out, stack = [], []  # stack of "this block is dropped" flags (blocks nest)
for line in open(path).read().splitlines():
    stripped = line.strip()
    if stripped.startswith("# BEGIN "):
        name = stripped[8:]
        # "without-<platform>" blocks are kept only when that platform has NO validated binary
        stack.append(name[8:] in keep if name.startswith("without-") else name not in keep)
        continue
    if stripped.startswith("# END "):
        stack.pop()
        continue
    if not any(stack):
        out.append(line)
text = "\n".join(out) + "\n"
text = text.replace("@VERSION@", tag.removeprefix("v"))
for platform, sha in zip(platforms, shas):
    key = platform.upper().replace("-", "_")
    name = f"editz-{tag}-{platform}.tar.gz"
    text = text.replace(f"@URL_{key}@", f"https://github.com/{tap}/releases/download/editz-{tag}/{name}")
    text = text.replace(f"@SHA_{key}@", sha)
assert "@URL_" not in text and "@SHA_" not in text, "unfilled placeholder"
sys.stdout.write(text)
PY
}

main "$@"
