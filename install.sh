#!/bin/sh
# Install a native DashHog release. Run from a checkout or set DASHHOG_REPO.
set -eu

fail() { printf '%s\n' "$*" >&2; exit 1; }

install_dashhog() {
    [ "$#" -le 1 ] || fail "Usage: sh install.sh [vX.Y.Z]"
    version=${1:-latest}
    if [ "$version" != latest ]; then
        case "$version" in *[!0-9.v]*) fail "Invalid release tag";; esac
        printf '%s\n' "$version" | grep -Eq '^v[0-9]+\.[0-9]+\.[0-9]+$' || fail "Expected vX.Y.Z"
    fi
    repo=${DASHHOG_REPO:-}
    if [ -z "$repo" ]; then
        origin=$(git remote get-url origin 2>/dev/null || :)
        case "$origin" in
            https://github.com/*) repo=${origin#https://github.com/} ;;
            git@github.com:*) repo=${origin#git@github.com:} ;;
            *) fail "Set DASHHOG_REPO=owner/repository" ;;
        esac
        repo=${repo%.git}
    fi
    case "$repo" in *[!a-zA-Z0-9_./-]*) fail "Invalid GitHub repository";; esac
    printf '%s\n' "$repo" | grep -Eq '^[A-Za-z0-9_-]+/[A-Za-z0-9_-][A-Za-z0-9_.-]*$' || fail "Invalid GitHub repository"
    case "$(uname -s)-$(uname -m)" in
        Linux-x86_64) platform=linux-x86_64 ;;
        Linux-aarch64|Linux-arm64) platform=linux-arm64 ;;
        Darwin-arm64) platform=macos-arm64 ;;
        *) fail "Unsupported platform. Build DashHog from source." ;;
    esac
    asset=dashhog-$platform
    base=https://github.com/$repo/releases
    if [ "$version" = latest ]; then base=$base/latest/download; else base=$base/download/$version; fi
    dest=${DASHHOG_INSTALL_DIR:-"$HOME/.local/bin"}
    case "$dest" in /*) ;; *) fail "Use an absolute installation directory";; esac
    mkdir -p "$dest"
    [ ! -d "$dest/dashhog" ] || fail "Destination is a directory"
    tmp=$(mktemp -d "$dest/.dashhog.XXXXXXXX")
    trap 'rm -rf "$tmp"' EXIT
    trap 'exit 1' HUP INT TERM
    for file in SHA256SUMS "$asset"; do
        curl -q --proto '=https' --proto-redir '=https' -fsSL --retry 3 --connect-timeout 15 --max-time 300 -o "$tmp/$file" "$base/$file"
    done
    expected=$(awk -v name="$asset" 'NF == 2 && $2 == name {print $1}' "$tmp/SHA256SUMS")
    [ "${#expected}" = 64 ] || fail "Missing or ambiguous checksum for $asset"
    if command -v sha256sum >/dev/null; then
        actual=$(sha256sum < "$tmp/$asset")
    else
        actual=$(shasum -a 256 < "$tmp/$asset")
    fi
    [ "${actual%% *}" = "$expected" ] || fail "Checksum mismatch for $asset"
    chmod 755 "$tmp/$asset"
    mv -f "$tmp/$asset" "$dest/dashhog"
    printf 'Installed %s/dashhog\n' "$dest"
}
install_dashhog "$@"
