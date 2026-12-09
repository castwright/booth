#!/usr/bin/env bash
# Put the castwright engine's macOS bundle inside the booth app, before it's signed.
#
#   scripts/fetch-macos-engine.sh "build/.../Castwright Booth.app"
#
# Takes the latest engine release (vX.Y.Z) of castwright/castwright, or ENGINE_TAG, and looks
# for its full macOS bundle, castwright-engine-<ver>-macos-universal.tar.gz. The bundle is
# checked against the release's SHA256SUMS and unpacked into
# Contents/Resources/engine/, where the booth looks for it (castwright_booth.local_engine).
#
# Until the engine has a macOS media plane, releases carry only a control-API-only tarball
# (…-macos-universal-control-only.tar.gz, castwright/castwright#347). That one isn't bundled:
# the app ships without an engine and asks for an address, as before. REQUIRE_ENGINE=1 makes a
# missing bundle an error instead. Needs gh (GH_TOKEN), shasum, tar and lipo.
set -euo pipefail

app=${1:?usage: fetch-macos-engine.sh APP}
repo=${ENGINE_REPO:-castwright/castwright}
[[ -d "$app/Contents" ]] || { echo "$app isn't an app bundle"; exit 1; }

tag=${ENGINE_TAG:-$(gh release list -R "$repo" --exclude-drafts --exclude-pre-releases --limit 50 \
  --json tagName --jq '[.[] | select(.tagName | test("^v[0-9]"))][0].tagName // empty')}
[[ -n "$tag" ]] || { echo "no engine release in $repo"; exit 1; }

asset=$(gh release view "$tag" -R "$repo" --json assets \
  --jq '[.assets[].name | select(test("^castwright-engine-[0-9][^/]*-macos-universal\\.tar\\.gz$"))][0] // empty')
if [[ -z "$asset" ]]; then
  msg="$repo $tag has no full macOS engine bundle (control-API-only so far, castwright/castwright#347); the app ships without one"
  if [[ "${REQUIRE_ENGINE:-}" == 1 ]]; then echo "$msg"; exit 1; fi
  if [[ -n "${GITHUB_ACTIONS:-}" ]]; then echo "::notice::$msg"; else echo "$msg"; fi
  exit 0
fi

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
gh release download "$tag" -R "$repo" --pattern "$asset" --pattern SHA256SUMS --dir "$work"
line=$(awk -v f="$asset" '$2 == f || $2 == "*" f' "$work/SHA256SUMS")
[[ -n "$line" ]] || { echo "SHA256SUMS in $tag doesn't list $asset"; exit 1; }
(cd "$work" && printf '%s\n' "$line" | shasum -a 256 --check)

mkdir "$work/x"
tar -xzf "$work/$asset" -C "$work/x"
top="$work/x/${asset%.tar.gz}"
[[ -d "$top" ]] || { echo "$asset doesn't unpack to ${asset%.tar.gz}/"; ls "$work/x"; exit 1; }
engine="$top/castwright-engine"
[[ -f "$engine" && -x "$engine" ]] || { echo "$asset has no castwright-engine"; exit 1; }
for arch in arm64 x86_64; do lipo "$engine" -verify_arch "$arch"; done
# Releases before the rename called the control-API-only tarball by this name too. A bundle
# with the media plane links GStreamer; one without isn't worth shipping in the app.
if ! otool -L "$engine" | grep -qi gstreamer; then
  msg="$asset ($tag) has no media plane (no GStreamer); the app ships without an engine"
  if [[ "${REQUIRE_ENGINE:-}" == 1 ]]; then echo "$msg"; exit 1; fi
  if [[ -n "${GITHUB_ACTIONS:-}" ]]; then echo "::notice::$msg"; else echo "$msg"; fi
  exit 0
fi

dest="$app/Contents/Resources/engine"
rm -rf "$dest"
mkdir -p "$dest"
# ditto keeps symlinks, modes and framework layouts as they are.
ditto "$top" "$dest"
printf '%s\n' "$tag" > "$dest/RELEASE"
echo "Bundled $asset ($tag) at $dest"
du -sh "$dest"
