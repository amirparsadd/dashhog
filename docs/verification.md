# Verifying the DashHog backend

## Upstream baseline

[PostHog `91bf421c3992a75773e7b2a5194978f76b57fa22`](https://github.com/PostHog/posthog/tree/91bf421c3992a75773e7b2a5194978f76b57fa22) is the original source revision. [The pin](../verify/posthog.rev) drives the sparse reference checkout and the inventory. Keep local changes out of that checkout.

## Prerequisites

Build with [Blood 0.0.26](https://github.com/anomalyco/blood/releases/tag/v0.0.26) on PATH and Clang 16+. The verification scripts also use Git, Node 24+ and npm. If the compiler is unpacked in `.reference/toolchain`, use `export PATH="$PWD/.reference/toolchain:$PATH"` from the repository root.

## Verify the port

```sh
(cd analytics && blood test && blood check && blood lint)
npm ci --prefix verify --ignore-scripts
node verify/run.cjs
node verify/inventory.mjs
sh verify/clickhouse.sh
```

- **Fixtures.** The runner fetches a clean shallow checkout into `.reference/posthog` when absent. It freezes the upstream [fixture helpers](https://github.com/PostHog/posthog/blob/91bf421c3992a75773e7b2a5194978f76b57fa22/playwright/utils/test-data.ts) and checks 38 pageviews, browser totals, four stickiness expectations, UTC boundaries and repeated events against the standalone Blood probe.
- **Inventory.** The check reads the complete Git tree at the pin, including paths omitted by sparse checkout. Review port status and upstream changes before running `node verify/inventory.mjs --write` to regenerate the report.
- **SDK and restart.** The wrapper requires Docker and provisions disposable PostgreSQL and ClickHouse containers. The [restart runner](../verify/restart.mjs) uses three separate PostgreSQL databases for the primary, stickiness and v1 fixtures. It starts its own binary, sends the upstream pageviews plus an unrelated event through `posthog-node@5.11.0`, checks daily buckets, browser properties, workspace identity and the total, kills the process with SIGKILL and repeats the query after restart. It also checks wrong-token and malformed-batch rejection, a gzip upload after restart and the upstream stickiness fixture in a fresh store. This SDK uses uncompressed legacy `/batch/` capture.
- **Capture v1.** A separate store receives a pageview from `posthog-node@6.13.6` via `/i/v1/analytics/events`. The [v1 checks](../verify/capture-v1.mjs) exercise missing and unknown credentials, mixed valid and invalid timestamps, duplicate UUIDs within a batch and per-event results. EventsQuery reads back the accepted UUIDs, properties and SDK version across cursor pages before and after restart. These checks cover uncompressed analytics requests. AI events, quota decisions, the distributed sink and network retry behavior remain unverified.

## Pull request and main CI

[DashHog CI](../.github/workflows/ci.yml) runs with read-only repository access. The backend job verifies the Blood archive on every cache hit, checks the pinned reference and inventory, then runs all four [native profiles](../verify/stack.md) against a job-local PostgreSQL service and disposable native processes. The website job checks examples, builds and validates internal links.

The image job reuses the compiled frontend only when the Git trees for web, frontend tooling and branding and the upstream revision file match. A cold cache runs the package workflow's frontend build script. CI checks the asset checksums and builds and inspects a local Docker image without publishing it. Publishing stays in the existing deployment and release workflows.

Follow the [backend integration contract](backend-contract.md) for branch ownership, shared interfaces and the decision log.
