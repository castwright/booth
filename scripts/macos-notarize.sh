#!/usr/bin/env bash
# Have Apple notarize a signed Castwright Booth.app or .dmg, and staple the ticket to it.
#
#   scripts/macos-notarize.sh build/.../Castwright Booth.app   # zipped to submit, app stapled
#   scripts/macos-notarize.sh dist/Castwright-0.2.0.dmg
#
# A release does both, app first: the image's ticket doesn't travel with an
# app copied out of it into Applications, and without its own an app needs
# Apple's servers on first launch (the same order as benchhud, #426 there).
#
# Authenticates with an App Store Connect API key from the environment
# (docs/macos-signing.md):
#   APPLE_API_KEY     the key's ID
#   APPLE_API_ISSUER  the issuer ID
#   APPLE_API_KEY_P8  the .p8 file's contents, or base64 of them
# The key goes to a private temporary file for notarytool, removed on exit.
# Nothing here prints it.
set -euo pipefail

target=${1:?usage: macos-notarize.sh APP|DMG}
target=${target%/}
: "${APPLE_API_KEY:?not set}" "${APPLE_API_ISSUER:?not set}" "${APPLE_API_KEY_P8:?not set}"

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

key="$work/AuthKey.p8"
(
  umask 077
  case "$APPLE_API_KEY_P8" in
    *"BEGIN PRIVATE KEY"*) printf '%s\n' "$APPLE_API_KEY_P8" > "$key" ;;
    *) printf '%s' "$APPLE_API_KEY_P8" | tr -d ' \r\n' | base64 --decode > "$key" ;;
  esac
)
grep -q "BEGIN PRIVATE KEY" "$key" || { echo "APPLE_API_KEY_P8 isn't a .p8 key"; exit 1; }
auth=(--key "$key" --key-id "$APPLE_API_KEY" --issuer "$APPLE_API_ISSUER")

case "$target" in
  *.app)
    upload="$work/$(basename "$target" .app).zip"
    ditto -c -k --keepParent "$target" "$upload"
    ;;
  *.dmg) upload=$target ;;
  *) echo "not an .app or .dmg: $target"; exit 2 ;;
esac

echo "Submitting $(basename "$target") for notarization (usually a few minutes)..."
xcrun notarytool submit "$upload" "${auth[@]}" --wait --timeout 1h --output-format json \
  > "$work/submit.json" || true
id=$(plutil -extract id raw "$work/submit.json" 2>/dev/null || true)
status=$(plutil -extract status raw "$work/submit.json" 2>/dev/null || true)
echo "Submission ${id:-?}: ${status:-no status}"
if [ "$status" != "Accepted" ]; then
  cat "$work/submit.json" || true
  if [ -n "$id" ]; then xcrun notarytool log "$id" "${auth[@]}" || true; fi
  exit 1
fi

# Right after Accepted, the ticket can take a moment to reach the CDN that
# stapler reads, so a first staple may fail with "Record not found".
for attempt in 1 2 3 4 5; do
  if xcrun stapler staple "$target"; then break; fi
  [ "$attempt" = 5 ] && exit 1
  echo "staple failed (attempt $attempt); retrying in $((attempt * 15))s"
  sleep $((attempt * 15))
done
xcrun stapler validate "$target"
