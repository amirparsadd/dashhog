# Event definitions

The baseline is PostHog `91bf421c3992a75773e7b2a5194978f76b57fa22`. The port follows `posthog/api/event_definition.py`, `posthog/api/tagged_item.py`, `posthog/taxonomy/definition_search.py` and `products/event_definitions/backend/models/event_definition.py`. The HTTP suite adapts cases from `posthog/api/test/test_event_definition.py`.

## Integration

- Append `${event_definition_migrations()}` after cohort migrations in the PostgreSQL bootstrap transaction. Only the team and project tables are prerequisites. Tags are stored as `text[]`. Property definitions can migrate independently.
- Call `event_definition_ingest(server.pg, uuid, enriched)?` after person ingestion in shared direct and Kafka persistence. Each batch groups names before upsert on `(coalesce(project_id,team_id),name)`. Manual timestamps start null. The first batch supplies the earliest event time for creation and the latest for last seen. Later batches only advance last seen. Replays preserve UUIDs, tags and primary properties. Renaming or deleting a definition frees its former name for future capture. A failed ClickHouse insert can leave a definition visible before the retry.
- Register `event_definition:read` and `event_definition:write` for personal keys. Map `event_definitions` to `event_definition` for both projects and environments. Require read for GET and write for mutations. Dispatch `event_definition_api(server, req)` before generic queries after authentication, membership checks and path normalization. Both database entry points use DNS, network, polling, clock and random capabilities. Map propagated `std.Malformed` to 503.
- Under either collection prefix, GET and POST list and create. UUID detail supports GET, PATCH, PUT and DELETE. GET actions include `by_name` and `primary_properties`. POST `bulk_update_tags` supports add, remove and set. Other projects' IDs are skipped as missing. OSS metadata writes reject description, verified and hidden. Enforcement stays at allow.

## Verification and limits

Run `python3 verify/event_definitions.py build/dashhog` with the native stack prerequisites. The suite exercises project isolation, shared environments, legacy null project IDs, scoped keys, duplicate capture and replay after edits, restart, primary properties, tag operations, search, type and stale filters, ordering and paging past a capped count. The large fixture uses 50,001 generated rows.

Pagination uses relative links. Fuzzy fallback uses padded word trigrams in SQL and may differ from pg_trgm for Unicode and large projects. Query usage, metrics, usage ordering, feature-gated stale-only filtering, schema rejection, generated SDK code, stop-ingesting filters, enterprise actions, Scout permissions, activity logs and shared tag catalog cleanup are outside this port. Capture skips names longer than 400 characters. Existing ClickHouse history is not backfilled. The suite covers direct capture through the shared persistence hook and does not run Kafka.
