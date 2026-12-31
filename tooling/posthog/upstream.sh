#!/bin/sh
# Use the same shallow checkout and revision as the backend reference checks.
set -eu
cd "$(dirname "$0")/../.."
ref=.reference/posthog
pin=$(cat verify/posthog.rev)
tool=tooling/posthog

valid_commit() {
    printf '%s\n' "$1" | grep -Eq '^[0-9a-f]{40}$' && test "${#1}" = 40
}

valid_commit "$pin" || { echo "Invalid verify/posthog.rev" >&2; exit 1; }
case "${1:-check}" in
    checkout|check) test "$#" -le 1 ;;
    update)
        test "$#" = 2 && valid_commit "$2" ||
            { echo "Usage: $0 update FULL_COMMIT_SHA" >&2; exit 1; }
        ;;
    *) echo "Usage: $0 [check | update FULL_COMMIT_SHA]" >&2; exit 1 ;;
esac
sh verify/reference.sh
test "$(git -C "$ref" remote get-url origin)" = https://github.com/PostHog/posthog.git ||
    { echo "Unexpected PostHog origin" >&2; exit 1; }

# Extend, never replace, the paths used by other reference consumers.
missing=$(git -C "$ref" sparse-checkout list | awk 'NR==FNR { seen[$0]=1; next } !seen[$0]' - "$tool/sparse.txt")
if test -n "$missing"; then
    printf '%s\n' "$missing" | git -C "$ref" sparse-checkout add --stdin
fi
mkdir -p build
"$tool/export.sh" --check
node "$tool/workspace.mjs" web
printf 'web/ matches PostHog %s\n' "$pin"

if test "${1:-check}" = update && test "$2" != "$pin"; then
    work=$(mktemp -d "$PWD/build/web-source.XXXXXXXX")
    trap 'rm -rf "$work"' EXIT
    git -C "$ref" fetch --no-tags --depth=1 --filter=blob:none origin "$2"
    test "$(git -C "$ref" rev-parse 'FETCH_HEAD^{commit}')" = "$2"
    # Stop on licensing changes so an upgrade cannot silently change notices.
    git -C "$ref" diff --exit-code "$pin" "$2" -- LICENSE ee/LICENSE ':(glob)**/LICENSE*' ':(glob)**/NOTICE*'
    git -C "$ref" checkout --detach "$2"
    if ! "$tool/export.sh" "$work/new" || ! node "$tool/workspace.mjs" "$work/new"; then
        git -C "$ref" checkout --detach "$pin"
        exit 1
    fi
    # The parity check above protects the entire tree, including untracked files.
    mv web "$work/previous"
    if ! mv "$work/new" web; then
        mv "$work/previous" web
        git -C "$ref" checkout --detach "$pin"
        exit 1
    fi
    printf '%s\n' "$2" > verify/posthog.rev
    sh verify/reference.sh
    printf 'Updated web/ and verify/posthog.rev to %s. Review and stage both.\n' "$2"
fi
