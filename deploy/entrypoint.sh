#!/bin/sh
set -eu

# Compose and the bundled Helm database share a raw password. Encode every
# byte so URI delimiters, percent signs and UTF-8 round-trip exactly.
if [ -z "${DASHHOG_POSTGRES_URL:-}" ] && [ -n "${DASHHOG_POSTGRES_PASSWORD:-}" ]; then
  encoded=$(printf '%s' "$DASHHOG_POSTGRES_PASSWORD" | od -An -v -tx1 | tr -d ' \n' | sed 's/../%&/g')
  export DASHHOG_POSTGRES_URL="postgres://dashhog:$encoded@${DASHHOG_POSTGRES_HOST:-postgres}:5432/dashhog?sslmode=disable"
fi
unset DASHHOG_POSTGRES_PASSWORD
exec /usr/local/bin/dashhog "$@"
