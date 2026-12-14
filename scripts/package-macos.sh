#!/usr/bin/env bash
# Zip dist/spkup.app for a release and print the name of the ZIP, which goes in dist/.
#
# A notarized build gets another name: spkup-X.Y.Z-macos-arm64-notarized.zip. Versions up to
# 0.7.1 ignore that name. They cannot verify Developer ID, so they must first update to the
# last self-signed release, which can. The folder inside the ZIP is the same in both.
#
# Usage:  scripts/package-macos.sh X.Y.Z
set -euo pipefail
cd "$(dirname "$0")/../dist"

bundle="spkup-$1-macos-arm64"
archive="$bundle.zip"
# The ticket is the proof: only a build that Apple accepted and that was stapled has one.
if xcrun stapler validate spkup.app >&2; then
  archive="$bundle-notarized.zip"
elif codesign -dv spkup.app 2>&1 | grep -x "TeamIdentifier=PUPM94MU32" >&2; then
  echo "error: signed with Developer ID but no notarization ticket found" >&2
  exit 1
fi

rm -rf "$bundle" "$bundle.zip" "$bundle-notarized.zip"
mkdir "$bundle"
ditto spkup.app "$bundle/spkup.app"
ditto -c -k --keepParent "$bundle" "$archive"
echo "$archive"
