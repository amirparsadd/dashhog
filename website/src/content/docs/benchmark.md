---
title: "DashHog vs PostHog: size and startup"
description: How much machinery each self-hosted install needs, measured on one laptop.
---

DashHog aims to keep the PostHog product surface while shrinking what you have to run. This page compares what each install asks of your machine. Numbers marked *measured* were taken on 2026-12-31 on an Apple-silicon Mac running the Docker Compose stack on loopback; service counts for PostHog come from its pinned `docker-compose.hobby.yml` / `docker-compose.base.yml` in the source tree DashHog is ported from. We did not run the full PostHog hobby stack on this machine, so there is no PostHog throughput number here — only DashHog's own measured behaviour.

## What you run

| | DashHog (default Compose) | PostHog hobby | PostHog base |
| --- | --- | --- | --- |
| Containers | **3** — `dashhog`, `postgres`, `clickhouse` | 54 | 60 |
| Extra pieces | None required. Redis and Kafka are optional add-on files you compose in only if you need them. | Web, workers, capture (several), ingestion consumers/processors per pipeline, Temporal, personhog, feature-flags, replay, object storage, browserless, and more. | Hobby set plus search, observability and dev tooling. |
| Backend executable | **One native binary, 913 KB** (arm64 build, *measured*) | Many images and processes | Many images and processes |

Both stacks store events in ClickHouse and workspace data in PostgreSQL, so that part of the footprint is common to both.

## Startup and idle memory (measured)

- **Restart to healthy:** restarting the DashHog container with its databases already running returned `200` from `/_health` in **1.53 s** (*measured*).
- **Idle memory:** the DashHog container sat at roughly **1–7 MiB** across samples while idle (*measured*). In the same stack PostgreSQL used about 65 MiB and ClickHouse about 3.4 GiB — ClickHouse dominates memory in both products, so total host memory is mostly a ClickHouse sizing question either way.

## Sending events (measured)

Posting 2,000 events to the v1 capture endpoint (`POST /i/v1/analytics/events`) in batches of 100 over loopback completed in 1.63 s — about **1,227 events/s** from a small Python client (*measured*). Treat this as a smoke-test figure for a laptop loopback setup, not a capacity claim: the client, the single host and ClickHouse insert behaviour bound it well before the DashHog process does.

## What this does not claim

- **Feature parity is still being built.** DashHog's backend is being ported from PostHog area by area; check each guide before depending on a specific PostHog feature.
- **No PostHog-side throughput was measured.** The container counts describe PostHog's declared hobby/base topology, not a run on this machine.
- **Your mileage varies.** Real throughput depends on event size, batching, ClickHouse hardware and whether you add Redis or Kafka. Use [Scaling and recovery](../scaling/) for sizing guidance.
