#!/bin/sh
# Print the package version for this CI run:
#   tag v1.2.3      -> 1.2.3  (the only builds that get published)
#   anything else   -> <pyproject version>~dev<run number>
# Bump the version in pyproject.toml right after a release, so development
# builds sort above the last release.
set -eu
REPO=$(cd "$(dirname "$0")/../.." && pwd)
TAG=""
[ "${GITHUB_REF_TYPE:-}" != tag ] || TAG="$GITHUB_REF_NAME"
if echo "$TAG" | grep -qE '^v[0-9]+\.[0-9]+\.[0-9]+$'; then
    VERSION="${TAG#v}"
else
    BASE=$(sed -n 's/^version = "\([0-9]*\.[0-9]*\.[0-9]*\).*"/\1/p' "$REPO/pyproject.toml")
    VERSION="${BASE}~dev${GITHUB_RUN_NUMBER:-0}"
fi
echo "$VERSION"
