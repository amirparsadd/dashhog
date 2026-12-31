---
title: Quickstart
description: Start DashHog, PostgreSQL and ClickHouse with Docker Compose and measure your first event.
---

Run one command to start DashHog with both databases. PostgreSQL stores transactional data such as workspace settings. ClickHouse stores events for analytics. You can start without Redis or Kafka.

If you already operate both databases, [install the native binary](../install/). For a cluster, use the [Helm guide](../kubernetes/).

## 1. Start the services

Install Docker with Compose 2.23.1 or later, OpenSSL and curl. Download `compose.yaml` from your DashHog release into an empty directory, or use the file in the repository root. [Choose an image](../docker/#choose-an-image) before starting a fresh installation. Save all four credentials securely. You’ll need the same values when you start the stack again.

```sh
export DASHHOG_TOKEN="phc_$(openssl rand -hex 24)"
export DASHHOG_ADMIN_TOKEN="$(openssl rand -hex 32)"
export DASHHOG_ADMIN_PASSWORD="$(openssl rand -hex 16)"
export DASHHOG_POSTGRES_PASSWORD="$(openssl rand -hex 32)"
export DASHHOG_CLICKHOUSE_PASSWORD="$(openssl rand -hex 32)"
docker compose pull
docker compose up -d --wait
```

## 2. Check readiness

```sh
curl -fsS http://127.0.0.1:8000/_ready
```

Look for `{"status":"ready"}`. This checks the API and its databases. If startup stalls, [inspect the container logs](../docker/#troubleshooting).

## 3. Measure a feature

Stay in the same terminal and [track a CSV export](../events/). You’ll send an event, count today’s exports and check what happens when the same person exports twice.

## 4. Pause and resume

```sh
docker compose stop
docker compose start
```

Wait for readiness before repeating your query. Keep the PostgreSQL and ClickHouse volumes together. [Plan capacity and add optional services](../scaling/) after checking your first event.
