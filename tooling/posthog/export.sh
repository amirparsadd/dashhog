#!/usr/bin/env bash
# The source list is shared with git sparse-checkout. Restrict * to one path
# component and select only these paths, even when the reference holds more.
set -euo pipefail
cd "$(dirname "$0")/../.."
ref=.reference/posthog
out=${1:?expected --check or absolute export directory}
paths=()
while IFS= read -r path; do
    [[ "$path" == /* && "$path" != /ee/* ]]
    [[ "$path" != */ ]] || path+="**"
    paths+=(":(glob)${path#/}")
done < tooling/posthog/sparse.txt
# These two apps have separate workspaces. The browser only needs the mobile handoff protocol.
paths+=(":(exclude)products/desktop" ":(exclude)products/mobile/package.json" ":(exclude)products/mobile/tsconfig.json")
if [[ "$out" == --check ]]; then
    # Compare against a temporary Git index, without materializing another workspace.
    # No exclude rules here: an update must also protect untracked and ignored files.
    index_dir=$(mktemp -d "$PWD/build/web-index.XXXXXXXX")
    trap 'rm -rf "$index_dir"' EXIT
    web_git() {
        GIT_INDEX_FILE="$index_dir/index" git --git-dir="$PWD/$ref/.git" --work-tree="$PWD/web" \
            -c core.sparseCheckout=false -c core.fileMode=true "$@"
    }
    git -C "$ref" ls-files --stage -z -- "${paths[@]}" | web_git update-index -z --index-info
    web_git update-index --refresh
    web_git ls-files --others > "$index_dir/extra"
    if [[ -s "$index_dir/extra" ]]; then
        echo "Unexpected files in web/:" >&2
        head "$index_dir/extra" >&2
        exit 1
    fi
    cmp web/LICENSE tooling/posthog/LICENSE.posthog
    exit 0
fi
[[ "$out" == /* && ! -e "$out" ]]
git -C "$ref" ls-files -z -- "${paths[@]}" |
    git -C "$ref" checkout-index --prefix="$out/" --stdin -z
test ! -e "$out/ee"
cmp "$out/LICENSE" tooling/posthog/LICENSE.posthog
