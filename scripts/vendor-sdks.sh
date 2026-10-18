#!/usr/bin/env bash
# Pull the MediaSDK .deb, its headers/examples, and InsMetaDataSDK out of the
# Insta360 Linux SDK zip into container/vendor/ (gitignored).
# Usage: scripts/vendor-sdks.sh [path/to/Linux_CameraSDK-2.1.8_MediaSDK-3.1.5.zip]
set -euo pipefail

ZIP="${1:-$HOME/Downloads/Linux_CameraSDK-2.1.8_MediaSDK-3.1.5.zip}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$ROOT/container/vendor"
P="Linux_CameraSDK-2.1.8_MediaSDK-3.1.5"
MEDIA_TGZ="$P/MediaSDK-3.1.5-20260819-linux64.tar_1787191716602.gz"
META_TGZ="$P/InsMetaDataSDK-20260629_184813-2.0.2-linux64-default.tar_1782730793365.gz"
M="MediaSDK-3.1.5-20260819-linux64"

[ -f "$ZIP" ] || { echo "zip not found: $ZIP" >&2; exit 1; }
mkdir -p "$OUT"

rm -rf "$OUT"/.tmp.*

if [ ! -f "$OUT/mediasdk.deb" ] || [ ! -f "$OUT/mediasdk-dev/include/ins_stitcher.h" ]; then
  echo "extracting MediaSDK (one 2 GB stream pass)..."
  TMP="$(mktemp -d "$OUT/.tmp.XXXXXX")"
  trap 'rm -rf "$TMP"' EXIT
  unzip -p "$ZIP" "$MEDIA_TGZ" | tar xz -C "$TMP" \
    "$M/MediaSDK-3.1.5-linux-amd64.deb" "$M/include" "$M/example"
  rm -rf "$OUT/mediasdk-dev"
  mkdir -p "$OUT/mediasdk-dev"
  mv "$TMP/$M/include" "$TMP/$M/example" "$OUT/mediasdk-dev/"
  mv "$TMP/$M/MediaSDK-3.1.5-linux-amd64.deb" "$OUT/mediasdk.deb"
fi

echo "extracting InsMetaDataSDK..."
rm -rf "$OUT/metadatasdk"
mkdir -p "$OUT/metadatasdk"
unzip -p "$ZIP" "$META_TGZ" | tar xz -C "$OUT/metadatasdk" --strip-components=1

ls -la "$OUT" "$OUT/metadatasdk"
shasum -a 256 "$OUT/mediasdk.deb"
