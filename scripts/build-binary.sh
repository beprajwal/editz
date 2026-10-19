#!/usr/bin/env bash
# Build the standalone (Nuitka) editz binary for this OS/arch:
#   scripts/build-binary.sh [--out dist] [--numba-disable-jit yes|no]
# Output: <out>/editz-vX.Y.Z-<macos|linux>-<arm64|x86_64>.tar.gz and a .sha256 next to it. The tarball unpacks to
# editz-vX.Y.Z-<os>-<arch>/ holding the `editz-bin` executable (not `editz`: the package-data dir has that name)
# plus its libraries. Install it with install.sh, Homebrew, or symlink editz-bin as `editz`.
# Needs: uv, a C compiler (clang/gcc), and on Linux patchelf. Builds from the *wheel*, so the shipped assets
# (editz/_assets, prompts) are exactly what a pip install has.
set -euo pipefail

main() {

  NUITKA_VERSION="4.3.1"
  out="dist"
  numba_disable_jit="no"

  while [ $# -gt 0 ]; do
    case "$1" in
      -h|--help) sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
      --out) out="${2:?--out needs a dir}"; shift 2 ;;
      --numba-disable-jit) numba_disable_jit="${2:?}"; shift 2 ;;
      *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
  done

  root="$(cd "$(dirname "$0")/.." && pwd)"
  version="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$root/editz/__init__.py")"
  case "$(uname -s)" in Darwin) os=macos ;; Linux) os=linux ;; *) echo "unsupported OS $(uname -s)" >&2; exit 1 ;; esac
  case "$(uname -m)" in arm64|aarch64) arch=arm64 ;; x86_64|amd64) arch=x86_64 ;; *) echo "unsupported arch $(uname -m)" >&2; exit 1 ;; esac
  name="editz-v${version}-${os}-${arch}"

  # Nuitka shells out to `arch -arm64` on macOS; Homebrew's uutils-coreutils `arch` shadows /usr/bin/arch and breaks it.
  if [ "$os" = macos ] && [ "$(command -v arch)" != /usr/bin/arch ]; then
    PATH="/usr/bin:$PATH"
  fi
  if [ "$os" = linux ] && ! command -v patchelf >/dev/null 2>&1; then
    echo "patchelf is required on Linux (apt-get install patchelf)" >&2; exit 1
  fi

  # A stable path (not mktemp) so Nuitka's ccache keeps hitting between runs; wiped at the start of each build.
  work="${EDITZ_BUILD_DIR:-$root/build/binary}"
  rm -rf "$work"
  mkdir -p "$work"
  mkdir -p "$out"
  out="$(cd "$out" && pwd)"

  echo "==> wheel"
  uv build --wheel --out-dir "$work/wheel" "$root" >/dev/null
  echo "==> build env"
  uv venv -q --python 3.12 "$work/venv"
  uv pip install -q --python "$work/venv/bin/python" "$work"/wheel/editz-*.whl "nuitka==${NUITKA_VERSION}" ordered-set zstandard 2>&1 | tail -1 || true

  # librosa's numba functions (guvectorize/jit with cache=True) need their .py source to JIT at run time.
  site="$("$work/venv/bin/python" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"

  printf 'from editz.cli import main\n\nmain()\n' > "$work/editz_entry.py"

  echo "==> nuitka (${name})"
  (
    cd "$work"   # not the checkout: the installed wheel must be what gets compiled
    "$work/venv/bin/python" -m nuitka --standalone --assume-yes-for-downloads \
      --output-dir=build --output-filename=editz-bin \
      --include-package=editz --include-package-data=editz \
      --include-package=librosa --include-package-data=librosa \
      --include-package-data=pyarrow \
      "--include-data-files=${site}/librosa/**/*.py=librosa/" \
      "--module-parameter=numba-disable-jit=${numba_disable_jit}" \
      --noinclude-pytest-mode=nofollow --noinclude-setuptools-mode=nofollow \
      editz_entry.py
  )

  dist_dir="$work/build/editz_entry.dist"
  [ -x "$dist_dir/editz-bin" ] || { echo "build produced no editz-bin" >&2; exit 1; }
  rm -rf "${work:?}/pkg" && mkdir "$work/pkg"
  mv "$dist_dir" "$work/pkg/$name"
  tar -C "$work/pkg" -czf "$out/${name}.tar.gz" "$name"
  (cd "$out" && if command -v sha256sum >/dev/null 2>&1; then sha256sum "${name}.tar.gz"; else shasum -a 256 "${name}.tar.gz"; fi > "${name}.tar.gz.sha256")
  echo "==> $out/${name}.tar.gz"
  cat "$out/${name}.tar.gz.sha256"
}

main "$@"
