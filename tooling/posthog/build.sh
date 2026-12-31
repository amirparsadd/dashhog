#!/usr/bin/env bash
# Build the checked-in PostHog workspace without writing generated files into it.
set -euo pipefail
cd "$(dirname "$0")/../.."
tool=tooling/posthog
cmp web/LICENSE "$tool/LICENSE.posthog"
test ! -e web/ee
node "$tool/workspace.mjs" web
mkdir -p build
work=$(mktemp -d "$PWD/build/posthog-build.XXXXXXXX")
trap 'rm -rf "$work"' EXIT
export CI=1 TURBO_TELEMETRY_DISABLED=1 HUSKY=0 GIT_CEILING_DIRECTORIES="$work"
uv venv --quiet --python '>=3.12' "$work/venv"
uv pip install --python "$work/venv/bin/python" --require-hashes -r "$tool/requirements.txt"

mkdir "$work/src"
tar -C web --exclude=node_modules --exclude=.turbo --exclude=.cache --exclude=frontend/dist -cf - . |
    tar -C "$work/src" -xf -
(
    cd "$work/src"
    node -e 'if (process.versions.node.split(".")[0] !== "26") throw Error("Use Node 26 (see .nvmrc)")'
    test "pnpm@$(pnpm --version)" = "$(node -p "require('./package.json').packageManager")"
    pnpm --filter=@posthog/frontend... --filter=@posthog/root install --frozen-lockfile --prefer-offline --fetch-timeout=300000
    bin/turbo --filter=@posthog/frontend build
)
"$work/venv/bin/python" "$tool/package.py" "$work/src" "$work/web"
if test -e build/frontend; then
    test -f build/frontend/POSTHOG_REVISION ||
        { echo "Refusing to overwrite an unrelated build/frontend" >&2; exit 1; }
    mv build/frontend "$work/previous"
fi
mv "$work/web" build/frontend
printf 'Web assets ready at %s/build/frontend\n' "$PWD"
