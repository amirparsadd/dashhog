#!/bin/sh
set -eu
cd "$(dirname "$0")/../.."
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
export DASHHOG_REPO=example/dashhog DASHHOG_INSTALL_DIR="$work/installed binary" FIXTURES="$work"
export PATH="$work:$PATH"
cat > "$work/curl" <<'STUB'
#!/bin/sh
set -eu
while [ "$1" != -o ]; do shift; done
case "$3" in
    https://github.com/example/dashhog/releases/latest/download/*|https://github.com/example/dashhog/releases/download/v1.2.3/*) ;;
    *) exit 1 ;;
esac
cp "$FIXTURES/${3##*/}" "$2"
STUB
chmod +x "$work/curl"
cp build/release/dashhog-* "$work/"
(cd "$work" && shasum -a 256 dashhog-* > SHA256SUMS)
sh install.sh
sh install.sh v1.2.3
installed="$DASHHOG_INSTALL_DIR/dashhog"
test -x "$installed"
cp "$installed" "$work/good"
printf '%s\n' '{"trends":[],"stickiness":[],"today":"2026-01-08"}' | "$installed" | grep -q '"total":0'
if sh install.sh '../invalid'; then exit 1; fi
for file in "$work"/dashhog-*; do printf 'bad' > "$file"; done
if sh install.sh; then exit 1; fi
cmp "$work/good" "$installed"
: > "$work/SHA256SUMS"
if sh install.sh; then exit 1; fi
cmp "$work/good" "$installed"
