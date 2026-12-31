# DashHog backend deployment contract

The image runs `dashhog start` as UID and GID 10001. Compose and Helm supply these environment variables.

| Variable | Container value or requirement |
| --- | --- |
| `DASHHOG_BIND` | `0.0.0.0` inside the container. Default to `127.0.0.1` for direct native use. |
| `DASHHOG_PORT` | `8000` |
| `DASHHOG_POSTGRES_PASSWORD` | Password for the bundled PostgreSQL application role. The entrypoint encodes this into the connection URL. |
| `DASHHOG_POSTGRES_URL` | Required for native builds or external PostgreSQL, using SCRAM on a private network. |
| `DASHHOG_REDIS_URL` | Optional private Redis cache, e.g. `redis://redis:6379/0`. |
| `DASHHOG_KAFKA_BROKERS` | Optional single private Kafka 3.9 broker, e.g. `kafka:9092`. |
| `DASHHOG_KAFKA_TOPIC` | Dedicated one-partition topic. Defaults to `dashhog-events`. |
| `DASHHOG_KAFKA_WORKER` | Set to `1` on exactly one worker per topic. No HTTP listener on that worker. |
| `DASHHOG_WEB` | `/opt/dashhog/frontend` for optional prebuilt assets |
| `DASHHOG_TOKEN` | Required project ingestion token from a secret. |
| `DASHHOG_ADMIN_TOKEN` | Required private administrator credential, independent of the ingestion token. Never expose it to clients. |
| `DASHHOG_CLICKHOUSE_HOST` | DNS name such as `clickhouse`, or an IP address. Native loopback default `127.0.0.1`. |
| `DASHHOG_CLICKHOUSE_PORT` | `8123` for HTTP |
| `DASHHOG_CLICKHOUSE_DATABASE` | `dashhog` |
| `DASHHOG_CLICKHOUSE_USER` | `dashhog` |
| `DASHHOG_CLICKHOUSE_PASSWORD` | Required password from a secret. |

ClickHouse creates the database and user. The backend must resolve service DNS, authenticate, initialize its tables idempotently and fail closed on database errors. Never acknowledge writes through a local fallback. Do not log secrets.

- `GET /_health` checks liveness without querying storage.
- `GET /_ready` returns 200 only when the PostgreSQL, ClickHouse and any configured Kafka topic are available. Return 503 on dependency failure if the listener is running.
- Probes use `Host: 127.0.0.1:8000`. Keep the existing localhost and loopback Host and Origin checks. Compose publishes only on loopback. Use port forwarding for Kubernetes.
- Back up PostgreSQL and ClickHouse together. Preserve Kafka storage while any events remain queued.
- Kafka ingestion waits for broker acknowledgement. A successful response means queued. The worker stores the next offset with each batch in ClickHouse. Compare `SELECT max(kafka_next) FROM events WHERE kafka_topic = 'dashhog-events'` for the project with Kafka’s end offset before detaching the queue. Do not truncate the topic, reuse its name after recreation, or delete event rows containing the checkpoint.
- Use one partition, uncompressed messages and one consumer. A lost producer acknowledgement can cause duplicate submissions. Configure broker retention to exceed the longest expected outage. Monitor worker restarts and lag independently of API readiness.
- When using both add-ons, keep Redis settings identical on the API and worker. The Compose worker probes the private Redis hostname for invalidation even if the Redis overlay is absent. Cache failures are nonfatal.

## Release artifacts

- Actions publishes Linux AMD64 and ARM64 images to `ghcr.io/<owner>/<repo>:main` and `ghcr.io/<owner>/<repo>:vX.Y.Z`. Set `DASHHOG_IMAGE` to override the Compose image.
- Package `deploy/helm/dashhog` with chart version `X.Y.Z` and app version `vX.Y.Z`. Publish to `oci://ghcr.io/<owner>/<repo>/charts/dashhog` by pushing the package to its parent `charts` path.
- Set `image.repository=ghcr.io/<owner>/<repo>` and `image.tag=vX.Y.Z` on installation. The source default is `ghcr.io/amirparsadd/dashhog:main`.
- Set `existingSecret` to a Kubernetes Secret with keys `DASHHOG_TOKEN`, `DASHHOG_ADMIN_TOKEN` and `DASHHOG_CLICKHOUSE_PASSWORD`, plus `DASHHOG_POSTGRES_PASSWORD` (or `DASHHOG_POSTGRES_URL` with `postgres.external=true`). Add `DASHHOG_REDIS_URL` when `redis.enabled=true`. The default name is `<release>-dashhog-secrets`.

Compose accepts an optional `DASHHOG_PORT` override. It changes both sides of the loopback mapping and the readiness URL so the HTTP Host check still matches. Helm uses port 8000. Administrative requests use `Authorization: Bearer <DASHHOG_ADMIN_TOKEN>`.
