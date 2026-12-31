#!/bin/sh
# Only use disposable databases. Startup migrates PostgreSQL and capture writes ClickHouse.
set -eu
binary=${1:?expected path to DashHog}
case "$binary" in /*) ;; *) binary="$PWD/$binary" ;; esac
: "${DASHHOG_POSTGRES_URL:?set a dedicated test PostgreSQL URL}"
: "${DASHHOG_CLICKHOUSE_PASSWORD:?set a test ClickHouse password}"
work=$(mktemp -d)
pid=
stop_server() {
    if [ -n "$pid" ]; then
        kill "$pid" 2>/dev/null || :
        wait "$pid" || :
        pid=
    fi
}
trap 'stop_server; rm -rf "$work"' EXIT
trap 'exit 1' HUP INT TERM
cd "$work"
unset DASHHOG_DATA DASHHOG_KAFKA_BROKERS DASHHOG_KAFKA_WORKER DASHHOG_KAFKA_TOPIC DASHHOG_REDIS_URL
export DASHHOG_BIND=127.0.0.1
export DASHHOG_PORT=${DASHHOG_PORT:-18544}
DASHHOG_ADMIN_TOKEN=$(openssl rand -hex 32)
export DASHHOG_TOKEN=phc_release_smoke DASHHOG_ADMIN_TOKEN
event="release_test_$(openssl rand -hex 12)"
base=http://127.0.0.1:$DASHHOG_PORT
start_server() {
    "$binary" start &
    pid=$!
    attempts=0
    until curl -fsS --max-time 3 "$base/_ready" >/dev/null 2>&1; do
        kill -0 "$pid"
        attempts=$((attempts + 1))
        [ "$attempts" -lt 30 ] || exit 1
        sleep 1
    done
    kill -0 "$pid"
}
identity() {
    curl -fsS --max-time 10 "$base/api/users/@me/" -H "Authorization: Bearer $DASHHOG_ADMIN_TOKEN" |
        python3 -c 'import json,sys,uuid; me=json.load(sys.stdin); print(*(uuid.UUID(v) for v in (me["uuid"],me["team"]["uuid"],me["organization"]["id"])))'
}
start_server
before=$(identity)
curl -fsS --max-time 15 "$base/capture/" -H 'Content-Type: application/json' \
    -d '{"api_key":"phc_release_smoke","distinct_id":"release","event":"'"$event"'","properties":{}}'
stop_server
start_server
test "$(identity)" = "$before"
query=/api/projects/1/query/TrendsQuery/
test "$(curl -sS --max-time 15 -o /dev/null -w '%{http_code}' -X POST "$base$query" -d '{}')" = 401
curl -fsS --max-time 15 "$base$query" -H "Authorization: Bearer $DASHHOG_ADMIN_TOKEN" \
    -H 'Content-Type: application/json' \
    -d '{"query":{"kind":"TrendsQuery","series":[{"kind":"EventsNode","event":"'"$event"'"}],"interval":"day","dateRange":{"date_from":"-1d"}}}' \
    | python3 -c 'import json, sys; sys.exit(0 if json.load(sys.stdin)["results"][0]["count"] == 1 else 1)'
echo 'PASS  Release binary preserves PostgreSQL identity and ClickHouse event after restart'
