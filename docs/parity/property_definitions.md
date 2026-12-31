# Property definitions

The source is PostHog OSS at `91bf421c3992a75773e7b2a5194978f76b57fa22`. The API follows `posthog/taxonomy/property_definition_api.py`, `query_usage.py`, `property_examples.py` and the model in `products/event_definitions/backend/models/property_definition.py`. Capture follows `rust/property-defs-rs/src/types.rs` and `batch_ingestion.rs`. Regenerate the embedded labels, virtual properties and exclusions from the pinned checkout with `python3 verify/property_definitions.py --taxonomy .reference/posthog`.

## Integration contract

The integration owner wires the following calls in shared files.

1. Append `${property_definition_migrations()}` after `${cohort_migrations()}` in the PostgreSQL bootstrap transaction. The ingestion function uses the group mappings installed by `group_migrate` at runtime.
2. In `persist_events` call `property_definition_ingest(server.pg, uuid, enriched)?` after `person_ingest`, before the ClickHouse insert. The UUID is the resolved event owner, including on the Kafka worker. A PostgreSQL failure aborts delivery before advancing the checkpoint.
3. Dispatch `property_definition_api(server, req)` alongside `annotation_api` after scope selection. Return a handled `PgResponse`, continue on `.None` and return 503 on `std.Malformed`. The handler and ingestion hook need DNS, network, polling, clock and random capabilities.
4. Allow `property_definition:(read|write)` when validating personal keys. After extracting `resource` in `key_permitted`, use `if resource=="property_definitions" { return property_definition_permitted(scopes,req) }`. Use the normalized request including its query string.
5. Call `property_definition_track(server,req.body)` once per successful generic query, both on a Redis hit before returning the cached response and after a successful uncached execution. It uses the same capabilities and ignores tracking failures.
6. With the tag module from `60b6ee40`, run `tag_definition_migrate(pg)?` after `annotation_migrate(pg)?`, once both definition tables exist. Dispatch `tag_definition_api` before dashboards. The migration attaches its normalization and assignment triggers to both UUID tables and backfills existing tags. The bulk action is part of the existing property handler and migration. It requires no additional registry entry.

Both `/api/projects/{id}/property_definitions/` and `/api/environments/{id}/property_definitions/` accept these operations.

| Request | Required personal key scopes |
| --- | --- |
| GET collection, GET UUID, GET `seen_together/`, POST `usage_metrics/` | `property_definition:read` |
| GET collection including `example_values` | `property_definition:read` and `query:read` |
| PUT, PATCH or DELETE UUID | `property_definition:write` |
| POST `bulk_update_tags/` | Admin or authenticated session only. Personal keys, including wildcard keys, receive 403. |

## Behavior

- Capture discovers event keys, person setters and indexed group properties. A batch resolves duplicate definitions before insertion. Later deliveries fill unknown types and preserve established types, IDs and tags. Feature flag properties do not create event associations. Session definitions can be read from storage.
- The effective project is `coalesce(project_id,team_id)`. Both list and detail use that scope. Usage and captured examples belong to the selected team. The project, name, type and group index form the unique key. Event associations survive definition deletion.
- Lists support exact names, exclusions, core filtering, literal multi-term name and alias search, tags, numerical and flag filters, event association, usage ordering and pagination. The default limit is 100 and the maximum is 1,000. Virtual rows count toward the total and appear after stored rows on the last page. As in the pinned query, `is_numerical=false` filters only virtual rows. The list takes JSON-encoded `event_names`, while `seen_together` takes repeated parameters.
- The `include=example_values` option reads up to three distinct sorted values per key from the last seven days in ClickHouse. An unavailable examples query leaves the field null. PostgreSQL stores daily query counts. The usage metrics action accepts 1–100 identities and caches each result for 24 hours.

## Bulk tags and the project catalog

The pinned property view inherits `TaggedItemViewSetMixin.bulk_update_tags` from `posthog/api/tagged_item.py`. Its default serializer accepts integers even though property IDs are UUIDs. This port uses the UUID variant from the same file, following the event-definition API. The property view has no personal-key opt-in for this action.

POST accepts `ids` with 1–500 UUIDs, `action` of `add`, `remove` or `set`, and up to 100 tag names of 1–255 characters. Only `set` accepts an empty list. The number of submitted IDs multiplied by the number of distinct normalized tags cannot exceed 10,000. The response includes sorted tags for each updated object and the same skipped reason for inaccessible and missing IDs. The response lists each unique ID once.

Property edits take the root team's row and advisory locks before changing tag arrays or deleting a definition. Catalog triggers maintain typed assignments and collect tags after their final use. The catalog handles name changes and merges in the same transaction across event and property arrays. Enable `tag-management` in `PERSISTED_FEATURE_FLAGS` for the session-gated management endpoints. Without the tag module, inline property tags still work independently.

## Verification

Run `python3 verify/property_definitions.py build/dashhog` on an integrated binary with the [native stack prerequisites](../../verify/stack.md). Setting `REDIS_SERVER` or `KAFKA_SERVER_START` also exercises the corresponding private services. The tests adapt `posthog/api/test/test_property_definition.py` to HTTP, including the pagination checkpoints, alias searches, group indices, virtuals, query validation, permissions, usage fixtures and examples. They also cover retries, restart, environment URLs, sibling projects and a ClickHouse outage.

Pass `--tag-catalog` to require both the event and tag migrations. When present, the suite always exercises both real definition APIs. Cases adapted from `test_tagged_item.py`, `test_event_definition.py` and `test_tag_definition.py` cover bulk validation, shared child environments, cross-project isolation, rename, merge preview, deduplication, forced rollback and orphan cleanup.

## Remaining differences

- No enterprise metadata, field-level restrictions, per-object tag permissions, warehouse sync, activity log or analytics notifications. The OSS serializer returns stored warehouse provenance. Session discovery and backfills of historical events are outside the ingestion hook.
- PostgreSQL writes run synchronously before ClickHouse. A failed ClickHouse write can leave a definition. Replaying a deleted or renamed property can discover it again. The date detector approximates RFC parsing. The HTTP errors and relative pagination links differ from Django.
- Usage tracking extracts supported structured filters, selects, math, breakdowns and simple HogQL property tokens on the generic query path. It lacks upstream query metadata, scene suppression, background and saved insight tracking. Counts use local calendar days. Previous-period totals include the entire final day. The cache uses an unlogged PostgreSQL table. Daily history has no automatic retention job.
- Lists use the server's PostgreSQL timeout and exact counts. They omit replica selection and the large-project query planner. Examples scan team events instead of a preaggregated values table. These tests do not establish production throughput.
