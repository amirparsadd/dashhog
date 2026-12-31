# Backend integration contract

## Working in parallel

Give each agent task its own T3 worktree and branch, with one PR per task. Start from the agreed integration commit and record the branch, base SHA, owned files and verification in the handoff. Keep builds, credentials and disposable databases isolated. Never clean up another worktree's services or generated files.

Name one integration owner before work starts. Only that owner edits shared contracts, including this document, server routing and startup, the PostgreSQL migration registry and personal-key scope dispatch. Module owners supply implementations and tests in their branches. Send the integration owner exact symbols, capabilities, migration order, route patterns, required scopes and failure behavior before depending on a new interface. The owner records the decision below, wires it once and verifies the combined changes before merging.

## Startup and readiness

Validate bootstrap tokens, then call `postgres_bootstrap(pg, token)` with `postgres_config()`. PostgreSQL owns workspace state. Append `person_migrations()` and then `cohort_migrations()` inside the bootstrap transaction. Run idempotent dashboard, group, experiment, survey and annotation migrations, in that order. Run `identity_migrate(db)` after creating ClickHouse events. Initialize Redis and Kafka from configuration. Worker mode enters `kafka_consume(server)`.

Readiness requires PostgreSQL, the ClickHouse events schema and configured Kafka. Return 503 on failure. Redis is optional and fails open. Compose persists PostgreSQL and ClickHouse volumes. Supply the project and admin tokens and both database passwords. Helm external PostgreSQL uses `DASHHOG_POSTGRES_URL` instead of the bundled password. Keep Redis and Kafka private.

## Tenant selection and API dispatch

Authenticate management requests and verify membership and personal-key permissions before dispatch. Deny unknown scoped routes by default. Normalize project and environment paths to `/api/projects/1/` and `/api/environments/1/` for matching only. Use the actual `server.instance.team` UUID, numeric `server.team_id`, organization UUID and project token for storage and authorization.

Handlers implement `PREFIX_api(server: Server, req: Request) -> Option<PgResponse>`. Return `.None` for unrelated paths and a status and body for handled requests. Database handlers use DNS, network, polling, clock and random capabilities and propagate `std.Malformed`. Map dependency failures to 503. Dispatch PostgreSQL, person, group, cohort, experiment, survey, annotation and dashboard handlers before generic query execution.

- Route ExperimentQuery through the experiment handler. Results require query:read. Archive, unarchive and ship_variant require feature_flag:write alongside experiment:write.
- Resolve public survey GET requests using the query token through `pg_capture_scope` before `survey_sdk`. Survey management uses survey:read or survey:write.
- For flags, load the team's active flags with `postgres_flags` and apply `cohort_flags(server, flags, id, props)` before evaluation. Preserve the raw query string for version selection.

## Ingestion and caching

Resolve SDK tokens with `token_of`, including arrays with one consistent token supplied after the first event. Reject conflicting tokens. V1 uses a bearer token and acknowledges unknown tokens without storing events. Select the scoped server before calling `ingest_events(server, events)`. Preserve top-level set, set-once and unset operations in normalized properties.

Direct ingestion and Kafka consumption share persistence. Pass the real team UUID and normalized events to `person_ingest`, insert into ClickHouse and invalidate that team's Redis cache. A worker rechecks `pg_token_team` before delivery. Missing or revoked tokens return an empty string. Skip batches whose original owner no longer matches.

Use `redis_lookup` only for authenticated queries without URL parameters. Store successful results only. Cache failure must allow uncached execution. Use private RESP2 via `DASHHOG_REDIS_URL` and a 30-second TTL.

## Decision log

Baseline reconciled with implementation at `4b35d473ba27580790365cbafda530c999f98473`. Append the date, owner, affected interfaces, reason and verification for future decisions.

| Area | Decision | Verification |
| --- | --- | --- |
| Tenancy | PostgreSQL replaces local workspace files and locks so restarts preserve scoped identity. | Base stack and project tests |
| Kafka | Multiple partitions on a private broker with one dedicated worker supersede the single-partition assumption. Recheck ownership to prevent delivery across teams. | Scaled stack and partition test |
| Cohorts | Register SQL in the bootstrap transaction because it depends on person migrations. | Cohort and flag tests |
| 2026-12-31 · Annotations integration owner | Run `annotation_migrate` after survey startup so dashboard and insight relations exist. Dispatch `annotation_api` for project and environment collections and details under the existing `annotation:read` and `annotation:write` checks. | `python3 verify/annotations.py build/dashhog` |
| Integration | One owner coordinates shared registration and signature changes to prevent competing edits across agent PRs. | Review the combined diff and run CI |
