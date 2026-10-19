#!/usr/bin/env bash
# Cut a release: bump the version, roll CHANGELOG [Unreleased] into a dated section, commit and tag.
#   scripts/release.sh <major|minor|patch|X.Y.Z> [--push | --notes-only | --local-publish]
# --push           push main and the tag (GitHub Actions' release workflow is manual-only now).
# --notes-only     bump, commit, tag, push, and create the GitHub release with the CHANGELOG notes and NO files.
# --local-publish  the whole release from this machine: validate -> tag -> push -> private GitHub release ->
#                  public tap release -> tap formula. See usage().
# If X.Y.Z already is the package version and CHANGELOG has that section, no bump commit is made.
# Environment (injectable for tests): EDITZ_GH (gh), EDITZ_GIT (git), EDITZ_UV (uv), EDITZ_CI_LOCAL (the local CI
# script), EDITZ_REQUIRE (comma-separated platforms that MUST have a validated binary, e.g. macos-arm64,linux-arm64).
set -euo pipefail

PY="${EDITZ_PYTHON:-python3}"   # the interpreter for the small JSON helpers (validated.py and friends)
require_python() {
  command -v "$PY" > /dev/null 2>&1 || { echo "error: python3 is required (put it on PATH or set EDITZ_PYTHON)" >&2; exit 1; }
}

usage() {
  cat <<'EOF'
Usage: scripts/release.sh <major|minor|patch|X.Y.Z> [--push | --notes-only | --local-publish]

Refuses on a dirty tree, outside main, or when main is behind origin/main.
Bumps editz/__init__.py, moves CHANGELOG.md [Unreleased] into "[X.Y.Z] - <date>",
commits "release: vX.Y.Z" and tags vX.Y.Z. Prints the push command; --push runs it.

--notes-only (needs gh authenticated for the source repo):
  bump + commit "release: vX.Y.Z", tag that exact commit, push main and the tag, and create (or refresh the notes
  of) the GitHub release with the CHANGELOG section as notes: no wheel, sdist, binaries, install.sh or tap update.
  Artifacts come only with a full --local-publish release. Same guards: clean tree, main, up to date, HEAD and tree
  unchanged between steps; re-running with the explicit version resumes after a partial failure.

--local-publish (needs gh authenticated for the source repo and the tap):
  1. bump + commit locally (no tag yet)
  2. validate: scripts/ci-local.sh --binaries (macOS + Linux suites, shellcheck, binary builds + smoke tests),
     wheel + sdist build, dist/validated.json listing exactly the artifacts that were built AND smoke-tested.
     Any failure stops here and undoes the bump commit: nothing is tagged or published.
  3. tag, push main + tag
  4. private GitHub release (wheel, sdist, install.sh, binaries, checksums, validated.json)
  5. public tap release editz-vX.Y.Z and Formula/editz.rb, install.sh, README.md (validated platforms only)
Every step is idempotent: re-running after a partial failure resumes instead of duplicating releases.
EOF
}

die() { echo "error: $*" >&2; exit 1; }

