# Experiments

The source pin is PostHog 91bf421c3992a75773e7b2a5194978f76b57fa22. Paths below are relative to products/experiments/backend.

- presentation/serializers.py supplies the split_percent precedence, case normalization of control, configuration echo rules and running-edit opt-in.
- experiment_service.py supplies DEFAULT_VARIANTS, draft flag creation, linking, launch, pause, resume, end, reset, ship_variant and conditional archive/unarchive. PostgreSQL locks the experiment before the flag. Changes to both commit together.
- presentation/views.py and presentation/list_filters.py supply the action routes and list filters. The implementation covers name/key search, status, limit and offset.
- hogql_queries/experiment_query_runner.py supplies the team lookup, configured arm ordering, exclusions, missing-arm fill and baseline split. The Blood query aggregates first exposures and subsequent events by actor in ClickHouse. It excludes actors seen in multiple arms. PostgreSQL joins the aggregates to the configured variants. GET experiments/{id}/results/ is a DashHog convenience route for one stored metric. POST query/ accepts an ExperimentQuery with an explicit metric.

## Verification

Run `python3 verify/experiments.py build/dashhog` with the disposable PostgreSQL environment described in verify/stack.md. The test starts ClickHouse and a native server. It creates two projects with identical flag keys, checks foreign reads and writes, and includes a foreign exposure that would change the result if team filtering failed. It also exercises invalid splits, draft edits, restart, flag evaluation, repeated conversions, multi-arm exclusion, thresholds, property filtering, a conversion window, winner shipping and archive recovery.

The passing development build used a copy of analytics with experiment_migrate and experiment_api registered before the dashboard handler. Unfinished HogQL and survey files were excluded. The shared server and personal-key scope changes belong to the server integration owner. Re-run the suite on the integrated binary.

## Remaining work

ExperimentQuery returns sample counts, sums and sums of squares for event counts and unique conversions. It does not compute significance, confidence intervals, Bayesian probabilities or method-specific validation. Custom exposure rules, group attribution, breakdowns, warehouse metrics, funnels, ratios, quantiles, retention, CUPED, historical series and precomputation remain open. Other gaps include approval workflows, rule-linked flags, frozen cohorts, holdouts, saved metrics, duplication, activity, exact serializer validation, complete list filtering and SDK experiment metadata. Do not treat raw aggregates as a decision about a winner.
