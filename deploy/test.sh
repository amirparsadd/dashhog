#!/bin/sh
# Default checks use only the local Compose and Helm clients.
set -eu
cd "$(dirname "$0")/.."
project=dashhog-test-$(openssl rand -hex 6)
export DASHHOG_TOKEN="phc_$(openssl rand -hex 24)"
export DASHHOG_ADMIN_TOKEN="$(openssl rand -hex 32)"
export DASHHOG_CLICKHOUSE_PASSWORD="$(openssl rand -hex 32)"
export DASHHOG_POSTGRES_PASSWORD="$(openssl rand -hex 32)"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
# An installation needs only the downloaded YAML files, with no source checkout.
cp compose.yaml deploy/redis.yaml deploy/kafka.yaml "$tmp/"

export DASHHOG_PORT="${DASHHOG_TEST_PORT:-18080}"
compose() {
  docker compose --env-file /dev/null -p "$project" -f "$tmp/compose.yaml" "$@"
}
for key in DASHHOG_TOKEN DASHHOG_ADMIN_TOKEN DASHHOG_CLICKHOUSE_PASSWORD DASHHOG_POSTGRES_PASSWORD; do
  if (unset "$key"; compose config --quiet 2>/dev/null); then
    echo "Missing $key was accepted" >&2
    exit 1
  fi
done
check_images() {
  compose "$@" config --format json | python3 -c '
import json,sys
from pathlib import Path
config = json.load(sys.stdin)
services = config["services"]
for name, service in services.items():
    assert "build" not in service and service["image"], name
    assert all(v["type"] != "bind" for v in service.get("volumes", [])), name
assert config["configs"]["postgres-init"]["content"] == Path("deploy/helm/dashhog/files/init.sql").read_text()
assert services["dashhog"]["image"] == sys.argv[1]
if "kafka-worker" in services:
    worker = services["kafka-worker"]
    assert worker["image"] == sys.argv[1]
    assert worker["healthcheck"]["disable"] and not worker.get("ports")
    assert worker["environment"]["DASHHOG_KAFKA_WORKER"] == "1"
    for key, value in services["dashhog"]["environment"].items():
        assert worker["environment"][key] == value, key
' "$expected"
}
(
  check_profiles() {
    expected=$1
    check_images
    check_images -f "$tmp/redis.yaml"
    check_images -f "$tmp/kafka.yaml"
    check_images -f "$tmp/redis.yaml" -f "$tmp/kafka.yaml"
  }
  unset DASHHOG_IMAGE
  check_profiles ghcr.io/amirparsadd/dashhog:main
  export DASHHOG_IMAGE=ghcr.io/example/project:v1.2.3
  check_profiles "$DASHHOG_IMAGE"
)
chart=deploy/helm/dashhog
helm lint --strict "$chart"
helm package "$chart" --destination "$tmp" --version 1.2.3 --app-version v1.2.3
helm template example "$tmp/dashhog-1.2.3.tgz" --set existingSecret=test-secret \
  --set image.repository=ghcr.io/example/project --set storageClass=test-storage > "$tmp/rendered.yaml"
grep -q 'ghcr.io/example/project:v1.2.3' "$tmp/rendered.yaml"
test "$(grep -c 'kind: StatefulSet' "$tmp/rendered.yaml")" -eq 2
test "$(grep -c 'storageClassName: "test-storage"' "$tmp/rendered.yaml")" -eq 2
test "$(grep -c 'name: "test-secret"' "$tmp/rendered.yaml")" -eq 6
if command -v kubeconform >/dev/null 2>&1; then
  kubeconform -strict -summary -kubernetes-version 1.34.0 "$tmp/rendered.yaml"
