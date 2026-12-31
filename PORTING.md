# DashHog porting notes

This is the engineering handoff. Keep the [README](README.md) and [Starlight guides](website/src/content/docs/) focused on installing DashHog, measuring a feature and running the service. Put changes to scope, architecture and test evidence here so they survive a fresh checkout.

## Decisions to preserve

- DashHog is an independent project that makes PostHog easier to self-host. The goal is to port all eligible backend behavior directly into [Blood](https://github.com/anomalyco/blood). Trace each implementation to the original source, preserve SDK and HTTP behavior, and reuse upstream tests and fixtures. A passing example covers only its inputs.
- Keep the original TypeScript application in [web/](web/). Apply DashHog artwork and styles through [brand/](brand/) and [the build tooling](tooling/posthog/). Keep product logic upstream. Blood supplies identity, permissions and workspace settings at request time. Never bake user or project defaults into the bundle.
- Build backend parity foundation-first with [tooling/port/](tooling/port/): inventory every pinned non-`ee/` file (Python, Rust, TypeScript/JavaScript, Go, SQL), generate Blood drafts mechanically (scalar functions, scoped ORM reads, literal constants), and promote only reviewed output to `analytics/posthog_generated.blood`. Browser code stays `web-retain` (served as-is); server wrappers and templates are `blood-target`. Coverage and blockers are counted in `build/port/summary.json`, never inferred from handwritten files.
- Ship one backend executable. The default installation runs the API, PostgreSQL and ClickHouse. Optional Kafka ingestion runs a second copy of the same executable as a worker. Redis and Kafka must each work independently and together.
- Prioritize a small installation, low resource use and fast queries. Report measured workloads with hardware, versions, durability, latency and resource usage. The [grouped query experiment](docs/query-benchmark.md) measured two DashHog builds before PostgreSQL integration. It cannot establish a speed advantage over PostHog.

## Source of truth and upstream updates

The original baseline is [PostHog 91bf421c3992a75773e7b2a5194978f76b57fa22](https://github.com/PostHog/posthog/tree/91bf421c3992a75773e7b2a5194978f76b57fa22). [verify/posthog.rev](verify/posthog.rev) selects the current revision for both the backend fixtures and the web import. Use a clean, shallow, sparse reference under `.reference/posthog`. Keep generated assets and scratch data in `build/`. Neither directory travels with the repository.

Run from the root to check the current pin. The first command fetches a depth-one reference if missing. The second compares the selected files, modes and workspace dependencies, including files ignored by upstream Git patterns.

```sh
sh verify/reference.sh
tooling/posthog/upstream.sh check
node verify/inventory.mjs
```

To advance the pin safely, start with the checks above and a clean import.

1. Choose a full 40-character lowercase commit ID. Review upstream changes to models, migrations, queries, capture, SDK responses, templates and tests. Preserve the [upstream notices](tooling/posthog/LICENSE.posthog) and review third-party licenses. The web export excludes `ee/`. The update script stops on license or notice changes.
2. Run `tooling/posthog/upstream.sh update "$NEW_SHA"`. This fetches the selected commit, replaces the web import and writes the shared pin. Keep the [fixture selection](verify/sparse.txt) and [web selection](tooling/posthog/sparse.txt) current. Add new fixture paths to an existing reference with `git -C .reference/posthog sparse-checkout add --stdin < verify/sparse.txt`.
3. Review the [source mapping](docs/architecture.md) and manual statuses in [the inventory generator](verify/inventory.mjs). Port changed logic and tests together. Run `node verify/inventory.mjs --write`, inspect the inventory diff, then repeat all three checks. Investigate changed results before updating expectations.
4. Follow the [frontend build contract](tooling/posthog/contract.md) and run the backend checks below. Review and stage the web tree, pin, mappings and fixture changes together. After a successful source comparison, `git add -f -A -- web` includes upstream files covered by ignore rules.

## Data flow and invariants

| Component | Responsibility and failure behavior |
| --- | --- |
| [HTTP API](analytics/server.blood) | `dashhog start` listens on loopback by default. Keep the capture token separate from the admin bearer credential. Authorize before serving cached queries. `/_health` checks the HTTP process. Test `/_ready` against each required dependency. |
| [PostgreSQL](analytics/postgres_workspace.blood) | Required transactional store for workspace identity, memberships, project configuration and flags. Run the [embedded migrations](analytics/postgres_migrations.blood) in a dedicated database. Preserve the project token and team UUID on restart. The legacy `DASHHOG_DATA.workspace.json` file supplies initial identity only. |
| [ClickHouse](analytics/clickhouse.blood) | Required analytical store. Scope event writes and queries to the PostgreSQL team UUID. Direct capture must persist accepted rows before acknowledging them. Restore both databases together and compare identity and historical counts. |
| [Redis](analytics/redis.blood) | Optional private RESP2 cache. Scope entries by team, generation, UTC day and request body. Results expire after 30 seconds. Invalidate after successful ClickHouse writes, including worker writes. Bypass on forced refresh and fall back to ClickHouse on cache failure. |
| [Kafka](analytics/kafka.blood) | Optional private Kafka 3.9 ingestion path targeting one broker and a partitioned topic. The API publishes and a dedicated `DASHHOG_KAFKA_WORKER=1` process consumes. Both need the same workspace, databases, topic and cache configuration. Check actual delivery and drain pending records before disabling the worker. |

Blood serves the public `standalone.html` shell and authenticates `/_app_context` separately. The inline fallback at `/?deferred_app_context=0` challenges the browser for HTTP Basic credentials before populating `index.html`. Use the username `admin` and the admin token on loopback. Browser writes require an exact matching Origin. Preserve same-origin API routing, authentication and the inline fallback. Never share populated HTML across sessions. A clean Docker build includes the API alone unless the frontend was packaged first.

## Implementation and evidence

The [inventory](docs/upstream-inventory.md) at the original pin covers 79,232 entries across 110 product directories. File counts describe source scope. The [behavior ledger](verify/parity.mjs) links individual routes to the source, upstream tests, Blood implementation, local regressions and outstanding differences. The inventory generator checks these paths against the pinned tree.

Known capture-pipeline parity gaps at the pin (verified against `rust/capture`, `rust/common/types`, `nodejs/src/ingestion`): gzip/deflate/br/zstd encodings and the 10/20/25/50 MiB body caps, AI-lane quota/restriction/overflow/historical stages, verified-gateway stamping, heatmap redirect, `/track` + AI/OTEL v0 routes and `/s` session-replay capture, warning/retry response semantics, strict lenient field typing (whole-batch 400), sink Destination routing, and truncation-warning fields. Already covered and not to duplicate: the 200-char event/distinct limits, illegal-distinct list, dedup, option coercion/overrides, SDK-info cap, token rules, v0 core routes, person-property lifting, and the person/group 400 caps. The transpiler inventory in [tooling/port/](tooling/port/README.md) is the machine-readable backlog behind this list. Its full run at the pin covers 78,328 non-`ee/` files (818 `ee/` files and 87 symlinks excluded and counted), 518,538 symbols and 162,891 top-level constants with 0 missing and 0 errors; 31,802 literal constants currently draft to Blood that passes `blood check`, and every undrafted constant carries an explicit blocker reason in the summary.

| Upstream area | Local implementation and checks | Evidence and open work |
| --- | --- | --- |
| `rust/capture`, `rust/common/types`, `playwright/utils` | [Legacy](analytics/capture.blood), [v1](analytics/capture_v1.blood), [SDK restart](verify/restart.mjs), [v1 cases](verify/capture-v1.mjs) | Earlier real ClickHouse runs exercised Node SDK 5.11.0 and 6.13.6 with restart and direct row checks. Repeat with PostgreSQL and queued delivery. Check retries, identity merges, quotas and other SDKs. |
| `posthog/hogql_queries`, `products/product_analytics/backend/hogql_queries` | [Dispatch](analytics/insights.blood), [grouped queries](analytics/grouped_queries.blood), [events](analytics/events_query.blood), [retention](analytics/retention.blood), [lifecycle](analytics/lifecycle.blood), [fixtures](verify/grouped.mjs) | Compare UTC Trends, Stickiness, Retention and event cursors against the pin. Lifecycle approximates person creation using events. Verify timezone handling, person joins, breakdowns, saved insights and general HogQL separately. |
| `posthog/models`, `products/feature_flags/backend`, `rust/feature-flags/src/flags` | [PostgreSQL driver](analytics/postgres.blood), [context](analytics/context.blood), [flag evaluation](analytics/feature_flags.blood), [flag checks](verify/feature_flags.py) | PostgreSQL 15.12 SCRAM and parameterized queries passed in isolation. Verify migrations, workspace edits, flag CRUD, targeting, payloads, permissions and isolation through the API. |
| `posthog/hogql_queries/query_runner.py`, `rust/capture/src/sinks` | [Cache tests](verify/redis.py), [stack tests](verify/stack.py) | Redis 7.2.7 passed isolated checks and an earlier HTTP run with ClickHouse. The combined build passed invalidation, authorization and cache outage checks. Exercise additional eviction and replay cases. |
| `frontend`, `products/*/frontend`, `posthog/templates` | [Import and packaging](tooling/posthog/contract.md) | The original pin matched 24,326 imported files. The native build produced both shells and passed 10,740 checksum checks. Backend coverage must be established per endpoint. |

## Resume and verify

Use Blood 0.0.26, Clang 16+, Node 24+ for verification and the versions in `web/.nvmrc` and `web/package.json` for the upstream build. Reuse installed dependencies. On this development host, keep at least 12 GiB free, monitor swap during bundling and avoid concurrent large builds.

```sh
(cd analytics && blood check && blood test && blood lint)
node verify/run.cjs
for profile in base redis kafka scaled; do
  python3 verify/stack.py --profile "$profile" || exit 1
done
(cd website && npm run check:examples && npm run build && npm run check:links)
```

- **Backend.** Use disposable services and the [verification notes](docs/verification.md). The fixture probe runs without the HTTP stack. For SDK tests use separate empty PostgreSQL databases and inspect persisted ClickHouse rows. Record the tested DashHog revision, upstream pin, command and service versions. Distinguish isolated checks from combined runs.
- **Deployment.** Verify [Compose](compose.yaml) and [Helm](deploy/helm/dashhog/) with neither option, each alone and both. Rendering validates configuration. Also exercise live startup, capture, restart, dependency outages, Kafka backlog recovery, removal and rollback. Compare accepted UUIDs against stored rows across crashes. Test upgrades and restores before claiming production readiness.
- **Distribution.** Check [native artifacts and installer](tooling/release/README.md), container and chart in the [release workflow](.github/workflows/release.yml). A manual run rehearses packaging. Tag pushes can publish. Verify downloads and checksums from a fresh machine, and check the deployed [Pages site](.github/workflows/docs.yml) separately. Keep product claims, benchmarks and any introduction video tied to reproducible results.

## Deployment and documentation checkpoint

On 2026-12-31, the integrated Blood build passed 44 tests and all four [native profiles](verify/stack.md) with PostgreSQL and ClickHouse. Checks included restart, credential rejection, tenant isolation, Redis invalidation and recovery, Kafka backlog delivery and worker restart. The [live Compose check](deploy/test.sh) passed on Linux ARM64 with the packaged web bundle. It exercised the anonymous shell, authenticated fallback, asset serving, protected context, browser write checks, capture, ClickHouse outage and persistence. No browser interaction or full upstream product parity is implied by these HTTP checks.

Helm lint and rendering covered the base, Redis, Kafka and combined configurations with bundled and external PostgreSQL. A live Kubernetes rollout still needs verification. The [consumer](analytics/kafka_consume.blood) resumes by owner, topic and partition using ClickHouse event and skipped-offset records. Keep one worker per topic, isolate the plaintext broker, grant the worker ALTER access and retain checkpoint rows. The [partition test](verify/kafka_partitions.py) exercises recovery across a three-partition topic. Test additional failure modes before making delivery guarantees.

The [site checks](website/README.md) covered example consistency, a production Astro build and 407 internal references across nine pages. Check deployed Pages, package visibility and downloadable artifacts independently.
