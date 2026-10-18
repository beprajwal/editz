#!/usr/bin/env bash
# Stitch spike: does MediaSDK work in the container, and how fast?
# Usage: scripts/spike.sh /path/to/clip.insv [gl modes...]   (default modes: xvfb egl)
# Writes .spike/<timestamp>/results.tsv plus all outputs and logs.
set -uo pipefail
trap 'echo interrupted >&2; exit 130' INT

[ -f "${1:-}" ] || { echo "usage: $0 clip.insv [gl modes...]" >&2; exit 2; }
CLIP="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"; shift
if [ $# -gt 0 ]; then MODES=("$@"); else MODES=(xvfb egl); fi
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
RUN_DIR="$ROOT/.spike/$(date +%Y%m%d-%H%M%S)"
mkdir -p "$RUN_DIR"
NAME="$(basename "$CLIP")"
IN_DIR="$(dirname "$CLIP")"
TSV="$RUN_DIR/results.tsv"
FRAMES=60
INDEX="$(seq -s- 0 $((FRAMES - 1)))"

printf 'mode\ttest\texit\tseconds\tresult\n' > "$TSV"

sdk() {  # sdk <mode> <args...>
  local mode="$1"; shift
  (cd "$ROOT" && uv run editz sdk --gl "$mode" -m "$IN_DIR:/in:ro" -m "$RUN_DIR:/out" -- "$@")
}

record() {  # record <mode> <test> <exit> <seconds> <result>
  printf '%s\t%s\t%s\t%s\t%s\n' "$@" | tee -a "$TSV"
}

CPU_FLAGS=(-disable_cuda -enable_soft_decode -enable_soft_encode -image_processing_accel cpu)

probe_dims() { ffprobe -v error -select_streams v:0 -show_entries stream=width,height -of csv=p=0 "$1" 2>/dev/null; }

echo "clip: $CLIP" | tee "$RUN_DIR/info.txt"
ffprobe -v error -show_entries format=duration:stream=index,codec_name,width,height,r_frame_rate -of compact "$CLIP" | tee -a "$RUN_DIR/info.txt"

for MODE in "${MODES[@]}"; do
  mkdir -p "$RUN_DIR/$MODE/frames_optflow" "$RUN_DIR/$MODE/frames_dynamic"

  # 0) container start-up overhead (subtract from the tests below)
  t0=$(date +%s)
  sdk "$MODE" true > "$RUN_DIR/$MODE/baseline.log" 2>&1
  code=$?; t=$(( $(date +%s) - t0 ))
  [ "$code" -eq 130 ] && exit 130
  record "$MODE" baseline_overhead "$code" "$t" "-"

  # 1) whole-clip OPTFLOW stitch at proxy size
  t0=$(date +%s)
  sdk "$MODE" MediaSDKTest "${CPU_FLAGS[@]}" -inputs "/in/$NAME" -output "/out/$MODE/optflow_1920.mp4" \
      -stitch_type optflow -output_size 1920x960 > "$RUN_DIR/$MODE/optflow.log" 2>&1
  code=$?; t=$(( $(date +%s) - t0 ))
  [ "$code" -eq 130 ] && exit 130
  record "$MODE" optflow_1920_mp4 "$code" "$t" "$(probe_dims "$RUN_DIR/$MODE/optflow_1920.mp4" || echo none)"

  # 2) selected-frame export, OPTFLOW, 3840x1920 JPG
  t0=$(date +%s)
  sdk "$MODE" MediaSDKTest "${CPU_FLAGS[@]}" -inputs "/in/$NAME" -image_sequence_dir "/out/$MODE/frames_optflow" \
      -image_type jpg -export_frame_index "$INDEX" -stitch_type optflow -output_size 3840x1920 \
      > "$RUN_DIR/$MODE/frames_optflow.log" 2>&1
  code=$?; t=$(( $(date +%s) - t0 ))
  [ "$code" -eq 130 ] && exit 130
  n=$(find "$RUN_DIR/$MODE/frames_optflow" -type f | wc -l | tr -d ' ')
  first=$(find "$RUN_DIR/$MODE/frames_optflow" -type f | sort | head -1)
  record "$MODE" frames_optflow_3840 "$code" "$t" "${n}files $( [ -n "$first" ] && probe_dims "$first")"

  # 3) selected-frame export, DYNAMICSTITCH + FlowState + denoise, 3840x1920 JPG (the real pipeline setting)
  t0=$(date +%s)
  sdk "$MODE" MediaSDKTest "${CPU_FLAGS[@]}" -inputs "/in/$NAME" -image_sequence_dir "/out/$MODE/frames_dynamic" \
      -image_type jpg -export_frame_index "$INDEX" -stitch_type dynamicstitch -output_size 3840x1920 \
      -enable_flowstate -enable_denoise > "$RUN_DIR/$MODE/frames_dynamic.log" 2>&1
  code=$?; t=$(( $(date +%s) - t0 ))
  [ "$code" -eq 130 ] && exit 130
  n=$(find "$RUN_DIR/$MODE/frames_dynamic" -type f | wc -l | tr -d ' ')
  first=$(find "$RUN_DIR/$MODE/frames_dynamic" -type f | sort | head -1)
  record "$MODE" frames_dynamic_3840 "$code" "$t" "${n}files $( [ -n "$first" ] && probe_dims "$first")"
done

echo
echo "results: $TSV"
column -t -s $'\t' "$TSV"
