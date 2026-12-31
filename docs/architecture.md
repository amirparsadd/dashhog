# DashHog engineering decisions and source mapping

The goal is to port all eligible PostHog backend logic directly into one [Blood](https://github.com/anomalyco/blood) executable. Keep the original web application and limit changes there to branding and styles. Track each port against the [pinned revision](../verify/posthog.rev), including its upstream symbols, tests and remaining gaps. The [source inventory](upstream-inventory.md) covers every tracked upstream path, grouped by product or package.

## Decisions to preserve

- The product pitch is PostHog made easier to self-host. Lead the README and Starlight with a task people can complete. Put implementation progress, fixture counts and open engineering work here and in [verification](verification.md). The goal is full coverage of eligible behavior. Claim compatibility only where there is evidence.
- Keep the original TypeScript workspace in [web](../web/) at the shared revision. Follow the [build and source check](../tooling/posthog/contract.md) when updating it. A compiled screen says nothing about the behavior of its backing endpoints.
- PostgreSQL (`DASHHOG_POSTGRES_URL`) owns transactional state, including project identity. ClickHouse owns event analytics. Both are mandatory from the first deployment. Keep the old workspace file for one-time identity migration. Do not rely on an NDJSON store or the earlier SQLite proposal for new deployments. Preserve the link between project identity and historical events when testing migration and recovery.
- Redis (`DASHHOG_REDIS_URL`) is an optional cache. Kafka (`DASHHOG_KAFKA_BROKERS` and `DASHHOG_KAFKA_TOPIC`) requires a separate consumer process (`DASHHOG_KAFKA_WORKER=1`) when enabled. Keep direct capture and uncached reads usable without either. Test each integration on its own and together, including failure, recovery and removal.
- Keep the [Compose definition](../compose.yaml), [Helm chart](../deploy/helm/dashhog/), [installer](../install.sh), [deployment contract](../deploy/contract.md) and [public guides](../website/src/content/docs/) in sync. Document how to turn services off safely as well as how to enable them. Keep these decisions in the checkout across handoffs.

## Current source mapping

| Upstream source | Local implementation | Coverage boundary |
| --- | --- | --- |
| `products/product_analytics/backend/hogql_queries/retention/retention_query_runner.py` | [Retention](../analytics/retention.blood) | Recurring UTC calendar-day cohorts with event entities and count aggregation. |
| `posthog/hogql_queries/events_query_runner.py` | [EventsQuery](../analytics/events_query.blood) | Event columns, filtering, timestamp ordering and cursor pagination. Person joins and arbitrary expressions remain open. |
| `rust/capture/tests/v1_http_integration.rs`, `rust/capture/src/v1/analytics/response.rs` | [Capture v1 regression](../verify/capture-v1.mjs) | Compares UUID results and reads local events through EventsQuery in place of the upstream Kafka sink. |
| `posthog/hogql/property.py` | [Event property filters](../analytics/event_filters.blood) | Scalar exact match, presence and absence for event properties. |
| `posthog/utils.py` | [Workspace](../analytics/context.blood) | Default event selection and user context. Test project persistence separately from multi-user permissions. |
| `rust/common/types/src/event.rs`, `rust/common/types/src/timestamp.rs`, `rust/capture/src/v0_request.rs` | [Capture](../analytics/capture.blood) | Legacy JSON envelope, distinct ID extraction and timestamp handling for a local project. No full ingestion pipeline. |
| `products/product_analytics/backend/hogql_queries/trends/trends_query_runner.py`, `products/product_analytics/backend/hogql_queries/trends/trends_query_builder.py`, `posthog/hogql_queries/utils/query_date_range.py` | [Trends](../analytics/trends.blood) | Daily UTC event counts. Compare [grouped ClickHouse queries](../analytics/grouped_queries.blood) with the in-process fixtures. Full HogQL semantics require separate evidence. |
| `posthog/hogql_queries/query_runner.py`, `products/product_analytics/backend/hogql_queries/stickiness/stickiness_query_runner.py` | [Query dispatch and Stickiness](../analytics/insights.blood) | Visualization wrappers, daily active intervals and cumulative buckets. Distinct IDs stand in for people without identity merges. |
| `playwright/utils/test-data.ts` and `playwright/utils/event-data.ts` | [Probe](../verify/run.cjs) and [SDK regression](../verify/restart.mjs) | Original pageview inputs and totals. The separate stickiness fixture probe counts distinct IDs without identity merging. |

## Backend regression criteria

Exercise the pinned SDK fixtures through capture, storage and query execution. Compare daily values and totals before and after a forced restart. Extend coverage to account provisioning and cross-project isolation. Track frontend integration tests separately. Distinguish tests present in source from test runs on a specific revision. See the [verification guide](verification.md) for what each check establishes.

## Additional tests to design

Pin the [Blood toolchain](https://github.com/anomalyco/blood/tree/v0.0.26) and requalify each upgrade. Keep development on loopback with synthetic data. Review credential handling, transport security and access control before public exposure.

### Capture and recovery

1. Limit compressed and expanded bytes, validate the route-specific envelope, resolve the project and apply versioned validation rules. Track server receive time separately from the original client timestamp.
2. Persist accepted events and their processing state in one transaction. Return success for accepted events only after commit. Bound disk use and queue depth. Test the precise upstream retry responses under load and disk exhaustion.
3. Preserve the client UUID when supplied. Apply retries idempotently per project and event identity, matching upstream deduplication semantics. Preserve legitimate identical pageviews with distinct IDs. Process identity changes in order. Update each projection and its checkpoint atomically when they share the store.
4. Expose ingest lag and oldest unprocessed event. Retain the source needed for rebuilds through the agreed retention window. Honor deletion requests in pending work, projections and rebuilds.

For a storage migration, start with a single authoritative writer. Backfill to a recorded sequence, replay subsequent changes, compare results at the same watermark and switch reads only after agreement. Retain a tested rollback window. Use an outbox for external delivery, with retries and idempotent consumers. Avoid independently committing a request to two stores.

### Query semantics

Query semantics and identity changes are the greatest risks. Freeze the project timezone and clock for comparisons. Include DST transitions, late events, zero-filled days, null versus missing properties, anonymous-to-known merges, aliases, group properties and historical corrections. Require matching series, labels, ordering, breakdowns, totals and saved insight behavior. The upstream [DuckDB printer](https://github.com/PostHog/posthog/blob/91bf421c3992a75773e7b2a5194978f76b57fa22/posthog/hogql/printer/duckdb.py) is a source of examples. It does not establish interchangeable results across engines. Defer arbitrary HogQL until its parser, permissions, resource limits and dialect behavior pass differential tests.

## Release evidence

- **Reference.** Pin the PostHog commit, UI artifact digest, SDK versions, reference service images, compiler and fixture hashes. Rebuild the reference in isolated CI. Run the same corpus against both systems and store sanitized diffs. Change the pin explicitly and review upstream security changes continuously.
- **SDK.** Exercise actual JavaScript, Node and Python clients against [legacy capture](https://posthog.com/docs/api/capture) and [v1](https://posthog.com/docs/api/capture-v1). Include compressed batches, browser preflight, SDK configuration and flags requests, clock skew, malformed events, unknown tokens, duplicate UUIDs and partial retries. A well-formed unknown token may receive HTTP 200 and per-event success while nothing is stored. Assert the resulting data and read permissions as well as status, headers and body.
- **Upstream tests.** Keep Django, ClickHouse and Kafka tests running on their reference services. Export their inputs and observable results to differential cases. Count unchanged passes, failures, skips, reference-only tests and unported cases separately. Never silently refresh expected values on a mismatch.
- **Recovery.** Kill the process before and after commit, during replay and during migration. Inject disk-full, interrupted backups and failed external deliveries. Require no lost acknowledged events or duplicate effects on replay. Restore into an empty data directory and compare projections.
- **Operations.** Test the checksum-verifying installer against published assets on fresh machines. Exercise the same backend image with Compose and Helm, preserve both databases on restart and verify backup, restore and rollback.
- **Speed.** Start on a 2-vCPU, 2-GiB machine. Proposed budgets are readiness under 5 seconds after download, idle RSS under 150 MiB and p95 event-to-chart under 2 seconds at 100 events/s over 1 million existing events. Measure cold and warm seven-day Trends queries while ingesting. Publish disk use, CPU, peak RSS, p50/p95/p99 latency, rejected events, lag and time to first chart. Run the pinned reference and DashHog on identical hardware sized for both with equal durability, data and concurrency before claiming any speedup. These budgets are hypotheses.

## Distribution boundary

[PostHog’s license](https://github.com/PostHog/posthog/blob/91bf421c3992a75773e7b2a5194978f76b57fa22/LICENSE) distinguishes MIT-covered material, third-party components and [enterprise code](https://github.com/PostHog/posthog/blob/91bf421c3992a75773e7b2a5194978f76b57fa22/ee/LICENSE). Audit the built UI dependency graph, assets and notices before redistributing anything. Exclude enterprise artifacts from public builds and retain applicable notices. If an unchanged, redistributable UI build cannot be produced, flag that constraint before shipping. Use DashHog branding on the website, in the app’s presentation layer and in distribution materials. Make independence from PostHog explicit.
