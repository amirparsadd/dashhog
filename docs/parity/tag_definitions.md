# Project tags and tag definitions

Pinned to PostHog `91bf421c3992a75773e7b2a5194978f76b57fa22` in [posthog.rev](../../verify/posthog.rev). The source routes are in `posthog/api/rest_router.py`. The two viewsets are in `posthog/api/tagged_item.py` and `posthog/api/tag_definition.py`. Assignment and mutation behavior follows `posthog/models/{tag,tagged_item}.py` and `posthog/tag_management.py`.

## Integration

In `serve`, call `tag_definition_migrate(pg)?` after `annotation_migrate(pg)?` and any event and property definition migrations, before accepting requests or starting a worker. This wrapper reads `PERSISTED_FEATURE_FLAGS` and runs `tag_definition_migrations(persisted)` in a transaction under the startup lock with the dashhog search path. It needs Env plus the PostgreSQL capabilities. The SQL fragment `tag_definition_migrations()` also works independently with the persisted flag off. Running it only during initial bootstrap misses resource tables created later on a fresh install.

Dispatch in `scoped_route` after authentication, session CSRF, tenant normalization and personal-key checks, before `dashboard_api`. The handler needs Dns, Net, Poll, Clock and Random. It returns `.None` on unrelated paths and propagates `std.Malformed` for dependency failures.

```blood
let tags = tag_definition_api(server, req) ?? return reply(fd, 503, "{}")?
if tags is .Some(res) { return reply(fd, res.status, res.body)? }
```

Keep the personal-key scope registry unchanged. Both project viewsets use `INTERNAL`. The handler also rejects personal keys on bulk operations, including wildcard keys. Management requires a valid admin or owner session. An installation bearer token alone cannot manage definitions.

| Path under /api/projects/{project}/ | Methods | Behavior |
| --- | --- | --- |
| `tags/` | GET | Sorted names including system tags. Supplying `search`, even empty, switches to paginated substring matching. |
| `tag_definitions/` | GET | Paginated ID, name and usage count. Excludes `project-group:` names. Search terms must all match. Ordering accepts name and usage_count with a leading minus for descending order. |
| `tag_definitions/{uuid}/` | GET, PATCH, DELETE | Read by ID, rename with a normalized unique name, or delete an unused tag. |
| `tag_definitions/{uuid}/merge_preview/` | GET | Takes `target_id` in the query. Counts source, destination and shared objects. |
| `tag_definitions/{uuid}/merge/` | POST | Takes `target_id` in JSON. Recomputes overlap under lock, moves assignments and removes the source. |
| `dashboards/bulk_update_tags/`, `insights/bulk_update_tags/` | POST | Add, remove or set tags using current assignments. Reports inaccessible and missing IDs together. |

The two tag routes have no environment alias. Page size defaults to 100 and caps at 100. Unsupported methods, including creating a definition directly, return 405. A successful delete returns 204. Invalid changes return 400, missing or hidden definitions return 404, and mutation limits return 429.

## Rollout and persistence

For a self-hosted deployment, include `tag-management` in comma-separated `PERSISTED_FEATURE_FLAGS` on every process sharing the database. The startup wrapper writes the setting into the SQL access function, so the last process to migrate determines the shared setting. Without the persisted flag, the local equivalent of a positive rollout decision is an enabled row in `dashhog.tag_management(environment_id, enabled)`. Missing or disabled entries return 404. The optional `X-PostHog-Environment-Id` must belong to the requested project even with the persisted flag on. Reads remain available after 30 mutation attempts per minute or 300 per hour for a user in a project.

PostgreSQL stores definitions in `dashhog.posthog_tag` and assignments in `dashhog.posthog_taggeditem`. A project ID, content type and object key distinguish resources with identical integer or UUID keys. Triggers synchronize dashboard and insight JSON arrays, experiment document tags and optional `posthog_eventdefinition` and `posthog_propertydefinition` tables with UUID id, bigint team_id and text[] tags. They backfill existing rows when first attached. No event-property join table is needed. Soft deletion retains assignments. Replacing tags collects only newly detached orphans.

Rename and merge serialize with assignment changes using the root team's advisory lock. They update resource arrays in the same transaction. The 10,000-assignment cap applies to the source of a merge or a rename that changes its name. Preview and a no-op rename remain available above the limit.

## Verification

With the disposable setup in [stack.md](../../verify/stack.md) and the two integration calls above, run `python3 verify/tag_definitions.py build/dashhog`. The [HTTP suite](../../verify/tag_definitions.py) adapts cases from `posthog/api/test/test_tagged_item.py`, `posthog/api/test/test_tag_definition.py` and `posthog/test/test_tag_management.py`. It uses real login cookies, project and resource writes, a forced mid-merge database failure, a merge blocked behind an uncommitted assignment, restart, and same-ID objects of different types. In a standalone build it creates minimal event and property tables in the disposable database to exercise UUID backfill and propagation. Recheck those paths with actual event and property API writes in an integrated build.

## Remaining differences

- The shared project selector hides ordinary members with 404 before dispatch. Upstream denies definition access with 403 and allows project members to list names.
- Local rollout rows replace remote user and group targeting. Frontend bootstrap flags, activity logs, per-object access controls and other taggable models are outside this module.
- Pagination links are relative. Full DRF error metadata, OPTIONS, HEAD handling by shared middleware, search quoting and Unicode case and whitespace behavior can differ. The database collation determines normalization and ordering.
- Bulk routes here cover project dashboards and insights. Other resource-specific bulk endpoints and the remaining upstream concurrent-writer scheduling tests remain open.
