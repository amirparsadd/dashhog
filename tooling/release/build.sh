#!/bin/sh
set -eu
cd "$(dirname "$0")/../.."
case "$(uname -s)-$(uname -m)" in
    Linux-x86_64) platform=linux-x86_64 ;;
    Linux-aarch64|Linux-arm64) platform=linux-arm64 ;;
    Darwin-arm64) platform=macos-arm64 ;;
    *) exit 1 ;;
esac
mkdir -p build/release
output="$PWD/build/release/dashhog-$platform"
(cd analytics && blood test && BLOOD_CPU=generic blood build -o "$output")
printf '%s\n' '{"trends":[],"stickiness":[],"today":"2026-01-08"}' | "$output" | grep -q '"total":0'
