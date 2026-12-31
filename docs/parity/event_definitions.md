# Event definitions

The baseline is PostHog `91bf421c3992a75773e7b2a5194978f76b57fa22`. The port follows `posthog/api/event_definition.py`, `posthog/api/tagged_item.py`, `posthog/taxonomy/definition_search.py` and `products/event_definitions/backend/models/event_definition.py`. The HTTP suite adapts cases from `posthog/api/test/test_event_definition.py`.

## Integration

- Append `${event_definition_migrations()}` after cohort migrations in the PostgreSQL bootstrap transaction. Only the team and project tables are prerequisites. Tags are stored as `text[]`. Property definitions can migrate independently.
- Call `event_definition_ingest(server.pg, uuid, enriched)?` after person ingestion in shared direct and Kafka persistence. Each batch groups names before upsert on `(coalesce(project_id,team_id),name)`. Manual timestamps start null. The first batch supplies the earliest event time for creation and the latest for last seen. Later batches only advance last seen. Replays preserve UUIDs, tags and primary properties. Renaming or deleting a definition frees its former name for future capture. A failed ClickHouse insert can leave a definition visible before the retry.
- Register `event_definition:read` and `event_definition:write` for personal keys. Map `event_definitions` to `event_definition` for both projects and environments. Require read for GET and write for mutations. Dispatch `event_definition_api(server, req)` before generic queries after authentication, membership checks and path normalization. Both database entry points use DNS, network, polling, clock and random capabilities. Map propagated `std.Malformed` to 503.
- Under either collection prefix, GET and POST list and create. UUID detail supports GET, PATCH, PUT and DELETE. GET actions include `by_name` and `primary_properties`. POST `bulk_update_tags` supports add, remove and set. Other projects' IDs are skipped as missing. OSS metadata writes reject description, verified and hidden. Enforcement stays at allow.

## Query usage and metrics

Call `event_definition_track(server, req.body)` alongside `property_definition_track(server, req.body)` before returning a successful Redis hit and after successful query execution on a miss. Skip rejected and failed queries. Tracking has the database capabilities above and handles failures internally. The existing migration function creates the usage table and indexes.

The port follows `posthog/taxonomy/query_usage.py` and `posthog/hogql_queries/utils/event_usage.py`. PostgreSQL stores timestamps by team and event name, including for queries referencing unseen names. It trims records older than 68 days in batches on subsequent writes. The shared definition ID does not merge environments' counts. The GET detail action `{uuid}/metrics/` requires `event_definition:read` and returns a rolling 30-day count without upstream's 24-hour cache.

List and UUID detail expose nullable `query_usage`. Request `include=query_usage` for 30 calendar days in the team timezone, including today. Detail includes a previous total only when the team has tracking evidence in the week before that window. Usage ordering and `only_stale` are enabled locally without the upstream rollout flag. Usage ties break by name and pagination continues past the count cap.

Tracking deduplicates up to 50 names from event queries, event nodes, funnel exclusions, retention entities and simple HogQL event equality predicates with literals or bound values. The extractor does not reproduce full upstream AST metadata, variable substitution or query warming detection. Definition scenes in the resolved query's tags are excluded. There is no ClickHouse app_metrics2 import or upstream usage ordering memory guard.

## Schema management

The OSS views in `posthog/api/schema_property_group.py` and `posthog/api/event_schema.py` both use the event definition scope. In the personal-key dispatcher map `schema_property_groups` and `event_schemas` to `event_definition` alongside `event_definitions`. The existing handler and bootstrap registration include both collections under project and environment URLs.

- Schema property groups support list, create, retrieve, update, partial update and delete. Each group has a team-unique name, optional description, creator, linked event summaries and name-ordered properties. Omit properties to retain them. Supplying the array replaces all children atomically with new IDs. Property names allow special characters and up to 200 characters. Types are String, Numeric, Boolean, DateTime, Array and Object.
- Event schemas support list, create, update, partial update and delete. The upstream viewset omits individual GET. Filter the list by `event_definition`. Writes take `event_definition` and `property_group_id`. The response embeds the property group. Both references must belong to the selected team. The database enforces unique pairs and cascades deletions.
- Group management is team-local even when two environments share definitions. The SDK reads eligible schemas across their project. The HTTP tests adapt `posthog/api/test/test_schema_property_group.py` and exercise this boundary, scoped keys, invalid input, transaction rollback, replacement, deletion and restart. Error wording and type coercion can differ from DRF.

## SDK generation

The pinned `posthog/api/event_definition.py` exposes GET actions `typescript`, `golang` and `python` under the event definition collection with `event_definition:read`. These actions are outside the enterprise serializer branch. The templates and type mappings follow `posthog/api/event_definition_generators/`. TypeScript accepts `sdk=posthog-js` (default) or `none`. Go accepts `sdk=posthog-go` (default) or `posthog-go-v2`. Python omits the SDK field.

The query includes project-local core events from `posthog/taxonomy/taxonomy.py` and non-system events linked to a schema. Verified metadata is unavailable in this OSS deployment. Generation telemetry is omitted. Properties from multiple groups are flattened in deterministic name order, which can differ from upstream group iteration. The schema hash covers sorted names, types, both requiredness flags, version and the non-default Go SDK. The timestamp only affects content.

The verification suite creates all SDK schemas through the management APIs. It combines the pinned Go and Python API fixtures with the TypeScript optional and escaped-name cases and extra identifier collisions. For each of five SDK variants it compares empty and populated schema hashes plus SHA-256 of the entire generated module after normalizing only its timestamp. Reference digests came from the pinned generator methods run with in-memory records and compact sorted JSON for the hash input. Python output is syntax-checked. Matching upstream output does not guarantee that every identifier combination compiles.

## Verification and limits

Run `python3 verify/event_definitions.py build/dashhog` with the native stack prerequisites. Add `--kafka --redis` to check deferred worker delivery, replay and cache hits with disposable services. The suite exercises project isolation, shared environments, legacy null project IDs, scoped keys, duplicate capture and replay after edits, restart, primary properties, tag operations, search, type and stale filters, ordering and paging past a capped count. The large fixture uses 50,001 generated rows.

Pagination uses relative links. Fuzzy fallback uses padded word trigrams in SQL and may differ from pg_trgm for Unicode and large projects. Schema rejection, stop-ingesting filters, enterprise actions, Scout permissions, activity logs and shared tag catalog cleanup are outside this port. Capture skips names longer than 400 characters. Existing ClickHouse history is not backfilled.
