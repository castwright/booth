#!/usr/bin/env bash
# Notarize a signed .dmg with Apple, staple the ticket and check Gatekeeper
# accepts both the image and the app inside it.
#
#   scripts/macos-notarize.sh dist/Castwright-0.2.0.dmg
#
# Authenticates with an App Store Connect API key, read from the environment
# (docs/macos-signing.md):
#   MACOS_NOTARY_KEY_ID     the key's ID
#   MACOS_NOTARY_ISSUER_ID  the issuer ID on the same page
#   MACOS_NOTARY_KEY_P8     the .p8 file's contents
# The key is written to a private temporary file for notarytool and removed
# on exit. Nothing here prints it.
set -euo pipefail

dmg=${1:?usage: macos-notarize.sh DMG}
: "${MACOS_NOTARY_KEY_ID:?not set}" "${MACOS_NOTARY_ISSUER_ID:?not set}" "${MACOS_NOTARY_KEY_P8:?not set}"

work=$(mktemp -d)
mnt=""
cleanup() {
  [ -n "$mnt" ] && hdiutil detach -quiet "$mnt" || true
  rm -rf "$work"
}
trap cleanup EXIT

key="$work/AuthKey_${MACOS_NOTARY_KEY_ID}.p8"
(umask 077 && printf '%s\n' "$MACOS_NOTARY_KEY_P8" > "$key")
auth=(--key "$key" --key-id "$MACOS_NOTARY_KEY_ID" --issuer "$MACOS_NOTARY_ISSUER_ID")

echo "Submitting $dmg for notarization (usually a few minutes)..."
xcrun notarytool submit "$dmg" "${auth[@]}" --wait --timeout 1h --output-format json \
  > "$work/submit.json" || true
id=$(plutil -extract id raw "$work/submit.json" 2>/dev/null || true)
status=$(plutil -extract status raw "$work/submit.json" 2>/dev/null || true)
echo "Submission ${id:-?}: ${status:-no status}"
if [ "$status" != "Accepted" ]; then
  cat "$work/submit.json" || true
  [ -n "$id" ] && xcrun notarytool log "$id" "${auth[@]}" || true
  exit 1
fi

xcrun stapler staple "$dmg"
xcrun stapler validate "$dmg"
spctl -a -vv -t open --context context:primary-signature "$dmg"

mnt=$(hdiutil attach -nobrowse -readonly -noautoopen "$dmg" | awk -F'\t' '/\/Volumes\//{print $NF}')
app=$(find "$mnt" -maxdepth 1 -name '*.app' | head -1)
spctl -a -vv -t exec "$app"
echo "Gatekeeper accepts $dmg"
