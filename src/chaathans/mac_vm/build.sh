#!/bin/sh
# Run on a build Mac. End users get the signed universal executable.
set -eu
source_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
output=${1:-"$source_dir/chaathans-vm"}
/usr/bin/xcrun clang -O2 -Wall -Werror -fobjc-arc -fblocks -arch arm64 -arch x86_64 \
    -mmacosx-version-min=13.0 -framework Foundation -framework Virtualization \
    "$source_dir/runner.m" -o "$output"
/usr/bin/codesign --force --sign "${CHAATHANS_MAC_SIGN_IDENTITY:--}" --identifier io.chaathans.review-vm \
    --options runtime --entitlements "$source_dir/entitlements.plist" "$output"
