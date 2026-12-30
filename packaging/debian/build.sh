#!/bin/sh
# Build the pixcut-studio and pixcut-studio-kiosk Debian packages.
#
#   packaging/debian/build.sh <version> [outdir]
#
# <version> is the Debian version: "1.2.3" for a release, "1.2.3~dev42" for a
# development build. Runs as root in a Debian container of the target release
# (debian:trixie), because the bundled Python environment is built for that
# release's python3 at its final path, /opt/pixcut-studio/venv. The web UI must be
# built first (cd frontend && npm ci && npm run build).
set -eu

VERSION="${1:?usage: build.sh <version> [outdir]}"
OUT="${2:-dist}"
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
ARCH=$(dpkg --print-architecture)
# Python's spelling of the same version: 1.2.3~dev42 -> 1.2.3.dev42
PYVERSION=$(echo "$VERSION" | sed 's/~/./')

echo "$VERSION" | grep -qE '^[0-9]+\.[0-9]+\.[0-9]+(~dev[0-9]+)?$' \
  || { echo "bad version: $VERSION (want 1.2.3 or 1.2.3~dev4)" >&2; exit 2; }
[ -f "$REPO/src/pixcut_studio/server/static/index.html" ] \
  || { echo "web UI not built: run 'npm ci && npm run build' in frontend/ first" >&2; exit 2; }
[ "$(id -u)" = 0 ] || { echo "run as root (in a container): the venv is built in /opt/pixcut-studio" >&2; exit 2; }
[ ! -e /opt/pixcut-studio ] || { echo "/opt/pixcut-studio exists: run in a fresh container" >&2; exit 2; }

export DEBIAN_FRONTEND=noninteractive
command -v python3 >/dev/null && python3 -m venv --help >/dev/null 2>&1 && command -v dpkg-deb >/dev/null \
  || { apt-get -qq update && apt-get -qq install -y --no-install-recommends python3 python3-venv python3-pip dpkg-dev ca-certificates >/dev/null; }

PYVER=$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$OUT"

# ---- the app, with this version stamped in
cp -a "$REPO/." "$WORK/src"
rm -rf "$WORK/src/frontend/node_modules" "$WORK/src/build" "$WORK/src/dist" "$WORK/src/.git"
sed -i "s/^version = \".*\"/version = \"$PYVERSION\"/" "$WORK/src/pyproject.toml"
sed -i "s/^__version__ = \".*\"/__version__ = \"$PYVERSION\"/" "$WORK/src/src/pixcut_studio/__init__.py"
# the versioned interpreter, so a later default python3 can't break the venv
"python$PYVER" -m venv /opt/pixcut-studio/venv
/opt/pixcut-studio/venv/bin/pip install --quiet --no-cache-dir --upgrade pip
/opt/pixcut-studio/venv/bin/pip install --quiet --no-cache-dir "$WORK/src"
/opt/pixcut-studio/venv/bin/pip uninstall --quiet -y pip

# ---- pixcut-studio: server, udev rules, users
P="$WORK/pixcut-studio"
mkdir -p "$P/opt/pixcut-studio" "$P/usr/bin" "$P/usr/lib/systemd/system" "$P/usr/lib/udev/rules.d" \
  "$P/usr/lib/sysusers.d" "$P/usr/share/pixcut-studio" "$P/usr/share/doc/pixcut-studio" "$P/DEBIAN"
cp -a /opt/pixcut-studio/venv "$P/opt/pixcut-studio/venv"
ln -s /opt/pixcut-studio/venv/bin/pixcut-studio "$P/usr/bin/pixcut-studio"
install -m 0644 "$REPO/deploy/pixcut-studio.service" "$P/usr/lib/systemd/system/"
install -m 0644 "$REPO/deploy/99-pixcut-studio.rules" "$P/usr/lib/udev/rules.d/60-pixcut-studio-printer.rules"
install -m 0644 "$REPO/deploy/90-pixcut-studio-usb-automount.rules" "$P/usr/lib/udev/rules.d/90-pixcut-studio-usb-automount.rules"
install -m 0644 "$HERE/pixcut-studio/sysusers.conf" "$P/usr/lib/sysusers.d/pixcut-studio.conf"
install -m 0644 "$REPO/deploy/config.example.json" "$P/usr/share/pixcut-studio/config.example.json"
install -m 0644 "$HERE/copyright" "$P/usr/share/doc/pixcut-studio/copyright"
install -m 0644 "$REPO/LICENSE" "$P/usr/share/doc/pixcut-studio/LICENSE"
for s in postinst prerm postrm; do install -m 0755 "$HERE/pixcut-studio/$s" "$P/DEBIAN/$s"; done
SIZE=$(du -sk "$P" | cut -f1)
sed -e "s/@VERSION@/$VERSION/g" -e "s/@ARCH@/$ARCH/g" -e "s/@PYVER@/$PYVER/g" -e "s/@SIZE@/$SIZE/g" \
  "$HERE/pixcut-studio/control" > "$P/DEBIAN/control"
dpkg-deb --root-owner-group -Zxz --build "$P" "$OUT/pixcut-studio_${VERSION}_${ARCH}.deb" >/dev/null

# ---- pixcut-studio-kiosk: the full-screen display
K="$WORK/pixcut-studio-kiosk"
mkdir -p "$K/usr/lib/pixcut-studio" "$K/usr/lib/systemd/system" "$K/usr/lib/sysusers.d" "$K/usr/lib/tmpfiles.d" \
  "$K/usr/share/doc/pixcut-studio-kiosk" "$K/DEBIAN"
install -m 0755 "$REPO/deploy/kiosk-browser.sh" "$K/usr/lib/pixcut-studio/kiosk-browser.sh"
install -m 0644 "$REPO/deploy/pixcut-studio-kiosk.service" "$K/usr/lib/systemd/system/"
install -m 0644 "$HERE/pixcut-studio-kiosk/sysusers.conf" "$K/usr/lib/sysusers.d/pixcut-studio-kiosk.conf"
install -m 0644 "$HERE/pixcut-studio-kiosk/tmpfiles.conf" "$K/usr/lib/tmpfiles.d/pixcut-studio-kiosk.conf"
install -m 0644 "$HERE/copyright" "$K/usr/share/doc/pixcut-studio-kiosk/copyright"
for s in postinst prerm postrm; do install -m 0755 "$HERE/pixcut-studio-kiosk/$s" "$K/DEBIAN/$s"; done
SIZE=$(du -sk "$K" | cut -f1)
sed -e "s/@VERSION@/$VERSION/g" -e "s/@SIZE@/$SIZE/g" "$HERE/pixcut-studio-kiosk/control" > "$K/DEBIAN/control"
dpkg-deb --root-owner-group -Zxz --build "$K" "$OUT/pixcut-studio-kiosk_${VERSION}_all.deb" >/dev/null

rm -rf /opt/pixcut-studio
ls -l "$OUT"/*.deb
