# Contributing to DashHog

Thanks for helping. This file is for people changing the code; if you just want to run DashHog, start with the [README](README.md) and the guides under `website/src/content/docs/`.

## How the pieces fit

- `analytics/` — the Blood backend (one executable). This is where behaviour is implemented.
- `web/` — the original PostHog TypeScript application, imported from the pinned upstream revision. Product logic stays upstream; see `tooling/posthog/contract.md` before touching it.
- `verify/` — pinned upstream fixtures, inventory and behavioural checks.
- `tooling/port/` — the foundation-first transpilation tooling that inventories pinned PostHog (Python, Rust, TypeScript/JavaScript, Go, SQL) and generates Blood drafts. See `tooling/port/README.md`.
- `website/` — user documentation. Write for the person running DashHog, not for porters; developer process notes belong in `PORTING.md` and `docs/`.

## Before you change anything

1. Read `PORTING.md` — it records the decisions to preserve, the source of truth, and how evidence is linked.
2. Check the pin in `verify/posthog.rev`; upstream changes are reviewed, never pulled in silently.

## Checks

```sh
(cd analytics && blood check && blood test && blood lint)
python3 tooling/port/port.py check
python3 -m unittest discover -s tooling/port -t tooling/port
node verify/run.cjs && node verify/inventory.mjs
```

CI (`.github/workflows/ci.yml`) runs these plus the full stack profiles. Releases are built by `.github/workflows/release.yml` (native binaries on `v*` tags) and packages by `.github/workflows/packages.yml`.

## Porting work

New behaviour should trace to pinned upstream source and tests. The transpiler in `tooling/port/` generates drafts into `build/port/`; only reviewed output is promoted into `analytics/`. Unsupported constructs must stay explicit blockers in `build/port/summary.json` — never guess semantics to make a counter go down.
