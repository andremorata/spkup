#!/usr/bin/env bash
# Re-sign spkup.app with the stable self-signed "spkup Code Signing" identity.
#
# macOS ties Accessibility, Input Monitoring and Microphone grants to the app's
# designated requirement. Ad hoc builds pin a per-build cdhash, so every new build
# loses the grants. A stable certificate pins the certificate instead, so the
# grants survive updates signed with the same identity.
#
# Usage:  scripts/sign-macos.sh path/to/spkup.app
# Env:    MACOS_SIGNING_P12_BASE64, MACOS_SIGNING_P12_PASSWORD
#           CI: the identity as a base64 .p12, imported into a throwaway keychain.
#         Without them the identity is looked up in your keychains (local builds).
#         With neither, a local build keeps the ad hoc signature and says so;
#         in CI (CI=true) the script fails instead.
set -euo pipefail

app="$1"
identity="spkup Code Signing"
keychain=""
sign_as="$identity"

if [ -n "${MACOS_SIGNING_P12_BASE64:-}" ]; then
  work="$(mktemp -d)"
  keychain="$work/spkup-signing.keychain-db"
  keychain_password="$(uuidgen)"
  original_keychains="$(security list-keychains -d user | tr -d '"')"
  # shellcheck disable=SC2086 # the list is space-separated keychain paths
  trap 'security list-keychains -d user -s $original_keychains; security delete-keychain "$keychain" >/dev/null 2>&1 || true; rm -rf "$work"' EXIT
  printf '%s' "$MACOS_SIGNING_P12_BASE64" | base64 --decode > "$work/identity.p12"
  security create-keychain -p "$keychain_password" "$keychain"
  security unlock-keychain -p "$keychain_password" "$keychain"
  security import "$work/identity.p12" -k "$keychain" \
    -P "${MACOS_SIGNING_P12_PASSWORD:-}" -T /usr/bin/codesign >/dev/null
  security set-key-partition-list -S apple-tool:,apple: -s \
    -k "$keychain_password" "$keychain" >/dev/null
  # codesign on the macos-26 runner did not find the identity by name in a keychain
  # outside the search list, so add it there and sign by the certificate hash.
  # shellcheck disable=SC2086
  security list-keychains -d user -s "$keychain" $original_keychains
  echo "Identities in the CI keychain (names and hashes only):"
  security find-identity "$keychain"
  sign_as="$(security find-identity "$keychain" \
    | awk -v name="\"$identity\"" 'index($0, name) { print $2; exit }')"
  if [ -z "$sign_as" ]; then
    echo "error: the .p12 holds no \"$identity\" identity (certificate plus private key)." >&2
    exit 1
  fi
elif [ "${CI:-}" = "true" ]; then
  # A release without the stable identity would cost every user their grants.
  echo "error: MACOS_SIGNING_P12_BASE64 is empty in CI; refusing to ship an ad hoc build." >&2
  exit 1
elif ! security find-identity -p codesigning | grep -Fq "\"$identity\""; then
  echo "warning: no \"$identity\" identity; keeping the ad hoc signature." >&2
  echo "warning: macOS will ask for its permissions again after installing this build." >&2
  exit 0
fi

codesign --force --deep --sign "$sign_as" ${keychain:+--keychain "$keychain"} "$app"
codesign --verify --deep --strict "$app"
codesign -d -r- "$app" 2>&1 | grep "designated =>"
