#!/usr/bin/env bash
# Sign spkup.app, and notarize it when the Developer ID secrets are there.
#
# macOS ties Accessibility, Input Monitoring and Microphone grants to the app's
# designated requirement. Ad hoc builds pin a per-build cdhash, so every new build
# loses the grants. A certificate pins the certificate (self-signed) or the team
# (Developer ID) instead, so the grants survive updates signed the same way.
#
# Usage:  scripts/sign-macos.sh path/to/spkup.app
# Env:    DEVELOPER_ID_P12, DEVELOPER_ID_P12_PASSWORD, NOTARY_KEY, NOTARY_KEY_ID, NOTARY_ISSUER_ID
#           All five: Developer ID, hardened runtime, notarization and stapled ticket.
#           Only some of them is an error: a release never falls back in silence.
#         MACOS_SIGNING_P12_BASE64, MACOS_SIGNING_P12_PASSWORD
#           Without the five above: the self-signed "spkup Code Signing" identity.
#         Without any of them that identity is looked up in your keychains (local builds).
#         With neither, a local build gets an ad hoc signature and says so;
#         in CI (CI=true) the script fails instead.
set -euo pipefail

app="$1"
team="PUPM94MU32"
here="$(cd "$(dirname "$0")" && pwd)"
work="$(mktemp -d)"
keychain=""
original_keychains=""

cleanup() {
  if [ -n "$keychain" ]; then
    # shellcheck disable=SC2086 # the list is space-separated keychain paths
    security list-keychains -d user -s $original_keychains
    security delete-keychain "$keychain" >/dev/null 2>&1 || true
  fi
  rm -rf "$work"
}
trap cleanup EXIT

# import_identity BASE64_P12 PASSWORD NAME: put the identity in a throwaway keychain
# and set sign_as to its certificate hash.
import_identity() {
  local keychain_password
  keychain_password="$(uuidgen)"
  original_keychains="$(security list-keychains -d user | tr -d '"')"
  printf '%s' "$1" | base64 --decode > "$work/identity.p12"
  keychain="$work/spkup-signing.keychain-db"
  security create-keychain -p "$keychain_password" "$keychain"
  security set-keychain-settings -lut 21600 "$keychain"
  security unlock-keychain -p "$keychain_password" "$keychain"
  security import "$work/identity.p12" -k "$keychain" -P "$2" -T /usr/bin/codesign >/dev/null
  rm "$work/identity.p12"
  security set-key-partition-list -S apple-tool:,apple: -s \
    -k "$keychain_password" "$keychain" >/dev/null
  # codesign on the macos-26 runner did not find the identity by name in a keychain
  # outside the search list, so add it there and sign by the certificate hash.
  # shellcheck disable=SC2086
  security list-keychains -d user -s "$keychain" $original_keychains
  echo "Identities in the CI keychain (names and hashes only):"
  security find-identity "$keychain"
  sign_as="$(security find-identity "$keychain" \
    | awk -v name="$3" '!found && index($0, name) { print $2; found=1 }')"
  if [ -z "$sign_as" ]; then
    echo "error: the .p12 holds no \"$3\" identity (certificate plus private key)." >&2
    exit 1
  fi
}

# sign_app IDENTITY [CODESIGN OPTIONS...]: every binary from the inside out, then the app.
# codesign --deep skips the second MLX build in Contents/Resources, and Apple rejects
# unsigned binaries wherever they are.
sign_app() {
  local identity="$1"
  shift
  if [ -n "$keychain" ]; then set -- "$@" --keychain "$keychain"; fi
  find "$app/Contents" -depth -type f -print0 | xargs -0 file --no-pad \
    | sed -n 's/: *Mach-O.*//p' | sed 's/ (for architecture.*//' | awk '!seen[$0]++' \
    | tr '\n' '\0' > "$work/binaries"
  xargs -0 codesign --force --sign "$identity" "$@" < "$work/binaries"
  if [ "$developer_id" = true ]; then
    set -- "$@" --entitlements "$here/spkup.entitlements"
  fi
  codesign --force --sign "$identity" "$@" "$app"
  codesign --verify --deep --strict "$app"
  codesign -d -r- "$app" 2>&1 | grep "designated =>"
}

notarize() {
  # A build signed any other way must never get the notarized name.
  local details
  details="$(codesign -dv "$app" 2>&1)"
  grep -qx "TeamIdentifier=$team" <<< "$details" || { echo "error: not signed by team $team" >&2; exit 1; }
  grep -q 'flags=.*runtime' <<< "$details" || { echo "error: no hardened runtime" >&2; exit 1; }

  printf '%s\n' "$NOTARY_KEY" > "$work/notary.p8"
  local credentials=(--key "$work/notary.p8" --key-id "$NOTARY_KEY_ID" --issuer "$NOTARY_ISSUER_ID")
  ditto -c -k --keepParent "$app" "$work/notarize.zip"
  xcrun notarytool submit "$work/notarize.zip" "${credentials[@]}" --wait --timeout 30m \
    | tee "$work/notarize.log" || true  # the status below decides
  if ! grep -q 'status: Accepted' "$work/notarize.log"; then
    # Apple's log names each binary it rejected.
    xcrun notarytool log "$(awk '/ id: /{print $2; exit}' "$work/notarize.log")" "${credentials[@]}" || true
    echo "error: Apple did not accept the build" >&2
    exit 1
  fi
  # Stapled, so Gatekeeper opens the app without asking Apple, even offline.
  xcrun stapler staple "$app"
  spctl -a -vv -t exec "$app" 2>&1 | tee "$work/spctl.log"
  grep -q 'source=Notarized Developer ID' "$work/spctl.log" \
    || { echo "error: Gatekeeper does not accept the build" >&2; exit 1; }
}

developer_id=false
missing=()
for name in DEVELOPER_ID_P12 DEVELOPER_ID_P12_PASSWORD NOTARY_KEY NOTARY_KEY_ID NOTARY_ISSUER_ID; do
  if [ -n "${!name:-}" ]; then developer_id=true; else missing+=("$name"); fi
done

if [ "$developer_id" = true ]; then
  if [ "${#missing[@]}" -gt 0 ]; then
    echo "error: Developer ID is set up only in part. Missing: ${missing[*]}" >&2
    exit 1
  fi
  echo "Signing with Developer ID (team $team) and notarizing."
  import_identity "$DEVELOPER_ID_P12" "$DEVELOPER_ID_P12_PASSWORD" "Developer ID Application:"
  sign_app "$sign_as" --options runtime --timestamp
  notarize
  exit 0
fi

identity="spkup Code Signing"
if [ -n "${MACOS_SIGNING_P12_BASE64:-}" ]; then
  echo "No Developer ID secrets: signing with the self-signed \"$identity\" identity, not notarized."
  import_identity "$MACOS_SIGNING_P12_BASE64" "${MACOS_SIGNING_P12_PASSWORD:-}" "\"$identity\""
  sign_app "$sign_as"
elif [ "${CI:-}" = true ]; then
  # A release without the stable identity would cost every user their grants.
  echo "error: MACOS_SIGNING_P12_BASE64 is empty in CI; refusing to ship an ad hoc build." >&2
  exit 1
elif security find-identity -p codesigning | grep -F "\"$identity\"" >/dev/null; then
  sign_app "$identity"
else
  echo "warning: no \"$identity\" identity; using an ad hoc signature." >&2
  echo "warning: macOS will ask for its permissions again after installing this build." >&2
  sign_app -
fi
