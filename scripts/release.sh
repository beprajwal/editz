#!/usr/bin/env bash
# Cut a release: bump the version, roll CHANGELOG [Unreleased] into a dated section, commit and tag.
# Usage: scripts/release.sh <major|minor|patch|X.Y.Z> [--push]
# If X.Y.Z already is the package version and CHANGELOG has that section, only the tag is created.
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: scripts/release.sh <major|minor|patch|X.Y.Z> [--push]

Refuses on a dirty tree, outside main, or when main is behind origin/main.
Bumps editz/__init__.py, moves CHANGELOG.md [Unreleased] into "[X.Y.Z] - <date>",
commits "release: vX.Y.Z" and tags vX.Y.Z. Prints the push command; --push runs it.
EOF
}

die() { echo "error: $*" >&2; exit 1; }

bump=""
push=0
for arg in "$@"; do
  case "$arg" in
    -h|--help) usage; exit 0 ;;
    --push) push=1 ;;
    -*) usage >&2; die "unknown option: $arg" ;;
    *) [ -z "$bump" ] || die "only one version argument allowed"; bump="$arg" ;;
  esac
done
[ -n "$bump" ] || { usage >&2; exit 2; }

root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"
init="editz/__init__.py"
changelog="CHANGELOG.md"

[ -z "$(git status --porcelain)" ] || die "working tree is not clean"
[ "$(git rev-parse --abbrev-ref HEAD)" = "main" ] || die "not on main"
git fetch --quiet origin main
[ "$(git rev-list --count HEAD..origin/main)" = "0" ] || die "main is behind origin/main; pull first"
[ "$(git rev-list --count origin/main..HEAD)" = "0" ] || die "main has unpushed commits; push or reset first"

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
git rev-parse -q --verify "refs/tags/${tag}" >/dev/null && die "tag ${tag} already exists"

if [ "$new" = "$current" ]; then
  scripts/changelog-section.sh "$new" >/dev/null || die "version is already ${new} but CHANGELOG has no section for it"
  echo "version is already ${new}; tagging only"
  commit=0
else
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
  git add "$init" "$changelog"
  git commit -q -m "release: ${tag}"
  commit=1
fi

git tag -a "$tag" -m "$tag"
echo "created ${tag}$([ "$commit" = 1 ] && echo " (commit 'release: ${tag}')")"

cmd="git push origin main ${tag}"
if [ "$push" = 1 ]; then
  echo "+ ${cmd}"
  git push origin main "$tag"
else
  echo "push with: ${cmd}"
fi
