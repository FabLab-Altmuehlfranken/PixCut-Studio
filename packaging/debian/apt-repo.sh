#!/bin/sh
# Turn a directory of .debs into a signed flat apt repository, in place.
#
#   packaging/debian/apt-repo.sh <dir with .debs>
#
# The release workflow attaches the result to the GitHub release, so
#   https://github.com/<owner>/<repo>/releases/latest/download ./
# is an apt source that always offers the latest release. Needs dpkg-dev,
# apt-utils and gnupg, and the signing key's armored private key (without a
# passphrase) in APT_SIGNING_KEY. README.md ("Releases") says how to make one.
set -eu
cd "${1:?usage: apt-repo.sh <dir>}"
: "${APT_SIGNING_KEY:?set the APT_SIGNING_KEY secret (see README.md, Releases)}"

GNUPGHOME=$(mktemp -d)
export GNUPGHOME
trap 'gpgconf --kill all; rm -rf "$GNUPGHOME"' EXIT
printf '%s\n' "$APT_SIGNING_KEY" | gpg --batch --quiet --import

dpkg-scanpackages --multiversion . > Packages
gzip -9kf Packages
rm -f Release InRelease Release.gpg
# written outside first, or Release would list itself
apt-ftparchive \
  -o APT::FTPArchive::Release::Origin=PixCut-Studio \
  -o APT::FTPArchive::Release::Label="PixCut Studio" \
  -o APT::FTPArchive::Release::Suite=stable \
  release . > "$GNUPGHOME/Release"
cp "$GNUPGHOME/Release" Release
gpg --batch --yes --clearsign -o InRelease Release
gpg --batch --yes --armor --detach-sign -o Release.gpg Release
gpg --batch --yes --armor --export > pixcut-studio.asc
ls -l
