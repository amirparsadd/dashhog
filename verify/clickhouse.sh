#!/bin/sh
# Exercise one binary against disposable PostgreSQL and ClickHouse containers.
set -eu
cd "$(dirname "$0")/.."
workspace=$(mktemp -d)
container=
postgres=
pid=
cleanup() {
    if [ -n "$pid" ]; then kill "$pid" 2>/dev/null || :; wait "$pid" || :; fi
    if [ -n "$container" ]; then docker rm -fv "$container" >/dev/null || :; fi
    if [ -n "$postgres" ]; then docker rm -fv "$postgres" >/dev/null || :; fi
    rm -rf "$workspace"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
binary=${1:-}
if [ -z "$binary" ]; then
    compiler=${BLOOD:-blood}
    if [ "$compiler" = blood ] && [ -x .reference/toolchain/blood ]; then compiler="$PWD/.reference/toolchain/blood"; fi
    binary="$workspace/dashhog"
    (cd analytics && "$compiler" build -o "$binary")
fi
case "$binary" in /*) ;; *) binary="$PWD/$binary" ;; esac
test -x "$binary"

# Never import a local workspace or route a test capture to a configured broker.
unset DASHHOG_DATA DASHHOG_KAFKA_BROKERS DASHHOG_KAFKA_WORKER DASHHOG_KAFKA_TOPIC DASHHOG_REDIS_URL
export DASHHOG_CLICKHOUSE_HOST=127.0.0.1 DASHHOG_CLICKHOUSE_DATABASE=dashhog DASHHOG_CLICKHOUSE_USER=dashhog
export DASHHOG_BIND=127.0.0.1
DASHHOG_CLICKHOUSE_PASSWORD=$(openssl rand -hex 24)
POSTGRES_PASSWORD=$(openssl rand -hex 24)
export DASHHOG_CLICKHOUSE_PASSWORD
free_port() {
    node -e 'const s=require("net").createServer().listen(0,"127.0.0.1",()=>{console.log(s.address().port);s.close()})'
}
# Pin the port so the original connection URL stays valid after docker start.
pg_port=$(free_port)
postgres=$(POSTGRES_PASSWORD="$POSTGRES_PASSWORD" docker run -d -p "127.0.0.1:$pg_port:5432" -e POSTGRES_PASSWORD \
    -e POSTGRES_DB=dashhog -e POSTGRES_INITDB_ARGS=--auth-host=scram-sha-256 \
    -v "$PWD/deploy/helm/dashhog/files/init.sql:/docker-entrypoint-initdb.d/dashhog.sql:ro" postgres:17-alpine)
pg_url="postgres://dashhog:$POSTGRES_PASSWORD@127.0.0.1:$pg_port"
container=$(CLICKHOUSE_PASSWORD="$DASHHOG_CLICKHOUSE_PASSWORD" docker run -d -p 127.0.0.1::8123 \
    -e CLICKHOUSE_DB=dashhog -e CLICKHOUSE_USER=dashhog -e CLICKHOUSE_PASSWORD \
    clickhouse/clickhouse-server:26.3@sha256:ac601bc96f9863640dc0bef86ca4a3ad8cd2610ac6e56fecfcdddd20429c9a27)
DASHHOG_CLICKHOUSE_PORT=$(docker port "$container" 8123/tcp | cut -d: -f2)
export DASHHOG_CLICKHOUSE_PORT
wait_until() {
    attempts=0
    until "$@" >/dev/null 2>&1; do
        attempts=$((attempts + 1))
        if [ "$attempts" -ge 60 ]; then echo "Timed out waiting for $1" >&2; exit 1; fi
        sleep 1
    done
}
wait_postgres() {
    # The temporary server that runs init scripts only listens on a Unix socket.
    wait_until docker exec "$postgres" sh -c 'PGPASSWORD="$POSTGRES_PASSWORD" psql -w -h 127.0.0.1 -U dashhog -d dashhog -c "SELECT 1"'
}
wait_postgres
for db in stickiness v1 smoke outage; do
    docker exec "$postgres" createdb -U postgres -O dashhog "$db"
done
wait_until curl -fsS --max-time 2 "http://127.0.0.1:$DASHHOG_CLICKHOUSE_PORT/ping"
DASHHOG_POSTGRES_URL="$pg_url/dashhog" DASHHOG_TEST_STICKINESS_URL="$pg_url/stickiness" \
    DASHHOG_TEST_V1_URL="$pg_url/v1" node verify/restart.mjs "$binary"
DASHHOG_PORT=$(free_port)
export DASHHOG_PORT
DASHHOG_POSTGRES_URL="$pg_url/smoke" sh tooling/release/smoke.sh "$binary"

cd "$workspace"
export DASHHOG_POSTGRES_URL="$pg_url/outage"
DASHHOG_TOKEN="phc_$(openssl rand -hex 20)"
DASHHOG_ADMIN_TOKEN=$(openssl rand -hex 32)
export DASHHOG_TOKEN DASHHOG_ADMIN_TOKEN
base="http://127.0.0.1:$DASHHOG_PORT"
expect_refusal() {
    env "$@" "$binary" start >incorrect-auth.log 2>&1 &
    pid=$!
    attempts=0
    while kill -0 "$pid" 2>/dev/null; do
        attempts=$((attempts + 1))
        if [ "$attempts" -ge 100 ]; then echo "Server failed to reject invalid configuration" >&2; exit 1; fi
        sleep 0.1
    done
    if wait "$pid"; then exit 1; fi
    pid=
}
expect_refusal DASHHOG_POSTGRES_URL=
expect_refusal "DASHHOG_POSTGRES_URL=postgres://dashhog:wrong@127.0.0.1:$pg_port/outage"
expect_refusal DASHHOG_CLICKHOUSE_PASSWORD=wrong
echo 'PASS  Missing PostgreSQL URL and invalid PostgreSQL or ClickHouse credentials rejected'
"$binary" start &
pid=$!
status() {
    curl -sS --max-time 12 -o /dev/null -w '%{http_code}' "$@"
}
wait_until curl -fsS --max-time 2 "$base/_ready"
test "$(status "$base/api/users/@me/" -H "Authorization: Bearer $DASHHOG_ADMIN_TOKEN")" = 200
docker stop -t 10 "$postgres" >/dev/null
test "$(status "$base/_ready")" = 503
test "$(status "$base/_health")" = 200
test "$(status "$base/api/users/@me/" -H "Authorization: Bearer $DASHHOG_ADMIN_TOKEN")" = 503
docker start "$postgres" >/dev/null
wait_postgres
wait_until curl -fsS --max-time 2 "$base/_ready"
test "$(status "$base/api/users/@me/" -H "Authorization: Bearer $DASHHOG_ADMIN_TOKEN")" = 200
echo 'PASS  PostgreSQL outage and recovery without restarting the server'
docker stop -t 10 "$container" >/dev/null
test "$(status "$base/_ready")" = 503
test "$(status "$base/_health")" = 200
payload=$(printf '{"api_key":"%s","event":"offline","distinct_id":"tester"}' "$DASHHOG_TOKEN")
test "$(status "$base/capture/" -H "Content-Type: application/json" --data "$payload")" = 503
test "$(status "$base/api/users/@me/" -H "Authorization: Bearer $DASHHOG_ADMIN_TOKEN")" = 503
test ! -e build/events.ndjson
test ! -e build/events.ndjson.workspace.json
echo 'PASS  ClickHouse unavailable, no false acknowledgment or local fallback'
