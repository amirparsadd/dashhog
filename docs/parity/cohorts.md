# Cohorts

PostHog revision `91bf421c3992a75773e7b2a5194978f76b57fa22` supplies the serializer, filter validation, dependency checks and view actions in `posthog/api/cohort.py`. The scenarios in `verify/cohorts.py` adapt cases from `posthog/api/test/test_cohort.py` and exercise capture and SDK evaluation over HTTP.

## Implemented subset

- The projects and environments cohort routes support create, list, detail, update, soft delete, member pages and static add/remove actions. List filters include name substring, static/dynamic type, basic payloads and hiding direct behavioral criteria. Member pages support search and person properties.
- PostgreSQL stores definitions and static person UUIDs. An explicit empty UUID array creates an empty cohort. A static cohort created from criteria takes a snapshot. Dynamic criteria evaluate at read time against the selected team's current persons. Legacy property groups become OR of AND groups.
- Nested AND/OR, negation, the person API's property operators, cohort references and inverse membership share one evaluator. Writes check references against the current team and reject cycles. Depth limits bound recursion.
- ClickHouse supplies timestamps for event names in the team's active dynamic criteria and pending snapshots. Performed, not performed and count comparisons support rolling minute through year windows. The evaluator combines aliases from the scoped person table. Flag requests restrict event reads to the current actor's aliases and merge request overrides with stored properties. The existing rollout matcher consumes the resolved condition.

## Static membership and CSV

The form decoder and CSV reader in `analytics/cohort_csv.blood` follow `CohortSerializer._parse_csv_ids` and the editor’s `createCohortFormData`. POST accepts a `csv` file alongside repeated `_create_static_person_ids` fields. PATCH accepts a file by itself. Each import adds the matching people to the existing set. Repeating an upload leaves membership unchanged. The manual add and create lists each allow 1,000 UUIDs per request, matching `DEFAULT_COHORT_INSERT_BATCH_SIZE` in `products/cohorts/backend/models/cohort.py`.

Multi-column files prefer person UUIDs over distinct IDs, then email. The parser recognizes exported `Person .id` headers, a UTF-8 BOM, escaped quotes and embedded newlines. Single-column files default to raw distinct IDs unless the first cell names a person ID or email column. Empty cells and rows missing the selected column are skipped. The limit from `posthog/settings/cohorts.py` counts one million nonempty identifiers before deduplication.

The existing cohort migration installs `dashhog.cohort_import`. It matches team-scoped UUIDs, distinct ID aliases or exact email properties in PostgreSQL. Unmatched identifiers add nobody. Parsing finishes before the write, and a single SQL statement combines membership and metadata. Static edits cannot replace stored criteria.

## Verification

Run `python3 verify/cohorts.py build/dashhog` with the native [stack prerequisites](../../verify/stack.md) to start isolated databases and the integrated binary. Alternatively run `python3 verify/cohorts.py` against a disposable direct-ingest instance with the same environment as `verify/persons.py`. It creates persons, cohorts, a flag and a second project. Tests cover live counts, snapshots, deduplicated and idempotent edits, paged search, cycles, cross-project lookups, identical distinct IDs across teams, threshold changes and flag overrides. Multipart regressions cover identifier precedence, mixed manual and file input, repeated PATCH, invalid UTF-8, broken quoting, row and batch limits, unchanged metadata after rejection and foreign UUIDs. The integrated run passed with PostgreSQL 15.12 and ClickHouse 27.1.1.2710.

## Remaining differences

- Imports run synchronously in memory. Upstream queues work and uses ClickHouse for email lookup. The shared HTTP limit of 8 MiB including multipart framing takes precedence over the upstream 20 MiB file limit. CSV fields are bounded at 131,072 bytes. Malformed quotes are rejected more strictly than Python’s default CSV reader. The multipart decoder targets the editor’s form fields and CRLF framing.
- No CSV export, query or feature-flag population, workflow dependencies, activity or calculation history, realtime backfills, lifecycle criteria, actions, event-property filters or explicit date ranges. Behavioral evaluation is synchronous and does not implement upstream targeting rollout gates.
- Metadata, validation errors, creator fields, dependency locks and search ranking differ. Pagination URLs are relative. Static UUIDs do not migrate on identity merges. Concurrent reference edits can race the pre-write cycle check. Evaluation also bounds recursion.
- Reading matching timestamps and evaluating live counts can be expensive on large projects. No scale or latency claims follow from the integration fixture. A production port still needs bounded aggregation and materialized membership.
