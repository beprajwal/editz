#!/usr/bin/env bash
# Fast shim iteration without rebuilding the image: compile container/shims against the
# current SDK image into .shimbin/, then run a command with them first on PATH.
# Usage: scripts/shim-dev.sh [-m HOST:GUEST[:ro]]... -- <command...>
#   scripts/shim-dev.sh -- ins-probe --version
#   scripts/shim-dev.sh -m ~/Movies/editz/samples:/in:ro -- ins-probe /in/IMG_20250709_164528_00_005.insp
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
mkdir -p "$ROOT/.shimbin"
opts=()
while [ $# -gt 0 ] && [ "$1" != "--" ]; do opts+=("$1"); shift; done
[ "${1:-}" = "--" ] && shift
[ $# -gt 0 ] || { echo "usage: $0 [-m HOST:GUEST[:ro]]... -- <command...>" >&2; exit 2; }
BUILD='apt-get update -qq >/dev/null && apt-get install -y -qq --no-install-recommends g++ make nlohmann-json3-dev >/dev/null 2>&1 && cp -r /shims /tmp/shims && make -s -C /tmp/shims OUT=/shimbin MEDIASDK_INC=/inc >&2'
cd "$ROOT"
exec uv run editz sdk \
  -m "$ROOT/container/shims:/shims:ro" \
  -m "$ROOT/container/vendor/mediasdk-dev/include:/inc:ro" \
  -m "$ROOT/.shimbin:/shimbin" \
  ${opts[@]+"${opts[@]}"} -- sh -c "$BUILD && PATH=/shimbin:\$PATH exec \"\$@\"" shim-dev "$@"
