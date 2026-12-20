#!/bin/sh
# Print the package version for this CI run:
#   tag v1.2.3      -> 1.2.3  (the only builds that get published)
#   anything else   -> <pyproject version>~dev<pipeline number>
# Bump the version in pyproject.toml right after a release, so development
# builds sort above the last release.
set -eu
REPO=$(cd "$(dirname "$0")/../.." && pwd)
TAG="${CI_COMMIT_TAG:-}"
if echo "$TAG" | grep -qE '^v[0-9]+\.[0-9]+\.[0-9]+$'; then
    VERSION="${TAG#v}"
else
    BASE=$(sed -n 's/^version = "\([0-9]*\.[0-9]*\.[0-9]*\).*"/\1/p' "$REPO/pyproject.toml")
    VERSION="${BASE}~dev${CI_PIPELINE_NUMBER:-0}"
fi
echo "$VERSION"
