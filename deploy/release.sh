#!/usr/bin/env bash
# Make a release:  ./deploy/release.sh 1.0.1
#
# Before running: add a "## [1.0.1] - YYYY-MM-DD" section to CHANGELOG.md describing the changes.
# It then: writes VERSION, commits "Release v1.0.1", creates an annotated tag, pushes both,
# creates the GitHub Release (notes = that CHANGELOG section) and builds reelpeer:1.0.1 + :latest.
set -euo pipefail
cd "$(dirname "$0")/.."

ver="${1:-}"
[[ "$ver" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "usage: $0 MAJOR.MINOR.PATCH" >&2; exit 1; }
tag="v$ver"

[[ -z "$(git status --porcelain -- . ':!CHANGELOG.md')" ]] || { echo "commit or stash other changes first" >&2; exit 1; }
git rev-parse -q --verify "refs/tags/$tag" >/dev/null && { echo "$tag already exists" >&2; exit 1; }

# release notes = the CHANGELOG section for this version
notes="$(awk -v v="$ver" '$0 ~ "^## \\[" v "\\]" {f=1; next} f && /^## \[/ {exit} f' CHANGELOG.md | sed '/^\[.*\]: /d')"
[[ -n "${notes//[[:space:]]/}" ]] || { echo "CHANGELOG.md has no '## [$ver]' section" >&2; exit 1; }

echo "$ver" > VERSION
git add VERSION CHANGELOG.md
git commit -m "Release $tag"
git tag -a "$tag" -m "Reelpeer $tag"
git push origin HEAD "$tag"

gh release create "$tag" --title "Reelpeer $tag" --notes "$notes"

if command -v docker >/dev/null; then
  docker build --build-arg VERSION="$ver" -t "reelpeer:$ver" -t reelpeer:latest .
fi
echo "Released $tag"
