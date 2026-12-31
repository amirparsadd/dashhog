// Reviewed mappings, checked against the exact upstream Git tree by inventory.mjs.
// A local regression exercises a behavior, never a whole product or a Python test suite.
export const cases = [
    ['rust/capture', 'POST /capture, /batch, /e, /engage', 'rust/capture/src/v0_request.rs', 'rust/capture/tests/events.rs', 'capture', 'restart.mjs', 'Node SDK v5, UTC buckets, forced restart', 'Additional SDKs, replay payloads and quota rules'],
    ['rust/capture', 'POST /i/v1/analytics/events', 'rust/capture/src/v1/analytics/router.rs', 'rust/capture/tests/v1_http_integration.rs', 'capture_v1', 'capture-v1.mjs', 'SDK v6, accepted and invalid event outcomes', 'AI routing and exact retry behavior across all sinks'],
    ['posthog/api', 'organizations, projects, environments', 'posthog/api/project.py', 'posthog/api/test/test_project.py', 'postgres_scope', 'projects.py', 'Project creation, membership, switching, isolation and deactivation', 'SSO/SAML/OIDC, 2FA and service accounts (invites, members, signup, reset and verification are ported)'],
    ['posthog/api', 'personal_api_keys', 'posthog/api/personal_api_key.py', 'posthog/api/test/test_personal_api_keys.py', 'postgres_keys', 'projects.py', 'Project restrictions, key rotation and revocation', 'Service accounts and the complete upstream scope catalog'],
    ['posthog/api', 'persons', 'posthog/api/person.py', 'posthog/api/test/test_person.py', 'person_api', 'persons.py', 'Identity merges, aliases, property precedence, replay and project isolation', 'Full historical merge and deletion semantics'],
    ['posthog/api', 'cohorts', 'posthog/api/cohort.py', 'posthog/api/test/test_cohort.py', 'cohort_api', 'cohorts.py', 'Static and nested membership, predicates, flag targeting and project isolation', 'Warehouse cohorts and full behavioral predicate set'],
    ['products/annotations', 'annotations', 'products/annotations/backend/presentation/views/annotation.py', 'products/annotations/backend/tests/api/test_annotation.py', 'annotation_api', 'annotations.py', 'Parent visibility, organization scope, filters, restoration, scoped keys and restart', 'Object ACLs, service accounts, activity logging, change feed and exact serializer errors'],
    ['products/dashboards', 'dashboards, dashboard_tiles', 'products/dashboards/backend/presentation/views/dashboard.py', 'products/dashboards/backend/tests/api/test_dashboard.py', 'dashboard_api', 'dashboard.py', 'Tiles, text, placement, rollback, project isolation and restart', 'Widgets, sharing and templates'],
    ['products/product_analytics', 'insights', 'products/product_analytics/backend/presentation/insight.py', 'products/product_analytics/backend/tests/api/test_insight.py', 'saved_insight', 'dashboard.py', 'Saved queries, display wrappers and dashboard execution', 'Every serializer option and optimized output'],
    ['products/feature_flags', 'feature_flags and POST /flags', 'products/feature_flags/backend/api/feature_flag.py', 'products/feature_flags/backend/api/test/test_feature_flag.py', 'feature_flags', 'feature_flags.py', 'SDK v5 and v6, variants, payloads and persistence', 'Full upstream dependency handling and evaluation contexts'],
    ['products/experiments', 'experiments and ExperimentQuery', 'products/experiments/backend/presentation/views.py', 'products/experiments/backend/test/test_presentation_api.py', 'experiment_api', 'experiments.py', 'Launch, results, variants, activity transitions and exposure isolation', 'Complete statistical engine and warehouse metrics'],
    ['products/surveys', 'surveys and GET /api/surveys', 'products/surveys/backend/api/survey.py', 'products/surveys/backend/api/test/test_survey.py', 'survey_api', 'surveys.py', 'Targeting, SDK projection, response archives and isolation', 'External survey distribution and all question types'],
    ['posthog/hogql_queries', 'EventsQuery', 'posthog/hogql_queries/events_query_runner.py', 'posthog/hogql_queries/test/test_events_query_runner.py', 'events_query', 'grouped.mjs', 'Event filters and timestamp/UUID cursor pagination', 'General expressions and joins'],
]
for (const [kind, local, test, scope, gap] of [
    ['trends', 'grouped_queries', 'grouped.mjs', 'UTC totals, active windows and cumulative distincts', 'Formulae and breakdown combinations (project-timezone bucketing is ported)'],
    ['stickiness', 'grouped_queries', 'grouped.mjs', 'Interval counts and cumulative buckets', 'All identity and filter modes'],
    ['retention', 'retention', 'grouped.mjs', 'Daily recurrence, thresholds and matrix values', 'Alternative cohorts and interval modes'],
    ['lifecycle', 'lifecycle', 'journeys.mjs', 'Lifecycle states and UTC interval boundaries', 'Person creation history (local timezones and week-start are ported)'],
    ['funnels', 'funnels', 'journeys.mjs', 'Ordered, strict and unordered steps, repeated events, exclusions and breakdowns', 'All optional-step and attribution combinations'],
    ['paths', 'paths', 'journeys.mjs', 'Path edges and repeated events', 'Every sessionization and wildcard rule'],
]) {
    const dir = 'products/product_analytics/backend/hogql_queries/' + kind
    cases.push(['products/product_analytics', kind, dir + '/' + kind + '_query_runner.py', dir + '/test/test_' + kind + '_query_runner.py', local, test, scope, gap])
}
