#!/usr/bin/env bash
# Local CI: the source of truth for "is this green" (GitHub Actions is manual-only, see .github/workflows/).
#   scripts/ci-local.sh [--macos] [--linux] [--sandbox] [--binaries] [--amd64] [--allow-dirty]
# Default (no flags): everything for this host: shellcheck, the test suites (core and agents extras) on the host
# when it is macOS, and in a local Ubuntu 24.04 container (apple/container if installed, else docker/podman).
#   --sandbox    also the Tier 2 sandbox suite: build editz-fx natively and run `pytest -m sandbox` once per runtime
#                that is up here (apple/container; Docker or Podman, i.e. the Linux engine), or EDITZ_SANDBOX_RUNTIMES
#   --binaries   also build the standalone binary for the host platform and for Linux (Ubuntu 22.04 base, glibc 2.35)
#                and smoke-test each from a temp dir
#   --amd64      run the Linux container as linux/amd64 (emulated on arm64 hosts: slow) instead of the native arch
#   --allow-dirty  test even with uncommitted changes (the results then cannot be used for a release)
# Everything (macOS suites, Linux containers, binary builds) runs from ONE frozen copy of the commit taken at the start
# (`git archive <sha>`), never from the mutable checkout; with --allow-dirty the copy is the working tree and the
# results are marked dirty (not publishable).
# Writes build/ci-local/results.json (consumed by release.sh --local-publish) and prints a summary block for PR bodies.
# Environment: EDITZ_UV (uv), EDITZ_CONTAINER (container CLI: container|docker|podman), EDITZ_SHELLCHECK,
# EDITZ_SANDBOX_RUNTIMES (--sandbox: the runtimes to use, e.g. "container docker").
set -euo pipefail

PY="${EDITZ_PYTHON:-python3}"   # the interpreter for the small JSON helpers (validated.py and friends)
require_python() {
  command -v "$PY" > /dev/null 2>&1 || { echo "error: python3 is required (put it on PATH or set EDITZ_PYTHON)" >&2; exit 1; }
}

