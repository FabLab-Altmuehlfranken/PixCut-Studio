#!/bin/sh
# Upload the built packages to the Forgejo Debian package registry.
#
#   packaging/debian/publish.sh <dir with .debs> <component>
#
# Needs REGISTRY_USERNAME / REGISTRY_PASSWORD (a Forgejo user and a token with
# package write access). Kiosks add the repository with
#   https://git.lewd.wtf/api/packages/<owner>/debian <distribution> <component>
# A version that is already published is left alone (Forgejo answers 409).
set -eu
case "${CI_COMMIT_TAG:-}" in
    v[0-9]*) ;;
    *) [ -n "${PIXCUT_PUBLISH_UNTAGGED:-}" ] || { echo "publish.sh: not a release tag (CI_COMMIT_TAG='${CI_COMMIT_TAG:-}'); nothing published" >&2; exit 1; } ;;
esac
DIR="${1:?usage: publish.sh <dir> <component>}"
COMPONENT="${2:?usage: publish.sh <dir> <component>}"
FORGEJO="${FORGEJO_URL:-https://git.lewd.wtf}"
OWNER="${PACKAGE_OWNER:-ciapa}"
DIST="${DEBIAN_DISTRIBUTION:-trixie}"
: "${REGISTRY_USERNAME:?}" "${REGISTRY_PASSWORD:?}"

for deb in "$DIR"/*.deb; do
    code=$(curl -sS -o /tmp/publish-response -w '%{http_code}' \
        --user "$REGISTRY_USERNAME:$REGISTRY_PASSWORD" --upload-file "$deb" \
        "$FORGEJO/api/packages/$OWNER/debian/pool/$DIST/$COMPONENT/upload")
    case "$code" in
        201) echo "published $(basename "$deb") to $DIST/$COMPONENT" ;;
        409) echo "already published: $(basename "$deb")" ;;
        *) echo "upload of $(basename "$deb") failed: HTTP $code" >&2; cat /tmp/publish-response >&2; exit 1 ;;
    esac
done