fi
helm template example "$chart" --set kafka.brokers=kafka:9092 --set redis.enabled=true --set postgres.external=true > "$tmp/scaled.yaml"
test "$(grep -c 'kind: Deployment' "$tmp/scaled.yaml")" -eq 2
test "$(grep -Fc 'image: "ghcr.io/amirparsadd/dashhog:main"' "$tmp/scaled.yaml")" -eq 4
test "$(grep -c 'name: DASHHOG_KAFKA_WORKER' "$tmp/scaled.yaml")" -eq 1
test "$(grep -c 'name: DASHHOG_REDIS_URL' "$tmp/scaled.yaml")" -eq 2
test "$(grep -c 'name: DASHHOG_POSTGRES_URL' "$tmp/scaled.yaml")" -eq 2
test "$(grep -c 'path: /_ready' "$tmp/scaled.yaml")" -eq 1
case "${1:-}" in
  "") exit 0 ;;
  --live) ;;
  *) echo "Usage: $0 [--live]" >&2; exit 2 ;;
esac

# Only this random project and its disposable test volumes are removed.
cleanup() {
  compose down -v
  rm -rf "$tmp"
}
trap cleanup EXIT
compose up -d --wait --wait-timeout 180
url=http://127.0.0.1:$DASHHOG_PORT
request() {
  curl --noproxy '*' --max-time 12 -sS -H 'Content-Type: application/json' "$@"
}
capture() {
  request -o "$tmp/response" -w '%{http_code}' "$url/capture/" -d \
    "{\"api_key\":\"$DASHHOG_TOKEN\",\"event\":\"smoke\",\"distinct_id\":\"test\"}"
}
query() {
  request -f "$url/api/projects/1/query/TrendsQuery/" \
    -H "Authorization: Bearer $DASHHOG_ADMIN_TOKEN" \
    -d '{"query":{"kind":"TrendsQuery","series":[{"kind":"EventsNode","event":"smoke"}],"interval":"day","dateRange":{"date_from":"-1d"}}}' \
    | python3 -c 'import json,sys; assert json.load(sys.stdin)["results"][0]["count"] == 1'
}
# The anonymous page defers workspace data. PostHog retries with an inline
# page after the private context fails, triggering the browser's login prompt.
request -f "$url/" > "$tmp/shell"
grep -q POSTHOG_APP_CONTEXT_REQUEST "$tmp/shell"
if grep -F -e "$DASHHOG_TOKEN" -e "$DASHHOG_ADMIN_TOKEN" -e __DASHHOG_APP_CONTEXT__ "$tmp/shell" >/dev/null; then exit 1; fi
request -f "$url/static/index.js" -o "$tmp/entry"
test -s "$tmp/entry"
for endpoint in /_app_context /project/1/_app_context /api/users/@me/ /api/app-context.js; do
  test "$(request -o /dev/null -w '%{http_code}' "$url$endpoint")" = 401
done
test "$(request -D "$tmp/challenge" -o /dev/null -w '%{http_code}' "$url/?deferred_app_context=0")" = 401
grep -iq '^WWW-Authenticate: Basic ' "$tmp/challenge"
request -fu "admin:$DASHHOG_ADMIN_TOKEN" "$url/?deferred_app_context=0" > "$tmp/private"
grep -q current_user "$tmp/private"
if grep -F -e "$DASHHOG_ADMIN_TOKEN" -e __DASHHOG_APP_CONTEXT__ "$tmp/private" >/dev/null; then exit 1; fi
test "$(request -u "admin:$DASHHOG_ADMIN_TOKEN" -d '{}' -o /dev/null -w '%{http_code}' "$url/api/projects/1/query/")" = 403
test "$(request -u "admin:$DASHHOG_ADMIN_TOKEN" -H "Origin: http://localhost:$DASHHOG_PORT" -d '{}' -o /dev/null -w '%{http_code}' "$url/api/projects/1/query/")" = 403
test "$(request -u "admin:$DASHHOG_ADMIN_TOKEN" -H "Origin: $url" -d '{}' -o /dev/null -w '%{http_code}' "$url/api/projects/1/query/")" = 400
echo "Dashboard shell, static assets, private context and browser authentication passed."
test "$(request -o /dev/null -w '%{http_code}' "$url/api/users/@me/" -H "Authorization: Bearer $DASHHOG_TOKEN")" = 401
test "$(capture)" = 200
query
compose stop clickhouse
request -f "$url/_health"
test "$(request -o /dev/null -w '%{http_code}' "$url/_ready")" = 503
test "$(capture)" = 503
compose down
compose up -d --wait --wait-timeout 180
query
echo "Compose authentication, outage and persistence checks passed."
