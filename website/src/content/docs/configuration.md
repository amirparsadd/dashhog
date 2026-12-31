---
title: Configuration
description: Connect DashHog to PostgreSQL and ClickHouse, protect credentials and check service health.
---

DashHog reads its environment at startup. After a change, restart the native process, recreate the Compose service or roll out a new pod. Restarting an existing container keeps its original environment.

## Credentials

| Variable | Use |
| --- | --- |
| `DASHHOG_TOKEN` | Project token for event capture. Send it as the event’s `api_key`. |
| `DASHHOG_ADMIN_TOKEN` | Private credential for queries and management. Send it as an HTTP bearer token. |
| `DASHHOG_ADMIN_PASSWORD` | Optional. Sets the dashboard owner's password for email login at `/login` (PostHog-style session auth). At least 8 characters. When unset, browser login is disabled and only token/Basic access works. Set `DASHHOG_OWNER_EMAIL` (default `owner@dashhog.invalid`) to choose the login email on a fresh install. |

Use separate random values for each token and each database password. Store them outside the checkout. Keep the admin token and database URLs out of client code, logs and support tickets.

For an existing workspace, load its original project token on every start. DashHog checks it against the project in PostgreSQL. Replacing the token in the environment alone can prevent startup.

## Required databases

PostgreSQL holds transactional data, including the project identity that links a workspace to its events in ClickHouse. Back up and restore these databases together. Use dedicated accounts on a private network with permission to initialize tables and read and write data.

| Variable | Example or purpose |
| --- | --- |
| `DASHHOG_POSTGRES_URL` | PostgreSQL connection string, such as `postgresql://dashhog:PASSWORD@127.0.0.1:5432/dashhog`. Replace `PASSWORD` before use. |
| `DASHHOG_CLICKHOUSE_HOST` | `127.0.0.1` for a local server |
| `DASHHOG_CLICKHOUSE_PORT` | `8123` for the HTTP endpoint |
| `DASHHOG_CLICKHOUSE_DATABASE` | `dashhog` |
| `DASHHOG_CLICKHOUSE_USER` | `dashhog` |
| `DASHHOG_CLICKHOUSE_PASSWORD` | Password for the ClickHouse account |

Use a private PostgreSQL endpoint with SCRAM-SHA-256 authentication. DashHog accepts `postgres://` and `postgresql://` URLs. Percent-encode reserved characters in credentials. The connection uses plaintext transport and accepts only `sslmode=disable` if you specify a mode. Keep the connection inside a trusted network.

The [Compose](../docker/) and [Helm](../kubernetes/) guides cover credentials for bundled databases. For an existing database pair, use the [native guide](../install/).

## Workspace setup

For a fresh native installation, set `DASHHOG_OWNER_EMAIL` and `DASHHOG_OWNER_NAME` before the first start to initialize the owner. Changing these variables later does not edit an existing workspace.

If upgrading from a file-based workspace, see the [migration steps](../install/#migrate-a-file-based-workspace) before starting DashHog.

## Optional services

| Variable | Purpose |
| --- | --- |
| `DASHHOG_REDIS_URL` | Query cache URL, for example `redis://redis.internal:6379/0` |
| `DASHHOG_KAFKA_BROKERS` | One private Kafka 3.9 broker, for example `broker.internal:9092` |
| `DASHHOG_KAFKA_TOPIC` | Dedicated single-partition topic (default `dashhog-events`) |
| `DASHHOG_KAFKA_WORKER` | Set to `1` only on the separate consumer. Leave unset on the API. |

Leave these unset for uncached queries and direct ingestion. See [scaling and recovery](../scaling/) before changing a running installation.

## HTTP server

| Variable | Example | Purpose |
| --- | --- | --- |
| `DASHHOG_BIND` | `127.0.0.1` | Listen address for a native installation |
| `DASHHOG_PORT` | `8000` | API port |
| `DASHHOG_WEB` | `build/frontend` | Optional directory of built web assets |

Use loopback for local access. On Kubernetes, [forward the service](../kubernetes/#connect-privately) to the same port locally. Use `127.0.0.1` or `localhost` in requests so the HTTP host matches the server’s checks.

## Troubleshooting

Run both probes from the host or through a port forward.

```sh
curl -fsS http://127.0.0.1:8000/_health
curl -fsS http://127.0.0.1:8000/_ready
```

- **No response** — Check the process logs, port and startup credentials. Confirm the application can reach both databases from its own network.
- **Health returns `{"status":"ok"}` but readiness fails** — The HTTP process is running. Check PostgreSQL authentication and database access, ClickHouse’s HTTP endpoint and schema permissions, and any configured ingestion service.
- **Readiness returns `{"status":"ready"}`** — [Capture and query a test event](../events/) to check the data path. Verify cache hits separately when using Redis.
- **A query returns HTTP 401** — Use the private administrator token in the authorization header. The project token cannot authorize admin queries.
