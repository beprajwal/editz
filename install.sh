#!/usr/bin/env bash
# editz installer.
#   curl -fsSL https://raw.githubusercontent.com/beprajwal/editz/main/install.sh | bash
#   bash -s -- --version v0.1.0 --extras agents,vision --dry-run
# Installs the release wheel with `uv tool install`. Needs no sudo; reports missing runtime deps
# (ffmpeg, libass, apple/container, Rosetta) with the commands to install them, never installs them silently.
set -euo pipefail

REPO="${EDITZ_REPO:-beprajwal/editz}"          # private source repo; only a fallback download source
TAP="${EDITZ_TAP:-beprajwal/homebrew-tap}"      # public tap holding the release files (editz-vX.Y.Z)
RELEASE_URL="${EDITZ_RELEASE_URL:-}"   # base holding <tag>/<wheel>; optional LATEST file names the newest tag
VERSION="latest"
EXTRAS=""
WHEEL=""
DRY_RUN=0
MODIFY_PATH=1

usage() {
  cat <<EOF
Usage: install.sh [options]

Options:
  --version <vX.Y.Z|X.Y.Z|latest>  Release to install (default: latest)
  --extras <a,b>                   Optional extras: agents, vision
  --wheel <path>                   Install this local wheel instead of downloading
  --dry-run                        Print what would happen; change nothing
  --no-modify-path                 Do not let the uv installer edit your shell profile
  -h, --help                       Show this help

Environment:
  EDITZ_TAP           Public tap repo that hosts the release files (default: beprajwal/homebrew-tap)
  EDITZ_REPO          Private source repo, used only as a fallback (default: beprajwal/editz)
  EDITZ_RELEASE_URL   Download base: <url>/<tag>/editz-<ver>-py3-none-any.whl (http(s):// or file://),
                      <url>/LATEST holds the newest tag. Use once the repo is public or for mirrors.
  GITHUB_TOKEN / GH_TOKEN   Token for the private repo when the gh CLI is not available

Downloads need no login: release files are public on the tap. If that is unreachable the installer falls
back to the private ${REPO} via \`gh auth login\` or GITHUB_TOKEN.
EOF
}

log() { printf '==> %s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }
run() { if [ "$DRY_RUN" = 1 ]; then printf '[dry-run] %s\n' "$*"; else "$@"; fi; }

while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --version) [ $# -ge 2 ] || die "--version needs a value"; VERSION="$2"; shift 2 ;;
    --extras) [ $# -ge 2 ] || die "--extras needs a value"; EXTRAS="$2"; shift 2 ;;
    --wheel) [ $# -ge 2 ] || die "--wheel needs a path"; WHEEL="$2"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    --no-modify-path) MODIFY_PATH=0; shift ;;
    *) usage >&2; die "unknown option: $1" ;;
  esac
done

if [ -n "$EXTRAS" ] && ! [[ "$EXTRAS" =~ ^[a-z][a-z0-9_,-]*$ ]]; then
  die "invalid --extras '$EXTRAS' (use e.g. agents,vision)"
fi

OS="$(uname -s)"
ARCH="$(uname -m)"
if [ "$OS" != "Darwin" ] || [ "$ARCH" != "arm64" ]; then
  warn "editz targets macOS on Apple silicon (found ${OS}/${ARCH}). The container-based SDK steps will not work here; the rest of the CLI can."
fi

TMP="$(mktemp -d "${TMPDIR:-/tmp}/editz-install.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

# --- uv -------------------------------------------------------------------------------------------
ensure_uv() {
  command -v uv >/dev/null 2>&1 && return 0
  for dir in "${XDG_BIN_HOME:-}" "$HOME/.local/bin" "$HOME/.cargo/bin"; do
    if [ -n "$dir" ] && [ -x "$dir/uv" ]; then PATH="$dir:$PATH"; return 0; fi
  done
  log "uv is not installed"
  if [ "$DRY_RUN" = 0 ] && [ -r /dev/tty ] && [ -t 1 ]; then
    local answer=""
    printf 'Install uv with the official installer (https://astral.sh/uv)? [Y/n] ' >/dev/tty
    read -r answer </dev/tty || answer=""
    case "$answer" in n|N|no|NO) die "uv is required: https://docs.astral.sh/uv/getting-started/installation/" ;; *) ;; esac
  fi
  command -v curl >/dev/null 2>&1 || die "curl is required to install uv"
  if [ "$DRY_RUN" = 1 ]; then
    printf '[dry-run] curl -LsSf https://astral.sh/uv/install.sh | %ssh\n' "$([ "$MODIFY_PATH" = 0 ] && echo 'UV_NO_MODIFY_PATH=1 ')"
    return 0
  fi
  if [ "$MODIFY_PATH" = 0 ]; then
    curl -LsSf https://astral.sh/uv/install.sh | UV_NO_MODIFY_PATH=1 sh
  else
    curl -LsSf https://astral.sh/uv/install.sh | sh
  fi
  PATH="${XDG_BIN_HOME:-$HOME/.local/bin}:$HOME/.local/bin:$PATH"
  command -v uv >/dev/null 2>&1 || die "uv was installed but is not on PATH; open a new shell and re-run"
}

# --- release resolution ---------------------------------------------------------------------------
gh_ready() { command -v gh >/dev/null 2>&1 && gh auth status >/dev/null 2>&1; }
token() { printf '%s' "${GITHUB_TOKEN:-${GH_TOKEN:-}}"; }

api() { # api <path> [extra curl args...]
  local path="$1"; shift
  curl -fsSL -H "Authorization: Bearer $(token)" -H "X-GitHub-Api-Version: 2022-11-28" "$@" "https://api.github.com/repos/${REPO}/${path}"
}

private_hint() {
  cat >&2 <<EOF
error: could not download editz ${1:-} from ${TAP} or ${REPO}.
The public tap had no such release and the source repository is private (anonymous downloads 404). Do one of:
  - gh auth login        (install gh: https://cli.github.com), then re-run
  - export GITHUB_TOKEN=<token with repo read access>, then re-run
  - set EDITZ_RELEASE_URL to a mirror, or use --wheel <path> with a downloaded wheel
EOF
  exit 1
}

tap_latest() { # newest editz-vX.Y.Z release on the public tap, as vX.Y.Z (API lists newest first)
  curl -fsSL "https://api.github.com/repos/${TAP}/releases?per_page=30" 2>/dev/null \
    | sed -n 's/.*"tag_name": *"editz-\(v[^"]*\)".*/\1/p' | head -1
}

resolve_tag() {
  case "$VERSION" in
    latest) ;;
    v*) printf '%s' "$VERSION"; return 0 ;;
    *) printf 'v%s' "$VERSION"; return 0 ;;
  esac
  local tag=""
  if [ -n "$RELEASE_URL" ]; then
    tag="$(curl -fsSL "${RELEASE_URL%/}/LATEST" 2>/dev/null | tr -d '[:space:]')" || tag=""
  elif tag="$(tap_latest)" && [ -n "$tag" ]; then
    :
  elif gh_ready; then
    tag="$(gh release view --repo "$REPO" --json tagName --jq .tagName 2>/dev/null)" || tag=""
  elif [ -n "$(token)" ]; then
    tag="$(api releases/latest 2>/dev/null | sed -n 's/.*"tag_name": *"\([^"]*\)".*/\1/p' | head -1)" || tag=""
  else
    tag="$(curl -fsSLI -o /dev/null -w '%{url_effective}' "https://github.com/${REPO}/releases/latest" 2>/dev/null | sed -n 's#.*/tag/\(.*\)#\1#p')" || tag=""
  fi
  [ -n "$tag" ] || private_hint "(latest)"
  printf '%s' "$tag"
}

download_wheel() { # download_wheel <tag> -> prints wheel path
  local tag="$1" name="editz-${1#v}-py3-none-any.whl"
  if [ -n "$RELEASE_URL" ]; then
    curl -fsSL "${RELEASE_URL%/}/${tag}/${name}" -o "$TMP/$name" || die "cannot fetch ${RELEASE_URL%/}/${tag}/${name}"
  elif curl -fsSL "https://github.com/${TAP}/releases/download/editz-${tag}/${name}" -o "$TMP/$name" 2>/dev/null; then
    :
  elif gh_ready; then
    gh release download "$tag" --repo "$REPO" --pattern '*.whl' --dir "$TMP" >/dev/null || private_hint "$tag"
  elif [ -n "$(token)" ]; then
    local asset
    asset="$(api "releases/tags/${tag}" | awk '/"url": *"[^"]*\/releases\/assets\/[0-9]+"/ { u=$2; gsub(/[",]/, "", u) } /"name": *"[^"]*\.whl"/ { print u; exit }')" || asset=""
    [ -n "$asset" ] || die "no wheel asset found on release ${tag} of ${REPO} (token valid? tag exists?)"
    curl -fsSL -H "Authorization: Bearer $(token)" -H "Accept: application/octet-stream" "$asset" -o "$TMP/$name" || private_hint "$tag"
  else
    curl -fsSL "https://github.com/${REPO}/releases/download/${tag}/${name}" -o "$TMP/$name" 2>/dev/null || private_hint "$tag"
  fi
  local found
  found="$(find "$TMP" -maxdepth 1 -name 'editz-*.whl' | head -1)"
  [ -n "$found" ] || die "download produced no wheel"
  printf '%s' "$found"
}

# --- main -----------------------------------------------------------------------------------------
ensure_uv

if [ -n "$WHEEL" ]; then
  [ -f "$WHEEL" ] || die "wheel not found: $WHEEL"
  WHEEL="$(cd "$(dirname "$WHEEL")" && pwd)/$(basename "$WHEEL")"
  log "using local wheel $WHEEL"
else
  TAG="$(resolve_tag)"
  log "release ${TAG}"
  if [ "$DRY_RUN" = 1 ]; then
    WHEEL="$TMP/editz-${TAG#v}-py3-none-any.whl"
    printf '[dry-run] download editz-%s-py3-none-any.whl for %s\n' "${TAG#v}" "$TAG"
  else
    WHEEL="$(download_wheel "$TAG")"
  fi
fi

SPEC="editz"
[ -z "$EXTRAS" ] || SPEC="editz[${EXTRAS}]"
log "installing ${SPEC} with uv tool"
run uv tool install --force "${SPEC} @ ${WHEEL}"

# --- runtime dependencies (reported, never installed) -----------------------------------------------
missing=""
need() { missing="${missing}$(printf '  - %s\n      %s\n' "$1" "$2")"$'\n'; }

has_libass() {
  local ff="$1"
  [ -x "$ff" ] || return 1
  local filters
  filters="$("$ff" -hide_banner -filters 2>/dev/null)" || return 1
  grep -qE '^ [^ ]+ (ass|subtitles) ' <<<"$filters"
}

report_deps() {
  log "checking runtime dependencies"
  local brew_hint="brew install"
  if [ "$OS" = "Darwin" ] && ! command -v brew >/dev/null 2>&1; then
    need "Homebrew" "see https://brew.sh for the one-line installer"
  fi
  if ! command -v ffmpeg >/dev/null 2>&1; then
    if [ "$OS" = "Darwin" ]; then need "ffmpeg" "$brew_hint ffmpeg"; else need "ffmpeg" "sudo apt-get install ffmpeg   (or your distro's package)"; fi
  fi
  local ff_ok=0 ff
  for ff in "$(command -v ffmpeg 2>/dev/null || true)" /opt/homebrew/opt/ffmpeg-full/bin/ffmpeg /usr/local/opt/ffmpeg-full/bin/ffmpeg; do
    [ -n "$ff" ] && has_libass "$ff" && ff_ok=1 && break
  done
  if [ "$ff_ok" = 0 ]; then
    if [ "$OS" = "Darwin" ]; then
      need "ffmpeg with libass (burned-in text; plain ffmpeg lacks it)" "$brew_hint ffmpeg-full"
    else
      need "ffmpeg with libass (burned-in text)" "install an ffmpeg build with --enable-libass"
    fi
  fi
  if [ "$OS" = "Darwin" ]; then
    command -v container >/dev/null 2>&1 || need "apple/container (runs the Insta360 SDK image)" \
      "$brew_hint container   (or the installer from https://github.com/apple/container/releases)"
    if [ "$ARCH" = "arm64" ] && ! /usr/bin/pgrep -q oahd 2>/dev/null; then
      need "Rosetta 2 (the SDK image is amd64)" "softwareupdate --install-rosetta --agree-to-license"
    fi
  fi
  if [ -z "$missing" ]; then
    log "all runtime dependencies found"
  else
    printf 'Missing runtime dependencies (not installed for you; run the commands you need):\n%s' "$missing"
  fi
}
report_deps

if [ "$DRY_RUN" = 1 ]; then
  log "dry run finished; nothing was changed"
  exit 0
fi

tool_bin="$(uv tool dir --bin 2>/dev/null || true)"
case ":$PATH:" in *":${tool_bin}:"*) ;; *) [ -z "$tool_bin" ] || warn "${tool_bin} is not on PATH; run \`uv tool update-shell\` or add it yourself" ;; esac
PATH="${tool_bin:+$tool_bin:}$PATH"
log "installed: $(editz --version)"
echo "Next: run \`editz doctor\` to check your setup."
