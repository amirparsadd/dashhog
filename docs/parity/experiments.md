# Experiments

The source pin is PostHog 91bf421c3992a75773e7b2a5194978f76b57fa22. Paths below are relative to products/experiments/backend.

- presentation/serializers.py supplies the split_percent precedence, case normalization of control, configuration echo rules and running-edit opt-in.
- experiment_service.py supplies DEFAULT_VARIANTS, draft flag creation, linking, launch, pause, resume, end, reset, ship_variant and conditional archive/unarchive. PostgreSQL locks the experiment before the flag. Changes to both commit together.
- presentation/views.py and presentation/list_filters.py supply the action routes and list filters. The implementation covers name/key search, status, limit and offset.
- hogql_queries/experiment_query_runner.py supplies the team lookup, configured arm ordering, exclusions, missing-arm fill and baseline split. The Blood query aggregates first exposures and subsequent events by actor in ClickHouse. It excludes actors seen in multiple arms. PostgreSQL joins the aggregates to the configured variants. The integrated query reads `events_with_people` so linked identifiers resolve to one actor. `GET experiments/{id}/results/` retains the raw aggregates for one stored metric. `POST query/` requires an explicit metric for `ExperimentQuery`.

## Inference for event means

`hogql_queries/utils.py` and `../stats/{shared,bayesian,frequentist}` define the comparison of each included variant with the baseline. The baseline comes from `stats_config.baseline_variant_key`, then `control` if present, then the first included variant. An explicitly requested baseline outside the included arms returns HTTP 400 with `no_data`. An included arm without exposures gets zero aggregates.

| Experiment setting | Output |
| --- | --- |
| Missing or unknown method, or `bayesian` | Flat-prior Gaussian `chance_to_win` and `credible_interval`. Significance means probability above `bayesian.ci_level` or below its complement. Default level is 0.95. |
| `method: frequentist` | Two-sided Welch `p_value` and `confidence_interval`. Significance means p below `frequentist.alpha`, which defaults to 0.05. |
| Frequentist with `frequentist.sequential_testing_enabled` | Sequential p-value and confidence sequence using the combined sample count. The default `sequential_tuning_parameter` is 5000. |

Each method reads its own `difference_type`. The default is `RELATIVE` with delta-method variance. `ABSOLUTE` returns the difference in metric units. Unthresholded event counts and unique conversions use sample variance. A threshold compares each actor's metric value against an inclusive bound and uses Bernoulli variance.

Each arm reports `validation_failures` for fewer than 50 exposures and the baseline also reports a zero mean. Failed comparisons retain raw values and set the method's probability, interval and `significant` to null. Zero effect variance and Bayesian proportions with fewer than five successes or failures also suppress inference without adding a validation code. The result never ships a variant automatically.

## Verification

Run the following from the repository root with Blood 0.0.26 and the disposable PostgreSQL and ClickHouse setup in [stack.md](../../verify/stack.md).

```sh
mkdir -p build
(cd analytics && blood test -k 'PostHog experiment' && blood build -o ../build/dashhog)
python3 verify/experiments.py build/dashhog
```

[Native fixtures](../../analytics/experiment_stats_test.blood) use the sample moments from `../stats/tests/test_bayesian.py` and `test_frequentist.py`, including the two sequential reference cases. Expected values come from running the pinned methods with NumPy 2.3.5 and SciPy 1.18.1 before rounding. The tests compare probabilities to within 1e-12, using relative error for the tiny sequential p-value, and interval endpoints to within 1e-11. Blood evaluates the normal tail with erfc and the Student tail with Gauss-Legendre quadrature. Neither Python nor SciPy is a server dependency.

The [integrated test](../../verify/experiments.py) starts the complete native server and ClickHouse. It reconstructs the upstream mean fixture from 200 exposed actors and 1,050 purchases, including conversions under linked identifiers. It checks all three methods, custom settings, thresholds, missing and excluded variants and baseline selection through HTTP. The lifecycle suite exercises two projects with identical flag keys, foreign reads and writes, restart, flag evaluation, repeated conversions, multi-arm exclusion, property filters, a conversion window, winner shipping and archive recovery.

## Remaining work

Team-level sequential defaults, CUPED, custom exposures, group attribution, breakdowns, property-value aggregations, warehouse metrics, funnels, ratios, quantiles, retention, historical series and precomputation remain open. The query accepts boolean sequential settings and returns HTTP 400 for alpha or credible interval levels exactly zero or one. Full serializer and error-response parity remains open, as do approval workflows, rule-linked flags, frozen cohorts, holdouts, saved metrics, duplication, activity, complete list filtering and SDK experiment metadata.
