<p align="center">
  <img src="brand/dashhog.png" width="520" alt="DashHog">
</p>

<h3 align="center">PostHog made easier to self-host.</h3>

<p align="center">
  <a href="#quickstart">Quickstart</a> ·
  <a href="website/src/content/docs/install.md">Install</a> ·
  <a href="website/src/content/docs/events.md">First event</a> ·
  <a href="website/src/content/docs/scaling.md">Scaling</a>
</p>

How often do people export a report? How many come back to export another? Send events with the PostHog Node SDK or HTTP and query them on your own servers. Start with one API and two databases.

- **Start on one host.** Docker Compose starts DashHog, PostgreSQL for workspace data and ClickHouse for event analytics.
- **Keep your event names and properties.** Count every report export, then filter by file format.
- **Grow at your own pace.** Connect to existing databases or use Helm on Kubernetes. Add Redis to cache repeated queries or Kafka and a worker to buffer bursts of events.

## Quickstart

Save [compose.yaml](compose.yaml) in an empty directory or download it from a DashHog release. Run these commands there with Docker Compose 2.23.1 or later, OpenSSL and curl. Save all four credentials and reuse them when restarting.

```sh
export DASHHOG_TOKEN="phc_$(openssl rand -hex 24)"
export DASHHOG_ADMIN_TOKEN="$(openssl rand -hex 32)"
export DASHHOG_ADMIN_PASSWORD="$(openssl rand -hex 16)"
export DASHHOG_POSTGRES_PASSWORD="$(openssl rand -hex 32)"
export DASHHOG_CLICKHOUSE_PASSWORD="$(openssl rand -hex 32)"
docker compose pull
docker compose up -d --wait
curl -fsS http://127.0.0.1:8000/_ready
```

[Open the dashboard](http://127.0.0.1:8000/login) and log in with the owner email (`DASHHOG_OWNER_EMAIL`, default `owner@dashhog.invalid`) and the `DASHHOG_ADMIN_PASSWORD` you generated above. Administrators can also use the `DASHHOG_ADMIN_TOKEN` as an API bearer token. Keep this HTTP endpoint on loopback.

[Track your first event](website/src/content/docs/events.md) to measure how often people export a report. You’ll send a CSV export and query today’s count from the same terminal.

The Compose file pulls a Linux AMD64 or ARM64 image from GitHub Packages. Release downloads pin the matching version. The source file follows `ghcr.io/amirparsadd/dashhog:main`. Set `DASHHOG_IMAGE` to use a fork, mirror or [pinned image](website/src/content/docs/docker.md#choose-an-image). Keep the API on loopback.

## Documentation

| I want to… | Guide |
| --- | --- |
| Run the stack on one host | [Docker Compose](website/src/content/docs/docker.md) |
| Use existing PostgreSQL and ClickHouse databases | [Native installation and install.sh](website/src/content/docs/install.md) |
| Deploy on a cluster | [Kubernetes and Helm](website/src/content/docs/kubernetes.md) |
| Configure credentials and check readiness | [Configuration](website/src/content/docs/configuration.md) |
| Add or remove Redis or Kafka | [Redis](website/src/content/docs/scaling.md#redis) and [Kafka](website/src/content/docs/scaling.md#kafka) |
| Plan capacity and rehearse a restore | [Scaling and recovery](website/src/content/docs/scaling.md) |
| Compare install size and startup with PostHog | [Size and startup](website/src/content/docs/benchmark.md) |

## Contributing

DashHog is an independent project built on [PostHog](https://github.com/PostHog/posthog). The backend uses [Blood](https://github.com/anomalyco/blood) and the web app uses PostHog’s TypeScript source. See the [contributor notes](docs/architecture.md), [backend checks](docs/verification.md) and [documentation setup](website/README.md).

DashHog is unaffiliated with PostHog. See the [upstream license and copyright notice](tooling/posthog/LICENSE.posthog).
