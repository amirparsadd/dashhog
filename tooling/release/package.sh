#!/bin/sh
# Package the three native jobs and the deployment chart into one release.
set -eu
cd "$(dirname "$0")/../.."
version=${1:?expected vX.Y.Z or dev}
if [ "$version" = dev ]; then
    version=v0.0.0-dev
else
    printf '%s\n' "$version" | grep -Eq '^v[0-9]+\.[0-9]+\.[0-9]+$' || exit 1
fi
: "${GITHUB_REPOSITORY:?expected owner/repo}"
printf '%s\n' "$GITHUB_REPOSITORY" | grep -Eq '^[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+$' || exit 1
for platform in linux-x86_64 linux-arm64 macos-arm64; do
    test -s "dist/dashhog-$platform" || { echo "Missing $platform" >&2; exit 1; }
done
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cp -R deploy/helm/dashhog "$tmp/"
image=ghcr.io/$(printf '%s' "$GITHUB_REPOSITORY" | tr '[:upper:]' '[:lower:]')
sed "s|^  repository: ghcr.io/amirparsadd/dashhog$|  repository: $image|" deploy/helm/dashhog/values.yaml > "$tmp/dashhog/values.yaml"
helm lint "$tmp/dashhog"
helm template smoke "$tmp/dashhog" --set-string image.tag="$version" > "$tmp/rendered.yaml"
grep -Fq "image: \"$image:$version\"" "$tmp/rendered.yaml"
helm package "$tmp/dashhog" --version "${version#v}" --app-version "$version" --destination dist
sed "s|repo=\${DASHHOG_REPO:-}|repo=\${DASHHOG_REPO:-$GITHUB_REPOSITORY}|" install.sh > dist/install.sh
grep -Fq "repo=\${DASHHOG_REPO:-$GITHUB_REPOSITORY}" dist/install.sh
# Standalone downloads follow the publishing repository, including forks.
for file in compose.yaml deploy/kafka.yaml deploy/redis.yaml; do
    sed "s|ghcr.io/amirparsadd/dashhog:main|$image:$version|g" "$file" > "dist/${file##*/}"
done
for file in dist/compose.yaml dist/kafka.yaml; do
    grep -Fq "\${DASHHOG_IMAGE:-$image:$version}" "$file"
done
cp verify/posthog.rev tooling/posthog/LICENSE.posthog dist/
cd dist
shasum -a 256 dashhog-* compose.yaml kafka.yaml redis.yaml install.sh posthog.rev LICENSE.posthog > SHA256SUMS
shasum -a 256 -c SHA256SUMS