main() {
  require_python
  local bump="" push=0 local_publish=0 notes_only=0 arg
  for arg in "$@"; do
    case "$arg" in
      -h|--help) usage; exit 0 ;;
      --push) push=1 ;;
      --local-publish) local_publish=1 ;;
      --notes-only) notes_only=1 ;;
      -*) usage >&2; die "unknown option: $arg" ;;
      *) [ -z "$bump" ] || die "only one version argument allowed"; bump="$arg" ;;
    esac
  done
  [ -n "$bump" ] || { usage >&2; exit 2; }
  [ $((push + local_publish + notes_only)) -le 1 ] || die "--push, --notes-only and --local-publish are exclusive"

  local root git="${EDITZ_GIT:-git}" gh="${EDITZ_GH:-gh}" uv="${EDITZ_UV:-uv}"
  root="$(cd "$(dirname "$0")/.." && pwd)"
  cd "$root"
  local init="editz/__init__.py" changelog="CHANGELOG.md"

  [ -z "$("$git" status --porcelain)" ] || die "working tree is not clean"
  [ "$("$git" rev-parse --abbrev-ref HEAD)" = "main" ] || die "not on main"
  "$git" fetch --quiet origin main
  [ "$("$git" rev-list --count HEAD..origin/main)" = "0" ] || die "main is behind origin/main; pull first"

  local current major minor patch new tag
  current="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$init")"
  [[ "$current" =~ ^([0-9]+)\.([0-9]+)\.([0-9]+)$ ]] || die "cannot parse current version '$current'"
  major="${BASH_REMATCH[1]}"; minor="${BASH_REMATCH[2]}"; patch="${BASH_REMATCH[3]}"
  case "$bump" in
    major) new="$((major + 1)).0.0" ;;
    minor) new="${major}.$((minor + 1)).0" ;;
    patch) new="${major}.${minor}.$((patch + 1))" ;;
    *)
      [[ "$bump" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "not major|minor|patch|X.Y.Z: $bump"
      new="$bump"
      ;;
  esac
  tag="v${new}"

  # A resumed --local-publish: HEAD already is the unpushed release commit for this very version.
  local resuming=0
  if [ $((local_publish + notes_only)) -ge 1 ] && [ "$new" = "$current" ] \
      && [ "$("$git" log -1 --format=%s)" = "release: ${tag}" ]; then
    resuming=1
  fi
  if [ "$resuming" = 0 ]; then
    [ "$("$git" rev-list --count origin/main..HEAD)" = "0" ] || die "main has unpushed commits; push or reset first"
  fi
  if [ "$resuming" = 0 ] && [ $((local_publish + notes_only)) = 0 ]; then
    if "$git" rev-parse -q --verify "refs/tags/${tag}" > /dev/null; then die "tag ${tag} already exists"; fi
  fi

  local base_head created_commit=0
  base_head="$("$git" rev-parse HEAD)"
  if [ "$new" = "$current" ]; then
    "$root/scripts/changelog-section.sh" "$new" > /dev/null || die "version is already ${new} but CHANGELOG has no section for it"
    echo "version is already ${new}; no bump commit"
  else
    local newest unreleased today tmp
    newest="$(printf '%s\n%s\n' "$current" "$new" | sort -V | tail -1)"
    [ "$newest" = "$new" ] || die "${new} is lower than the current version ${current}"
    unreleased="$(awk '/^## \[Unreleased\]/ {f=1; next} /^## \[/ {f=0} f' "$changelog")"
    [ -n "$(printf '%s' "$unreleased" | tr -d '[:space:]')" ] || die "CHANGELOG [Unreleased] is empty; add notes first"
    today="$(date +%Y-%m-%d)"
    tmp="$(mktemp)"
    awk -v v="$new" -v d="$today" '
      /^## \[Unreleased\]/ && !done { print; print ""; print "## [" v "] - " d; done = 1; next }
      { print }
    ' "$changelog" > "$tmp"
    mv "$tmp" "$changelog"
    sed -i.bak "s/^__version__ = \".*\"$/__version__ = \"${new}\"/" "$init" && rm -f "${init}.bak"
    "$git" add "$init" "$changelog"
    "$git" commit -q -m "release: ${tag}"
    created_commit=1
  fi

  if [ "$notes_only" = 1 ]; then
    notes_only_steps "$root" "$new" "$tag"
    return 0
  fi
  if [ "$local_publish" = 1 ]; then
    local_publish_steps "$root" "$new" "$tag" "$created_commit" "$base_head"
    return 0
  fi

  if "$git" rev-parse -q --verify "refs/tags/${tag}" > /dev/null; then die "tag ${tag} already exists"; fi
  "$git" tag -a "$tag" -m "$tag"
  echo "created ${tag}$([ "$created_commit" = 1 ] && echo " (commit 'release: ${tag}')")"
  local cmd="git push origin main ${tag}"
  if [ "$push" = 1 ]; then
    echo "+ ${cmd}"
    "$git" push origin main "$tag"
  else
    echo "push with: ${cmd}"
  fi
}

# Nothing is ever force-reset. A failed validation may take back ONLY the release commit this run created, and only
# while HEAD is still exactly that commit and the tree is clean (`reset --keep` also refuses to clobber changes);
# otherwise everything is left as it is and the user is told what to do.
abort_unreleased() { # abort_unreleased <created_commit> <base_head> <release_sha> <message>
  local created="$1" base="$2" release_sha="$3" msg="$4" git="${EDITZ_GIT:-git}"
  if [ "$created" = 1 ] && [ "$("$git" rev-parse HEAD)" = "$release_sha" ] && [ -z "$("$git" status --porcelain)" ]; then
    "$git" reset -q --keep "$base"
    echo "took back the release commit (HEAD is ${base:0:7} again)" >&2
  elif [ "$created" = 1 ]; then
    echo "left your checkout untouched; the release commit ${release_sha:0:7} is still there: undo it yourself if you do not want it (git reset --keep ${base:0:7})" >&2
  fi
  die "$msg"
}

# The tested commit must be the one being released: HEAD unmoved, tree clean, results for exactly this commit and tree.
assert_stable() { # assert_stable <release_sha> <release_tree> <results.json> <step>
  local release_sha="$1" release_tree="$2" results="$3" step="$4" git="${EDITZ_GIT:-git}"
  [ "$("$git" rev-parse HEAD)" = "$release_sha" ] || die "HEAD moved from ${release_sha:0:7} before ${step}; nothing more was published (your changes are untouched)"
  [ -z "$("$git" status --porcelain)" ] || die "the working tree changed before ${step}; nothing more was published (your changes are untouched)"
  "$PY" -c "
import json, sys
r = json.load(open(sys.argv[1]))
sys.exit(0 if r.get('sha') == sys.argv[2] and r.get('tree') == sys.argv[3] and r.get('ok') and not r.get('dirty') else 1)" \
    "$results" "$release_sha" "$release_tree" || die "local CI results do not describe commit ${release_sha:0:7} (before ${step})"
}

# HEAD unmoved and the tree clean since the release commit was made (nothing of anyone's is ever reset).
assert_head_clean() { # assert_head_clean <release_sha> <step>
  local git="${EDITZ_GIT:-git}"
  [ "$("$git" rev-parse HEAD)" = "$1" ] || die "HEAD moved from ${1:0:7} before ${2}; nothing more was published (your changes are untouched)"
  [ -z "$("$git" status --porcelain)" ] || die "the working tree changed before ${2}; nothing more was published (your changes are untouched)"
}

notes_only_steps() { # notes_only_steps <root> <version> <tag>
  local root="$1" new="$2" tag="$3" git="${EDITZ_GIT:-git}" gh="${EDITZ_GH:-gh}"
  local release_sha notes
  release_sha="$("$git" rev-parse HEAD)"
  notes="$(mktemp)"
  "$root/scripts/changelog-section.sh" "$new" > "$notes"

  echo "==> 1/3 tag ${tag} at ${release_sha:0:7}"
  assert_head_clean "$release_sha" "tagging"
  if "$git" rev-parse -q --verify "refs/tags/${tag}" > /dev/null; then
    [ "$("$git" rev-parse "${tag}^{commit}")" = "$release_sha" ] || die "tag ${tag} exists but is not at the release commit"
    echo "tag ${tag} already at the release commit"
  else
    "$git" tag -a "$tag" "$release_sha" -m "$tag"
  fi

  echo "==> 2/3 push main and ${tag}"
  assert_head_clean "$release_sha" "pushing"
  "$git" push origin "${release_sha}:refs/heads/main" "refs/tags/${tag}"

  echo "==> 3/3 GitHub release (notes only, no files)"
  assert_head_clean "$release_sha" "the GitHub release"
  local -a pre=()
  case "$tag" in *-*) pre=(--prerelease) ;; esac
  if "$gh" release view "$tag" > /dev/null 2>&1; then
    "$gh" release edit "$tag" --notes-file "$notes"
  else
    "$gh" release create "$tag" --verify-tag --title "$tag" --notes-file "$notes" ${pre[@]+"${pre[@]}"}
  fi
  rm -f "$notes"
  echo "released ${tag} (notes only): $("$gh" release view "$tag" --json url -q .url 2> /dev/null || echo "(see gh release view ${tag})")"
}

