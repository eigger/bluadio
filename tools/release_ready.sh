#!/bin/sh
# Stop unless this published release still needs its files. Users may already have
# downloaded a complete one, so a rerun must never replace it.
set -eu
tag=$1
fail() {
    echo "::error::$1" >&2
    exit 1
}
state=$(gh release view "$tag" --json isDraft,isPrerelease,assets \
    --jq '"\(.isDraft) \(.isPrerelease) \(.assets | length)"') ||
    fail "Publish a release for $tag first."
case $tag in
    *b*) complete=3 ;;
    *) complete=5 ;;
esac
count=${state##* }
case $state in
    true*) fail "$tag is still a draft. Publish it first." ;;
    'false false 0') ;;
    'false false '*) fail "$tag has already been distributed." ;;
esac
[ "$count" -lt "$complete" ] ||
    fail "$tag already has its files. If it is stable but still a pre-release, edit it on GitHub and set it as the latest release."
