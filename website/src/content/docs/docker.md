---
title: Docker Compose
description: Start DashHog, PostgreSQL and ClickHouse on one host. Add an optional cache or ingestion queue later.
---

Use Docker with Compose 2.23.1 or later, OpenSSL and curl. Put the release’s `compose.yaml` in an empty directory and run the commands there. The file includes the PostgreSQL initialization SQL. The default stack runs the API, PostgreSQL and ClickHouse. Only the API publishes a host port, on loopback.

## Choose an image

Use the `compose.yaml` attached to a GitHub release to pull that exact version. The repository copy follows `ghcr.io/amirparsadd/dashhog:main`. Both Linux AMD64 and ARM64 are supported. The same image runs the API and Kafka worker.

For a fork, a mirror or a digest pin, set `DASHHOG_IMAGE` to the full image reference from the repository’s Packages page, such as `ghcr.io/owner/repository:v1.2.3`. Use lowercase owner and repository names. For a private package, sign in with `docker login ghcr.io` using a credential with read access. An unpublished image cannot be pulled.

## 1. Prepare a fresh workspace

Generate these credentials **once**. Save them in your secret manager before closing the terminal. The container builds `DASHHOG_POSTGRES_URL` from the bundled database settings and the PostgreSQL password. Supply the original password as written, without URL encoding it first.

```sh
export DASHHOG_TOKEN="phc_$(openssl rand -hex 24)"
export DASHHOG_ADMIN_TOKEN="$(openssl rand -hex 32)"
export DASHHOG_ADMIN_PASSWORD="$(openssl rand -hex 16)"
export DASHHOG_POSTGRES_PASSWORD="$(openssl rand -hex 32)"
export DASHHOG_CLICKHOUSE_PASSWORD="$(openssl rand -hex 32)"
```

For an existing installation, load all four saved values instead. Changing the password in the environment does not rotate a database password stored on disk.

## 2. Start the stack

The first pull downloads the DashHog image, including the web app, and both databases.

```sh
docker compose config --quiet
docker compose pull
docker compose up -d --wait
docker compose ps
curl -fsS http://127.0.0.1:8000/_ready
```

[Open the dashboard](http://127.0.0.1:8000/login) and log in with the owner email (`DASHHOG_OWNER_EMAIL`, default `owner@dashhog.invalid`) and the `DASHHOG_ADMIN_PASSWORD` you generated above. Administrators can also use the `DASHHOG_ADMIN_TOKEN` as an API bearer token. Keep this HTTP endpoint on loopback.

## 3. Check storage and capture

Confirm that `postgres`, `clickhouse` and `dashhog` are healthy and the API returns `{"status":"ready"}`. [Send an event and query it](../events/) from the same terminal. Record the count.

```sh
docker compose stop
docker compose up -d --wait
```

Repeat the query without sending another event. Expect the same count within the same UTC day. Keep the same Compose project name so PostgreSQL and ClickHouse find their existing volumes.

## 4. Add optional services

If using release downloads, save `redis.yaml` and `kafka.yaml` from the same release inside a `deploy/` subdirectory alongside `compose.yaml`. Follow the [Redis instructions](../scaling/#redis) to cache repeated queries or the [Kafka instructions](../scaling/#kafka) to buffer event ingestion. Keep using the selected Compose files on subsequent starts and upgrades.

## Upgrades and rollback

1. [Rehearse a restore](../scaling/#rehearse-a-restore). Save both databases, credentials, the current configuration and the previous image tag. Avoid `docker compose down -v` because it removes named volumes.
2. Pause writers and drain Kafka if enabled. Select the new release’s files or set `DASHHOG_IMAGE` to the new version. Run `docker compose pull` and `docker compose up -d --wait` with the same optional files, then repeat the readiness and event checks.
3. If checks fail and the schemas are still compatible, restore the previous Compose files and `DASHHOG_IMAGE` value and run `docker compose up -d --wait` with the same optional files. Otherwise restore matching database backups in isolation first. Verify the count before resuming writers.

## Troubleshooting

```sh
docker compose ps -a
docker compose logs --tail=80 dashhog postgres clickhouse
```

If the databases start but DashHog exits, verify the original project token, database passwords and permissions. If port 8000 is occupied, set `export DASHHOG_PORT=8080` before starting Compose. Use `http://127.0.0.1:8080` for all API examples in that case. Redact sensitive details before sharing logs.
