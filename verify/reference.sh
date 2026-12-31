#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
pin=$(cat verify/posthog.rev)
dir=.reference/posthog
if [ ! -e "$dir" ]; then
    mkdir -p .reference
    git init -q "$dir"
    git -C "$dir" remote add origin https://github.com/PostHog/posthog.git
    git -C "$dir" config remote.origin.promisor true
    git -C "$dir" config remote.origin.partialclonefilter blob:none
    git -C "$dir" fetch --no-tags --depth=1 --filter=blob:none origin "$pin"
    git -C "$dir" sparse-checkout set --no-cone --stdin < verify/sparse.txt
    git -C "$dir" checkout -q --detach FETCH_HEAD
fi
test -d "$dir/.git" && test "$(git -C "$dir" rev-parse HEAD)" = "$pin" &&
    test "$(git -C "$dir" rev-parse --is-shallow-repository)" = true &&
    test -z "$(git -C "$dir" status --porcelain --untracked-files=all)" ||
    { echo "Expected a clean, shallow PostHog checkout at $pin in $dir" >&2; exit 1; }
