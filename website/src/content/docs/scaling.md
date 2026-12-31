---
title: Scaling and recovery
description: Measure the bottleneck, add or remove Redis and Kafka, and restore PostgreSQL and ClickHouse together.
---

Start with one DashHog instance, PostgreSQL for transactional data and ClickHouse for events. Redis and Kafka solve different problems. Add one at a time so you can measure the effect.

## Find the bottleneck

1. Record the event rate, capture errors, time from capture to a visible event, and query latency during a busy hour. Save the current configuration and image version.
2. Run the same [export query](../events/) repeatedly. Compare the first response with later ones. Also try a longer date range to see if the slowdown tracks the amount of data.
3. Choose a change below. Repeat the workload and compare p95 latency, errors and resource usage before keeping it.

| Symptom | First action |
| --- | --- |
| The same reports run frequently | Try [Redis](#redis) and check cache hits. |
| Bursts of events overwhelm direct ingestion | Try [Kafka](#kafka) and measure how quickly the backlog clears. |
| Even the first run of a report is slow | Inspect ClickHouse reads, CPU and disk latency, plus DashHog memory. |
| Workspace updates are slow | Check PostgreSQL locks, active connections and disk latency. |
| A volume is filling up | Measure growth and expand storage before merges or backups exhaust free space. |

## Before changing services

Use the same deployment files, image and credentials as your [Compose](../docker/), [Helm](../kubernetes/) or [native](../install/) installation. Pause senders while changing the ingestion path. For Helm, the examples use the existing `analytics` release in the `dashhog` namespace. Record the current revision with `helm history analytics -n dashhog`. Restart your port forward after the backend pod changes.

With Compose, save the optional files as `deploy/redis.yaml` and `deploy/kafka.yaml` from the same release as `compose.yaml`. Include **every** optional file you want to keep on each `up` command. Before enabling both, follow the [Kafka preflight](#add-kafka-with-compose) with both files. Confirm the API and worker share the same Redis URL. Then run the following command.

```sh
docker compose -f compose.yaml -f deploy/redis.yaml -f deploy/kafka.yaml up -d --wait
```

## Redis

Use a dedicated cache on a private network. DashHog can query ClickHouse if the cache is unavailable, so a successful readiness check alone cannot verify Redis.

### Add Redis with Compose

Start the bundled service and check that it responds. Include `-f deploy/kafka.yaml` before `up` if you already use Kafka.

```sh
docker compose -f compose.yaml -f deploy/redis.yaml up -d --wait
docker compose -f compose.yaml -f deploy/redis.yaml exec -T redis redis-cli PING
```

Expect `PONG`. Use `docker compose -f compose.yaml -f deploy/redis.yaml exec -T redis redis-cli INFO stats` for the [cache checks](#check-cache-usage).

### Connect Redis with Helm

Provision a private Redis endpoint reachable from the backend pod. Load `DASHHOG_REDIS_URL` into your shell from a secret manager. Add the URL to the existing Secret, then enable Redis in the chart. The patch preserves the other keys.

```sh
: "${DASHHOG_REDIS_URL:?Load your Redis URL}"
kubectl patch secret dashhog-credentials -n dashhog --type merge --patch-file=/dev/stdin <<EOF
data:
  DASHHOG_REDIS_URL: $(printf '%s' "$DASHHOG_REDIS_URL" | base64 | tr -d '\n')
EOF
helm upgrade analytics ./deploy/helm/dashhog -n dashhog --reuse-values \
  --set redis.enabled=true --wait --timeout 10m
```

### Connect an existing Redis server

For a native installation, use a Redis server that accepts RESP2. Replace the example hostname with one reachable from DashHog. If authentication is required, provide `redis://user:password@host:6379/0` through your secret manager.

```sh
export DASHHOG_REDIS_URL=redis://redis.internal:6379/0
```

Stop the old process and run `dashhog start` in the updated environment. Keep the existing database settings and project credentials.

### Check cache usage

1. On a dedicated Redis instance, record `keyspace_hits` and `keyspace_misses` from `INFO stats`. Use your Redis client or provider metrics.
2. Run the [same Trends query](../events/#count-todays-exports) twice within 30 seconds, without capturing more events between calls. Look for an increase in hits. Identical results alone cannot tell you whether the cache was used.
3. Send another export and query again. Check that the count increases once the event reaches ClickHouse. If hits stay flat, check the URL, credentials and network access from DashHog.

### Remove Redis

For Compose, recreate DashHog without the Redis file. Keep `-f deploy/kafka.yaml` before `up` if Kafka is enabled. Check the API before stopping Redis.

```sh
docker compose -f compose.yaml up -d --wait
curl -fsS http://127.0.0.1:8000/_ready
docker compose -f compose.yaml -f deploy/redis.yaml stop redis
```

For Helm, disable Redis before removing the URL from the Secret. Re-enable it with the original settings if query latency becomes unacceptable.

```sh
helm upgrade analytics ./deploy/helm/dashhog -n dashhog --reuse-values \
  --set redis.enabled=false --wait --timeout 10m
```

For a native service, remove the URL from its saved environment and restart the process. In an interactive shell, run `unset DASHHOG_REDIS_URL` before starting it again. Check readiness and the export count before stopping a dedicated cache. Leave shared Redis instances running.

## Kafka

Use one private Kafka 3.9 broker and a dedicated topic with one partition. The connection uses plaintext without authentication. Keep the broker isolated. A single broker has no replica to take over if it fails.

The API publishes events to Kafka. One separate worker reads them and writes to ClickHouse. A successful capture can precede a visible result. Keep the worker running even when the API passes readiness checks. Track the delay between a successful capture and the event appearing in a report. A growing backlog during normal traffic means ingestion is falling behind.

### Add Kafka with Compose

Pause senders. If Redis is enabled, include `-f deploy/redis.yaml` immediately after `-f compose.yaml` in each command. Check the merged services first.

```sh
docker compose -f compose.yaml -f deploy/kafka.yaml config --services
```

Look for `kafka-worker` alongside Kafka, DashHog and the databases. **Stop here if the worker is missing.** Keep direct ingestion enabled until you have a deployment that includes the consumer.

```sh
docker compose -f compose.yaml -f deploy/kafka.yaml up -d --wait
docker compose -f compose.yaml -f deploy/kafka.yaml ps
```

Check that the worker stays running and the broker and API are healthy before [verifying delivery](#verify-delivery).

### Connect Kafka with Helm

Create a single-partition topic reachable from both the API and worker. Substitute your broker and topic in both commands. Render the chart first.

```sh
helm template analytics ./deploy/helm/dashhog -n dashhog \
  --set-string kafka.brokers=broker.internal:9092 \
  --set-string kafka.topic=dashhog-events | grep -A1 DASHHOG_KAFKA_WORKER
```

Proceed only if the chart starts a separate consumer with `DASHHOG_KAFKA_WORKER=1`. Pause senders before applying the change.

```sh
helm upgrade analytics ./deploy/helm/dashhog -n dashhog --reuse-values \
  --set-string kafka.brokers=broker.internal:9092 \
  --set-string kafka.topic=dashhog-events --wait --timeout 10m
kubectl rollout status deployment/analytics-dashhog-worker -n dashhog --timeout=10m
```

### Run a native worker

1. Create a dedicated topic and choose a retention window long enough to cover the longest expected outage. Confirm that the broker addresses advertised to clients are reachable from DashHog.
2. For a native installation, replace the example values below with your single broker address and topic name. Keep the existing database credentials.
3. Pause senders, stop the old process and run `dashhog start` with the updated environment.

```sh
export DASHHOG_KAFKA_BROKERS=broker.internal:9092
export DASHHOG_KAFKA_TOPIC=dashhog-events
```

In a second terminal, load the same credentials, database settings, Redis URL if enabled and both Kafka variables above. Run one worker under a process supervisor. For a foreground test, use the following command.

```sh
DASHHOG_KAFKA_WORKER=1 dashhog start
```

Keep the worker flag out of the API environment. If you change Redis settings, restart both processes so writes invalidate the same cache.

### Verify delivery

1. [Check readiness](../configuration/#troubleshooting) and record a baseline export count. Keep other writers paused during this test.
2. [Send one export](../events/#send-an-export). Check the topic’s end offsets and repeat the query until the count increases by one. Check consumer progress as well as successful HTTP responses.
3. Resume traffic gradually. Monitor lag on partition 0, disk space and the time it takes events to appear. If the count stalls, check broker connectivity, topic permissions and ClickHouse writes before sending another test event.

### Check the backlog

The worker needs permission to add columns to the ClickHouse events table. It records the next offset with the events it writes. Kafka consumer group statistics cannot show this checkpoint.

Read the end offset of partition 0 from your broker. For the bundled broker, use the last field in the output of this command.

```sh
docker compose -f compose.yaml -f deploy/kafka.yaml exec -T kafka \
  /opt/kafka/bin/kafka-get-offsets.sh --bootstrap-server kafka:9092 \
  --topic dashhog-events --time latest
```

In ClickHouse, substitute your database and topic. Check the row for your workspace’s team UUID.

```sql
SELECT team_id, max(kafka_next) AS next_offset
FROM dashhog.events
WHERE kafka_topic = 'dashhog-events'
GROUP BY team_id
```

After the test event, expect a row and a next offset equal to the broker’s end offset while senders are paused. A smaller value means records are pending. If the checkpoint is ahead or the broker has discarded pending records, stop and reconcile the topic and database backups. Avoid recreating a topic under the same name or deleting checkpoint rows.

### Drain and remove Kafka

1. Pause senders. Leave the consumer running. [Check the backlog](#check-the-backlog) and wait for both offsets to match. Verify the last accepted events in ClickHouse. If the backlog cannot drain, keep the topic and restore consumption before switching.
2. For a native service, stop the drained worker and remove both Kafka variables from its saved environment. Stop the process, run `unset DASHHOG_KAFKA_BROKERS DASHHOG_KAFKA_TOPIC` in the launch shell and start DashHog again.
3. For Compose or Helm, use the corresponding commands below. Leave the broker running until direct ingestion passes the test.
4. Check readiness and send a single test export through direct ingestion. Confirm the count increases by one before resuming senders. Keep the topic, offsets and previous configuration until the checks pass. To roll back, pause writers and restore the same broker and topic settings. Reconcile any uncertain writes before replaying data.

**Compose** — Stop the drained `kafka-worker` service. Omitting a file can leave its containers running. Omit the Kafka file when recreating the backend. Include `-f deploy/redis.yaml` before `up` if you want to retain Redis.

```sh
docker compose -f compose.yaml -f deploy/kafka.yaml stop kafka-worker
docker compose -f compose.yaml up -d --wait
```

After the direct ingestion test succeeds, stop the dedicated broker without deleting its volume.

```sh
docker compose -f compose.yaml -f deploy/kafka.yaml stop kafka
```

**Helm** — Clear the broker address. Leave the external broker and topic intact.

```sh
helm upgrade analytics ./deploy/helm/dashhog -n dashhog --reuse-values \
  --set-string kafka.brokers='' --wait --timeout 10m
```

## Plan database capacity

Use this query in your ClickHouse SQL client to measure active data parts. Change the database name if you use another one.

```sql
SELECT table, sum(rows) AS rows_stored,
       formatReadableSize(sum(bytes_on_disk)) AS disk_used
FROM system.parts
WHERE active AND database = 'dashhog'
GROUP BY table
ORDER BY sum(bytes_on_disk) DESC
```

This excludes temporary files, backups and inactive parts. Check free space on the volume separately. In PostgreSQL, connect to the DashHog database and check its size with the following query.

```sql
SELECT pg_size_pretty(pg_database_size(current_database()));
```

If the services compete for CPU or disk, move the busy database to a dedicated host on a private network. Test a restore there, pause writes for the final copy and update the [connection settings](../configuration/). Check the project identity and historical counts before reopening capture. If validation fails, revert to the old connection settings while writers remain paused.

## Rehearse a restore

1. Pause capture and workspace changes. [Drain Kafka](#drain-and-remove-kafka) if enabled. Record the project identity, a count over a fixed UTC date range and all service versions.
2. Stop DashHog. Take coordinated PostgreSQL and ClickHouse backups using your database backup procedures. Keep the original credentials separately. Redis can start empty.
3. Restore both databases into an isolated environment with matching versions. Confirm the test process points at the restored databases and cannot consume from the live topic.
4. Check readiness, project identity and the historical count. [Send one test event](../events/), restart the restored process and verify the new count.
5. Record recovery time and the date of the last recoverable event. Repeat after changing storage or upgrading either database.
