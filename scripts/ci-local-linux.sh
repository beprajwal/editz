#!/usr/bin/env bash
# Runs INSIDE a Linux container (see ci-local.sh): mode "tests" (Ubuntu 24.04) or "binary" (Ubuntu 22.04).
# /src = read-only snapshot of the commit under test, /out = where results are written (<mode>-<label>.tsv + artifacts).
# Result lines: kind<TAB>name<TAB>status<TAB>detail<TAB>extra
set -uo pipefail

main() {
  local mode="${1:?mode: tests|binary}" label="${LABEL:?LABEL (e.g. linux-arm64)}"
  local tsv="/out/${mode}-${label}.tsv"
  : > "$tsv"
  # the container's own architecture must be the one being claimed
  local actual
  case "$(uname -m)" in aarch64|arm64) actual=arm64 ;; x86_64) actual=x86_64 ;; *) actual="$(uname -m)" ;; esac
  if [ "linux-$actual" != "$label" ]; then
    printf 'check\tarch-%s\tfail\tthe container is linux-%s, not %s\t\n' "$label" "$actual" "$label" >> "$tsv"
    exit 0
  fi
  export DEBIAN_FRONTEND=noninteractive
  local pkgs=(ffmpeg curl ca-certificates git)
  if [ "$mode" = binary ]; then pkgs+=(build-essential patchelf ccache); fi
  if ! apt-get update -qq || ! apt-get install -y -qq --no-install-recommends "${pkgs[@]}" > /dev/null; then
    echo "apt failed" >&2
    exit 1
  fi
  curl -LsSf https://astral.sh/uv/install.sh | sh > /dev/null
  export PATH="$HOME/.local/bin:$PATH"
  mkdir -p /work && tar -C /src -c . | tar -x -C /work
  cd /work || exit 1

  if [ "$mode" = tests ]; then
    local variant
    local -a extras
    for variant in core agents; do
      extras=()
      if [ "$variant" = agents ]; then extras=(--extra agents); fi
      export UV_PROJECT_ENVIRONMENT="/work/.venv-$variant"
      uv sync -q --locked "${extras[@]}" || { printf 'suite\t%s-%s\tfail\tuv sync failed\t\n' "$label" "$variant" >> "$tsv"; continue; }
      uv run pytest -q -p no:cacheprovider > "/out/pytest-$label-$variant.log" 2>&1
      local code=$?
      local line passed failed skipped
      line="$(tail -1 "/out/pytest-$label-$variant.log")"
      passed="$(grep -oE '[0-9]+ passed' <<<"$line" | cut -d' ' -f1)"
      failed="$(grep -oE '[0-9]+ failed' <<<"$line" | cut -d' ' -f1)"
      skipped="$(grep -oE '[0-9]+ skipped' <<<"$line" | cut -d' ' -f1)"
      local status=fail
      if [ "$code" = 0 ] && [ "${passed:-0}" -gt 0 ]; then status=ok; fi
      printf 'suite\t%s-%s\t%s\t%s passed, %s failed, %s skipped\t\n' "$label" "$variant" "$status" "${passed:-0}" "${failed:-0}" "${skipped:-0}" >> "$tsv"
    done
    exit 0
  fi

  # binary mode: build and smoke-test the standalone binary against the older-glibc base
  uv sync -q --locked
  local build_status=fail artifact="" sha=""
  if scripts/build-binary.sh --out /out/bin > /out/build-"$label".log 2>&1; then
    artifact="$(basename /out/bin/editz-v*-"$label".tar.gz)"
    sha="$(cut -d' ' -f1 "/out/bin/${artifact}.sha256")"
    mkdir -p /tmp/smoke && tar -xzf "/out/bin/$artifact" -C /tmp/smoke
    local exe
    exe="$(echo /tmp/smoke/editz-v*-"$label"/editz-bin)"
    if EDITZ_BIN="$exe" uv run pytest -q -p no:cacheprovider -m binary tests/test_binary.py > /out/smoke-"$label".log 2>&1; then
      build_status=ok
    fi
  fi
  printf 'binary\t%s\t%s\t%s\t%s\n' "$label" "$build_status" "$artifact" "$sha" >> "$tsv"
}

main "$@"
