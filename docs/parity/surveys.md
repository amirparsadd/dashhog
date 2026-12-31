# Surveys

The source pin is PostHog 91bf421c3992a75773e7b2a5194978f76b57fa22. Source paths below are relative to products/surveys/backend.

- `api/survey.py` supplies SurveySerializerCreateUpdateOnly, SurveyFilterSet, SurveyViewSet, SurveyAPISerializer and get_surveys_response. The Blood handlers cover list, create, retrieve, patch, update, delete, launch, stop, question labels, counts, stats, responses and response archives. The SDK projection excludes descriptions, archived surveys, drafts, stopped surveys and external surveys. Launch time, creation time and UUID determine order.
- PostgreSQL stores the survey, generated question IDs and archive membership by team UUID. A single transaction updates each survey and its owned targeting and interaction flags. The flag evaluator handles dismissal and prior-response predicates. Wait periods produce the two upstream targeting groups. Expiry depends on support for the relative is_date_before operator in the shared evaluator.
- `responses/stats.py` and the response cases in `api/test/test_survey.py` supply event aggregation, partial submission grouping, archive exclusion, rate calculations, question labels, score filters and paging. The registered capture pipeline stores survey events in ClickHouse. Counts and statistics use the latest event per submission. Response pages and per-question stats merge partial answers in timestamp and UUID order. Open answers stay out of distributions and unrecognized choices become `<other>`.

## Verification

Run `python3 verify/surveys.py build/dashhog` with the disposable PostgreSQL environment from verify/stack.md. The test starts a native ClickHouse instance and a server. It covers duplicate names, validation, generated IDs, launch idempotence, SDK privacy, flag evaluation and removal, cross-team reads, edits, SDK tokens and captured events, archives, pagination, restart, merged partial abandonments, score filters, counts, rates and distribution privacy.

The passing development build used a scratch copy of analytics with survey_migrate, survey_api and survey_sdk registered in the router. It excluded the unfinished HogQL module. The shared router and personal-key scopes are separate integration work. Rerun on the integrated binary. In particular, response lists require query:read alongside survey:read, and explicit targeting flag edits require feature_flag:write alongside survey:write.

## Remaining differences

- The workspace creator uses bootstrap user ID 1. Resource-level permissions, approvals, audit history, existing targeting flag adoption, linked insights, action expansion and cross-project duplication are incomplete.
- Search uses exact substring matching. Rich HTML is rejected conservatively. Full sanitizer, appearance defaults, translations, recurring iteration scheduling, sampling, response limits, hosted external forms and AI endpoints are incomplete.
- Statistics use distinct IDs without person merges. Relative month windows, translated choice folding, legacy answer formats and all upstream validation and error shapes need further comparison. Per-question statistics run a separate aggregation per question. Large workloads and queued ingestion have not been benchmarked here.
