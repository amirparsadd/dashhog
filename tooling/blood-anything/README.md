# Compare a Blood draft with pinned PostHog code

Use this check to evaluate a small, independent Python helper before integrating it into DashHog. It runs [Blood Anything v0.3.1](https://github.com/lw-xiong/blood-anything/tree/4ea7f1fef1162582d62a738bc9520e1399a7a3b2) locally with Python 3.10+ and Blood 0.0.26. The [MIT-licensed CLI](https://github.com/lw-xiong/blood-anything/blob/4ea7f1fef1162582d62a738bc9520e1399a7a3b2/LICENSE) is a development tool. The server and its release builds have no dependency on it.

From the repository root, prepare the shallow PostHog reference once and run the check.

```sh
sh verify/reference.sh
python3 tooling/blood-anything/check.py --fetch
```

The check looks for the compiler in `BLOOD`, then on `PATH`, then in `.reference/toolchain/blood`. The first run with `--fetch` downloads the single pinned CLI file and, if missing from the sparse checkout, PostHog’s `posthog/utils.py`. It caches them under `build/blood-anything/`. Subsequent checks work offline. To inspect the verified draft, choose a new output directory.

```sh
python3 tooling/blood-anything/check.py --out build/helper-review
cat build/helper-review/blood/port.blood
cat build/helper-review/result.json
```

## What this checks

The runner verifies the CLI checksum and the Git blob at [the project pin](../../verify/posthog.rev). It extracts only four reviewed function bodies, checks their hashes and drops the leading underscore from two private names for discovery. The CLI executes that isolated Python module, drafts Blood, and compares the compiled results with the recordings and 32 fresh inputs per function. It runs with local user permissions. Review all new code before allowing execution.

- `generate_cache_key_prefix`, `_default_event_info_cache_key` and `_has_person_email_cache_key` receive explicit IDs including values above the 32-bit range.
- `get_week_start_for_country_code` receives all 676 uppercase two-letter combinations. Blood 0.0.26 rejects the generated fixed-array membership calls. The runner replaces exactly those two calls with equivalent comparisons before compiling.

The command exits unsuccessfully on changed source, partial drafts, missing inputs or mismatched results. At PostHog `91bf421c3992a75773e7b2a5194978f76b57fa22`, all 835 cases passed, including 128 held-out cases. Changing the Saturday list entry from `IR` to `XX` in a scratch draft caused both affected cases to fail.

## Extending the trial

After an upstream update, inspect the function diff before changing the digests in `REVIEWED`. Add targeted cases in `inputs()` for each new helper. Check the draft, its callers, the [upstream license](../posthog/LICENSE.posthog), and the relevant service tests before copying any result into the backend. The command keeps generated code outside `analytics/`. It verifies only these helper outputs. Django request behavior, database transactions, and event pipelines require separate integration tests.
