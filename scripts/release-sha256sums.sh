#!/usr/bin/env bash
# Write SHA256SUMS for a release's installers, next to them.
#
#   scripts/release-sha256sums.sh dist
#
# Hashes every .deb and .dmg in the folder, one "<hash>  <file name>" line each
# (the format `sha256sum -c` reads), sorted by name. release-assets.yml uploads
# the file with the installers, the way burnwright does (castwright#176).
set -euo pipefail

dir=${1:?usage: release-sha256sums.sh DIR}
cd "$dir"

shopt -s nullglob
files=(*.deb *.dmg)
if [ ${#files[@]} -eq 0 ]; then
  echo "no installers in $dir" >&2
  exit 1
fi

if command -v sha256sum > /dev/null; then
  hash=(sha256sum --)
else
  hash=(shasum -a 256 --) # macOS
fi

printf '%s\n' "${files[@]}" | LC_ALL=C sort | while IFS= read -r f; do
  "${hash[@]}" "$f"
done > SHA256SUMS
cat SHA256SUMS
