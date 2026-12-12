#!/usr/bin/env bash
# Refresh the owner's stable download using the existing local debug signer.
set -euo pipefail

output_dir=${1:?Usage: android/build-p115-test.sh OUTPUT_DIRECTORY}
: "${ANDROID_HOME:?Set ANDROID_HOME to the Android SDK directory}"
: "${ANDROID_USER_HOME:?Set ANDROID_USER_HOME to the directory containing the existing debug.keystore}"
[[ -s "$ANDROID_USER_HOME/debug.keystore" ]] || {
  echo 'The existing test signing key is required for an in-place update.' >&2
  exit 1
}

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
apksigner="$ANDROID_HOME/build-tools/36.0.0/apksigner"
artifact="$script_dir/app/build/outputs/apk/debug/app-debug.apk"

"${LOTNEXO_GRADLE:-gradle}" -p "$script_dir" \
  -PvintageOrigin=https://lotnexo-p115-acceptance.onrender.com \
  -PvintageStartPath=/ :app:lintDebug :app:assembleDebug

mkdir -p "$output_dir"
final="$output_dir/LOTNEXO-P115-debug.apk"
cert() {
  "$apksigner" verify --min-sdk-version 26 --print-certs "$1" |
    sed -n 's/^Signer #1 certificate SHA-256 digest: //p'
}
new_cert=$(cert "$artifact")
[[ -n "$new_cert" ]]
if [[ -f "$final" && "$(cert "$final")" != "$new_cert" ]]; then
  echo 'Signing certificate differs. The previous owner download was preserved.' >&2
  exit 1
fi
temporary=$(mktemp "$output_dir/.lotnexo-apk.XXXXXX")
trap 'rm -f -- "$temporary"' EXIT
install -m 0644 "$artifact" "$temporary"
mv -f -- "$temporary" "$final"
sha256sum "$final"