local_publish_steps() { # local_publish_steps <root> <version> <tag> <created_commit> <base_head>
  local root="$1" new="$2" tag="$3" created="$4" base="$5"
  local git="${EDITZ_GIT:-git}" gh="${EDITZ_GH:-gh}" uv="${EDITZ_UV:-uv}"
  local ci="${EDITZ_CI_LOCAL:-$root/scripts/ci-local.sh}" dist="$root/dist" results="$root/build/ci-local/results.json"
  local release_sha release_tree
  release_sha="$("$git" rev-parse HEAD)"
  release_tree="$("$git" rev-parse 'HEAD^{tree}')"

  echo "==> 1/5 validate ${tag} (${release_sha:0:7})"
  local have=0
  if [ -f "$results" ] && "$PY" -c "
import json, sys
r = json.load(open(sys.argv[1]))
sys.exit(0 if r.get('sha') == sys.argv[2] and r.get('tree') == sys.argv[3] and r.get('ok') and not r.get('dirty') else 1)" \
      "$results" "$release_sha" "$release_tree"; then
    have=1
    echo "local CI results for ${release_sha:0:7} already exist and passed; reusing them"
  fi
  if [ "$have" = 0 ]; then
    "$ci" --binaries || abort_unreleased "$created" "$base" "$release_sha" "local CI failed; nothing was tagged or published"
  fi
  # the gate explains itself (stderr is kept); then the release commit, if it is ours and still intact, is taken back
  (assert_stable "$release_sha" "$release_tree" "$results" "building the artifacts") \
    || abort_unreleased "$created" "$base" "$release_sha" "the checkout changed during local CI (or its results are for another commit); nothing was tagged or published"

  rm -rf "$dist"
  mkdir -p "$dist/.src"
  "$git" archive "$release_sha" | tar -x -C "$dist/.src"   # wheel and sdist come from the frozen tested commit
  "$uv" build --out-dir "$dist" "$dist/.src" > /dev/null || abort_unreleased "$created" "$base" "$release_sha" "uv build failed"
  rm -rf "$dist/.src"
  local f
  for f in "$root"/build/ci-local/bin/editz-"${tag}"-*; do
    if [ -f "$f" ]; then cp "$f" "$dist/"; fi
  done
  "$PY" "$root/scripts/validated.py" make "$results" "$dist" "$tag" ${EDITZ_REQUIRE:+--require "$EDITZ_REQUIRE"} \
    || abort_unreleased "$created" "$base" "$release_sha" "validation failed; nothing was tagged or published"
  local manifest="$dist/validated.json" platforms
  platforms="$("$PY" "$root/scripts/validated.py" platforms "$manifest" | tr '\n' ' ' | sed 's/ $//')"
  cp "$root/install.sh" "$dist/install.sh"
  "$root/scripts/changelog-section.sh" "$new" > "$dist/release-notes.md"
  printf '\nValidated binaries (built and smoke-tested locally): %s.\n' "$platforms" >> "$dist/release-notes.md"

  echo "==> 2/5 tag ${tag}"
  assert_stable "$release_sha" "$release_tree" "$results" "tagging"
  if "$git" rev-parse -q --verify "refs/tags/${tag}" > /dev/null; then
    [ "$("$git" rev-parse "${tag}^{commit}")" = "$release_sha" ] || die "tag ${tag} exists but is not at the tested commit"
    echo "tag ${tag} already at the tested commit"
  else
    "$git" tag -a "$tag" "$release_sha" -m "$tag"   # the tested commit by name, never an implicit HEAD
  fi

  echo "==> 3/5 push main and ${tag}"
  assert_stable "$release_sha" "$release_tree" "$results" "pushing"
  "$git" push origin "${release_sha}:refs/heads/main" "refs/tags/${tag}"

  echo "==> 4/5 private GitHub release"
  "$PY" "$root/scripts/validated.py" verify "$manifest" "$tag" || die "the artifacts no longer match the validation manifest; nothing more was published"
  assert_stable "$release_sha" "$release_tree" "$results" "the private release"
  local -a assets=("$dist/$("$PY" "$root/scripts/validated.py" get "$manifest" wheel)"
                   "$dist/$("$PY" "$root/scripts/validated.py" get "$manifest" sdist)" "$dist/install.sh" "$manifest")
  for f in "$dist"/editz-"${tag}"-*.tar.gz "$dist"/editz-"${tag}"-*.tar.gz.sha256; do
    if [ -f "$f" ]; then assets+=("$f"); fi
  done
  local -a pre=()
  case "$tag" in *-*) pre=(--prerelease) ;; esac
  if "$gh" release view "$tag" > /dev/null 2>&1; then
    "$gh" release upload "$tag" "${assets[@]}" --clobber
  else
    "$gh" release create "$tag" "${assets[@]}" --title "$tag" --notes-file "$dist/release-notes.md" ${pre[@]+"${pre[@]}"}
  fi

  echo "==> 5/5 public tap"
  assert_stable "$release_sha" "$release_tree" "$results" "the tap release"
  "$root/scripts/publish-tap.sh" "$tag" --manifest "$manifest" --notes "$dist/release-notes.md"
  echo "released ${tag}: $("$gh" release view "$tag" --json url -q .url 2> /dev/null || echo "(see gh release view ${tag})")"
}

main "$@"
