#!/bin/sh
# Build the pixcut and pixcut-kiosk Debian packages.
#
#   packaging/debian/build.sh <version> [outdir]
#
# <version> is the Debian version: "1.2.3" for a release, "1.2.3~dev42" for a
# development build. Runs as root in a Debian container of the target release
# (debian:trixie), because the bundled Python environment is built for that
# release's python3 at its final path, /opt/pixcut/venv. The web UI must be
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
[ -f "$REPO/src/pixcut/server/static/index.html" ] \
  || { echo "web UI not built: run 'npm ci && npm run build' in frontend/ first" >&2; exit 2; }
[ "$(id -u)" = 0 ] || { echo "run as root (in a container): the venv is built in /opt/pixcut" >&2; exit 2; }
[ ! -e /opt/pixcut ] || { echo "/opt/pixcut exists: run in a fresh container" >&2; exit 2; }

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
sed -i "s/^__version__ = \".*\"/__version__ = \"$PYVERSION\"/" "$WORK/src/src/pixcut/__init__.py"
# the versioned interpreter, so a later default python3 can't break the venv
"python$PYVER" -m venv /opt/pixcut/venv
/opt/pixcut/venv/bin/pip install --quiet --no-cache-dir --upgrade pip
/opt/pixcut/venv/bin/pip install --quiet --no-cache-dir "$WORK/src"
/opt/pixcut/venv/bin/pip uninstall --quiet -y pip

# ---- pixcut: server, udev rules, users
P="$WORK/pixcut"
mkdir -p "$P/opt/pixcut" "$P/usr/bin" "$P/usr/lib/systemd/system" "$P/usr/lib/udev/rules.d" \
  "$P/usr/lib/sysusers.d" "$P/usr/share/pixcut" "$P/usr/share/doc/pixcut" "$P/DEBIAN"
cp -a /opt/pixcut/venv "$P/opt/pixcut/venv"
ln -s /opt/pixcut/venv/bin/pixcut "$P/usr/bin/pixcut"
install -m 0644 "$REPO/deploy/pixcut.service" "$P/usr/lib/systemd/system/"
install -m 0644 "$REPO/deploy/99-pixcut.rules" "$P/usr/lib/udev/rules.d/60-pixcut-printer.rules"
install -m 0644 "$REPO/deploy/90-pixcut-usb-automount.rules" "$P/usr/lib/udev/rules.d/90-pixcut-usb-automount.rules"
install -m 0644 "$HERE/pixcut/sysusers.conf" "$P/usr/lib/sysusers.d/pixcut.conf"
install -m 0644 "$REPO/deploy/config.example.json" "$P/usr/share/pixcut/config.example.json"
install -m 0644 "$HERE/copyright" "$P/usr/share/doc/pixcut/copyright"
install -m 0644 "$REPO/LICENSE" "$P/usr/share/doc/pixcut/LICENSE"
for s in postinst prerm postrm; do install -m 0755 "$HERE/pixcut/$s" "$P/DEBIAN/$s"; done
SIZE=$(du -sk "$P" | cut -f1)
sed -e "s/@VERSION@/$VERSION/g" -e "s/@ARCH@/$ARCH/g" -e "s/@PYVER@/$PYVER/g" -e "s/@SIZE@/$SIZE/g" \
  "$HERE/pixcut/control" > "$P/DEBIAN/control"
dpkg-deb --root-owner-group -Zxz --build "$P" "$OUT/pixcut_${VERSION}_${ARCH}.deb" >/dev/null

# ---- pixcut-kiosk: the full-screen display
K="$WORK/pixcut-kiosk"
mkdir -p "$K/usr/lib/pixcut" "$K/usr/lib/systemd/system" "$K/usr/lib/sysusers.d" "$K/usr/lib/tmpfiles.d" \
  "$K/usr/share/doc/pixcut-kiosk" "$K/DEBIAN"
install -m 0755 "$REPO/deploy/kiosk-browser.sh" "$K/usr/lib/pixcut/kiosk-browser.sh"
install -m 0644 "$REPO/deploy/pixcut-kiosk.service" "$K/usr/lib/systemd/system/"
install -m 0644 "$HERE/pixcut-kiosk/sysusers.conf" "$K/usr/lib/sysusers.d/pixcut-kiosk.conf"
install -m 0644 "$HERE/pixcut-kiosk/tmpfiles.conf" "$K/usr/lib/tmpfiles.d/pixcut-kiosk.conf"
install -m 0644 "$HERE/copyright" "$K/usr/share/doc/pixcut-kiosk/copyright"
for s in postinst prerm postrm; do install -m 0755 "$HERE/pixcut-kiosk/$s" "$K/DEBIAN/$s"; done
SIZE=$(du -sk "$K" | cut -f1)
sed -e "s/@VERSION@/$VERSION/g" -e "s/@SIZE@/$SIZE/g" "$HERE/pixcut-kiosk/control" > "$K/DEBIAN/control"
dpkg-deb --root-owner-group -Zxz --build "$K" "$OUT/pixcut-kiosk_${VERSION}_all.deb" >/dev/null

rm -rf /opt/pixcut
ls -l "$OUT"/*.deb
