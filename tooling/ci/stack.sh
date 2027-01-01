#!/usr/bin/env bash
# The runner starts and kills native processes to test outages and recovery.
set -euo pipefail
# Leave room for the native runner's 13 GiB startup check on hosted VMs.
if [[ ${RUNNER_ENVIRONMENT:-} == github-hosted ]] && (( $(df -Pk . | awk 'END {print $4}') < 18 * 1024 * 1024 )); then
    sudo rm -rf /usr/local/lib/android/sdk
fi
root=$PWD
mkdir -p build
cd "$RUNNER_TEMP"
image=clickhouse/clickhouse-server:26.3@sha256:ac601bc96f9863640dc0bef86ca4a3ad8cd2610ac6e56fecfcdddd20429c9a27
container=$(docker create "$image")
trap 'docker rm -v "$container" >/dev/null' EXIT
docker cp -L "$container:/usr/bin/clickhouse" ./clickhouse
export CLICKHOUSE="$PWD/clickhouse"

curl -fsSL --retry 4 https://download.redis.io/releases/redis-7.2.7.tar.gz -o redis.tar.gz
echo '72c081e3b8cfae7144273d26d76736f08319000af46c01515cad5d29765cead5  redis.tar.gz' | sha256sum -c -
tar -xzf redis.tar.gz
make -C redis-7.2.7/src -j2 MALLOC=libc redis-server redis-cli
export REDIS_SERVER="$PWD/redis-7.2.7/src/redis-server"

curl -fsSL --retry 4 https://archive.apache.org/dist/kafka/3.9.1/kafka_2.13-3.9.1.tgz -o kafka.tgz
echo '1ea204ba73411737a275429ca976d440f007ff0957b90b19be41dc5a4bae52617267769be9f0b5791714d0b3c4c760605bd426faea39edd90763585523fa2cfe  kafka.tgz' | sha512sum -c -
tar -xzf kafka.tgz
export KAFKA_SERVER_START="$PWD/kafka_2.13-3.9.1/bin/kafka-server-start.sh"

cd "$root"
(cd analytics && blood build -o ../build/dashhog)
for profile in base redis kafka scaled; do
    echo "::group::Stack $profile"
    python3 verify/stack.py --binary build/dashhog --profile "$profile"
    echo "::endgroup::"
done
python3 verify/annotations.py build/dashhog
python3 verify/actions.py build/dashhog
python3 verify/session_replay.py build/dashhog
python3 verify/error_tracking.py build/dashhog
python3 verify/logs.py build/dashhog
python3 verify/web_analytics.py build/dashhog
python3 verify/alerts.py build/dashhog
python3 verify/event_definitions.py build/dashhog --kafka --redis
python3 verify/property_definitions.py build/dashhog
python3 verify/tag_definitions.py build/dashhog