main() {
  require_python
  local do_macos=0 do_linux=0 do_bin=0 do_sandbox=0 amd64=0 allow_dirty=0 explicit=0
  while [ $# -gt 0 ]; do
    case "$1" in
      -h|--help) sed -n '2,17p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
      --macos) do_macos=1; explicit=1 ;;
      --linux) do_linux=1; explicit=1 ;;
      --binaries) do_bin=1 ;;
      --sandbox) do_sandbox=1 ;;
      --amd64) amd64=1 ;;
      --allow-dirty) allow_dirty=1 ;;
      *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
    shift
  done
  local root host_os host_arch
  root="$(cd "$(dirname "$0")/.." && pwd)"
  cd "$root"
  host_os="$(uname -s)"
  case "$(uname -m)" in arm64|aarch64) host_arch=arm64 ;; *) host_arch=x86_64 ;; esac
  # A Rosetta-translated shell on Apple silicon reports x86_64: never build or label arm64 artifacts from it.
  local translated=0
  if [ "$host_os" = Darwin ] && [ "$(sysctl -n sysctl.proc_translated 2> /dev/null || echo 0)" = 1 ]; then translated=1; fi
  if [ "$explicit" = 0 ]; then
    do_linux=1
    if [ "$host_os" = Darwin ]; then do_macos=1; fi
  fi
  if [ "$do_macos" = 1 ] && [ "$host_os" != Darwin ]; then echo "--macos needs a macOS host" >&2; exit 2; fi

  local uv="${EDITZ_UV:-uv}" shellcheck_bin="${EDITZ_SHELLCHECK:-shellcheck}"
  local sha tree dirty
  sha="$(git rev-parse HEAD)"
  tree="$(git rev-parse 'HEAD^{tree}')"
  dirty="$(git status --porcelain | wc -l | tr -d ' ')"
  if [ "$dirty" != 0 ] && [ "$allow_dirty" = 0 ]; then
    echo "the working tree is not clean; commit first (or --allow-dirty, which makes the results unusable for releases)" >&2
    exit 2
  fi

  local out="$root/build/ci-local" steps frozen
  rm -rf "$out"
  mkdir -p "$out"
  steps="$out/steps.tsv"
  : > "$steps"
  record() { printf '%s\t%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$4" "${5:-}" >> "$steps"; }

  # the frozen copy every suite and build runs from
  frozen="$out/frozen"
  mkdir -p "$frozen"
  if [ "$dirty" = 0 ]; then
    git archive "$sha" | tar -x -C "$frozen"
  else
    git ls-files -z --cached --others --exclude-standard | tar --null -T - -c | tar -x -C "$frozen"
  fi
  mkdir -p "$frozen/build"
  ln -s "$out" "$frozen/build/ci-local"

  # lint the shell scripts
  if command -v "$shellcheck_bin" > /dev/null 2>&1; then
    if "$shellcheck_bin" "$frozen/install.sh" "$frozen"/scripts/*.sh > "$out/shellcheck.log" 2>&1; then
      record check shellcheck ok "install.sh scripts/*.sh"
    else
      record check shellcheck fail "see build/ci-local/shellcheck.log"
    fi
  else
    record check shellcheck fail "shellcheck not installed"
  fi

  # host suites (macOS)
  if [ "$do_macos" = 1 ]; then
    local variant
    for variant in core agents; do
      local -a extras=()
      if [ "$variant" = agents ]; then extras=(--extra agents); fi
      local venv="$out/venv-macos-$variant" log="$out/pytest-macos-$variant.log" code=0
      (
        cd "$frozen"
        UV_PROJECT_ENVIRONMENT="$venv" "$uv" sync -q --locked ${extras[@]+"${extras[@]}"} \
          && UV_PROJECT_ENVIRONMENT="$venv" "$uv" run pytest -q -p no:cacheprovider
      ) > "$log" 2>&1 || code=$?
      record_suite "macos-$host_arch-$variant" "$code" "$log"
    done
  fi

  # Linux container suites
  local rt=""
  if [ "$do_linux" = 1 ] || [ "$do_bin" = 1 ]; then
    rt="$(container_cli)" || { record check container fail "no container runtime (container, docker or podman)"; rt=""; }
  fi
  local label="linux-$host_arch"
  local -a platform_args=()
  if [ "$amd64" = 1 ]; then
    label="linux-x86_64"
    case "$rt" in container) platform_args=(--arch amd64) ;; *) platform_args=(--platform linux/amd64) ;; esac
  fi
  if [ -n "$rt" ] && [ "$do_linux" = 1 ]; then
    local code=0
    run_container "$rt" ubuntu:24.04 "$out" "$label" tests ${platform_args[@]+"${platform_args[@]}"} || code=$?
    if [ "$code" != 0 ]; then record check "container-tests-$label" fail "the container runtime exited with status $code"; fi
    merge_tsv "$out/tests-$label.tsv" "$steps" "suite $label-core" "suite $label-agents"
  fi

  # Tier 2 sandbox: the real editz-fx image on every runtime that is up (spec §14)
  if [ "$do_sandbox" = 1 ]; then
    sandbox_suites "$out" "$frozen" "$uv"
  fi

  # binaries
  if [ "$do_bin" = 1 ]; then
    if [ "$host_os" = Darwin ] && [ "$host_arch" = arm64 ] && [ "$translated" = 0 ]; then
      host_binary "$out" "$frozen" "macos-arm64"
    elif [ "$host_os" = Darwin ]; then
      record check "binary-macos-$host_arch" fail "no macOS binary is built from ${host_arch} (translated: ${translated}); use a native arm64 shell"
    fi
    if [ -n "$rt" ]; then
      local bcode=0
      run_container "$rt" ubuntu:22.04 "$out" "$label" binary ${platform_args[@]+"${platform_args[@]}"} || bcode=$?
      if [ "$bcode" != 0 ]; then record check "container-binary-$label" fail "the container runtime exited with status $bcode"; fi
      merge_tsv "$out/binary-$label.tsv" "$steps" "binary $label"
    fi
  fi

  summarize "$out" "$sha" "$tree" "$dirty" "$host_os" "$host_arch"
}

record_suite() { # record_suite <name> <exit code> <log>
  local name="$1" code="$2" log="$3" line passed failed skipped status=fail
  line="$(tail -1 "$log")"
  passed="$(grep -oE '[0-9]+ passed' <<<"$line" | cut -d' ' -f1 || true)"
  failed="$(grep -oE '[0-9]+ failed' <<<"$line" | cut -d' ' -f1 || true)"
  skipped="$(grep -oE '[0-9]+ skipped' <<<"$line" | cut -d' ' -f1 || true)"
  if [ "$code" = 0 ] && [ "${passed:-0}" -gt 0 ]; then status=ok; fi
  record suite "$name" "$status" "${passed:-0} passed, ${failed:-0} failed, ${skipped:-0} skipped"
}

sandbox_runtimes() { # the runtimes the sandbox suite runs on: EDITZ_SANDBOX_RUNTIMES, else each one that is up
  if [ -n "${EDITZ_SANDBOX_RUNTIMES:-}" ]; then echo "$EDITZ_SANDBOX_RUNTIMES"; return 0; fi
  local found=() c
  if command -v container > /dev/null 2>&1 && container system status > /dev/null 2>&1; then found+=(container); fi
  for c in docker podman; do
    if command -v "$c" > /dev/null 2>&1 && "$c" info > /dev/null 2>&1; then found+=("$c"); break; fi
  done
  echo "${found[*]:-}"
}

sandbox_suites() { # sandbox_suites <out> <frozen> <uv>: build editz-fx and run -m sandbox, once per runtime
  local out="$1" frozen="$2" uv="$3" venv="$1/venv-sandbox" rts rt arch
  case "$(uname -m)" in arm64|aarch64) arch=arm64 ;; *) arch=x86_64 ;; esac
  rts="$(sandbox_runtimes)"
  if [ -z "$rts" ]; then
    record suite "sandbox" fail "no container runtime is up (container, docker or podman)"
    return 0
  fi
  if ! (cd "$frozen" && UV_PROJECT_ENVIRONMENT="$venv" "$uv" sync -q --locked) > "$out/sandbox-sync.log" 2>&1; then
    record suite "sandbox" fail "uv sync failed (build/ci-local/sandbox-sync.log)"
    return 0
  fi
  for rt in $rts; do
    local log="$out/sandbox-$rt.log" code=0
    echo "==> sandbox suite via $rt"
    (
      cd "$frozen" \
        && "$rt" build --tag editz-fx:1 --file container/fx/Containerfile container/fx \
        && EDITZ_SANDBOX_TESTS=1 EDITZ_CONTAINER="$rt" UV_PROJECT_ENVIRONMENT="$venv" \
          "$uv" run pytest -q -p no:cacheprovider -m sandbox
    ) > "$log" 2>&1 || code=$?
    record_suite "sandbox-$rt-linux-$arch" "$code" "$log"
  done
}

container_cli() {
  local want="${EDITZ_CONTAINER:-}"
  if [ -n "$want" ]; then command -v "$want" > /dev/null 2>&1 && { echo "$want"; return 0; }; return 1; fi
  local c
  for c in container docker podman; do
    if command -v "$c" > /dev/null 2>&1; then echo "$c"; return 0; fi
  done
  return 1
}

run_container() { # run_container <cli> <image> <out> <label> <mode> [platform args...]
  local rt="$1" image="$2" out="$3" label="$4" mode="$5"
  shift 5
  local -a res=(-m 6g)
  case "$rt" in container) res+=(-c 4) ;; *) res+=(--cpus 4) ;; esac
  echo "==> ${mode} in ${image} (${label}) via ${rt}"
  "$rt" run --rm "${res[@]}" ${@+"$@"} -e "LABEL=$label" \
    -v "$out/frozen:/src:ro" -v "$out:/out" "$image" bash /src/scripts/ci-local-linux.sh "$mode"
}

merge_tsv() { # merge_tsv <container tsv> <steps tsv> <expected "kind name"...>
  local file="$1" steps="$2" expected
  shift 2
  if [ -s "$file" ]; then cat "$file" >> "$steps"; fi
  for expected in "$@"; do
    if ! grep -q "^${expected% *}	${expected#* }	" "$steps"; then
      printf '%s\t%s\tfail\tno result from the container run\t\n' "${expected% *}" "${expected#* }" >> "$steps"
    fi
  done
}

host_binary() { # build + smoke the binary on this machine, from the frozen copy
  local out="$1" frozen="$2" target="$3" status=fail artifact="" sha="" smoke
  smoke="$out/smoke-$target"
  if (cd "$frozen" && scripts/build-binary.sh --out "$out/bin") > "$out/build-$target.log" 2>&1; then
    artifact="$(basename "$out"/bin/editz-v*-"$target".tar.gz)"
    sha="$(cut -d' ' -f1 "$out/bin/${artifact}.sha256")"
    rm -rf "$smoke"
    mkdir -p "$smoke"
    tar -xzf "$out/bin/$artifact" -C "$smoke"
    local exe
    exe="$(echo "$smoke"/editz-v*-"$target"/editz-bin)"
    if (cd "$frozen" && EDITZ_BIN="$exe" "${EDITZ_UV:-uv}" run pytest -q -p no:cacheprovider -m binary tests/test_binary.py) \
        > "$out/smoke-$target.log" 2>&1; then
      status=ok
    fi
  fi
  record binary "$target" "$status" "$artifact" "$sha"
}

summarize() { # summarize <out> <sha> <tree> <dirty> <os> <arch>
  "$PY" - "$@" <<'PY'
import json, sys, datetime
out, sha, tree, dirty, host_os, host_arch = sys.argv[1:7]
rows = [line.rstrip("\n").split("\t") for line in open(f"{out}/steps.tsv") if line.strip()]
rows = [r + [""] * (5 - len(r)) for r in rows]
results = {
    "sha": sha, "tree": tree, "dirty": int(dirty) != 0, "host": f"{host_os}/{host_arch}",
    "when": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
    "steps": [{"kind": k, "name": n, "status": s, "detail": d, "extra": e} for k, n, s, d, e in rows],
}
results["ok"] = bool(rows) and all(s == "ok" for _, _, s, _, _ in rows) and not results["dirty"]
json.dump(results, open(f"{out}/results.json", "w"), indent=2)
print()
print(f"Local CI: {sha[:7]} on {host_os}/{host_arch}{' (DIRTY TREE)' if results['dirty'] else ''}")
for k, n, s, d, e in rows:
    extra = f" [{e[:12]}]" if k == "binary" and e else ""
    print(f"- {k} {n}: {s.upper()} {d}{extra}")
print("RESULT: " + ("PASS" if results["ok"] else "FAIL"))
sys.exit(0 if results["ok"] else 1)
PY
}

main "$@"
