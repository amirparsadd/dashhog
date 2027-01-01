# Builder scaffold — one vertical per builder

Start from `vertical_api.blood` in this directory. Replace `<product>`,
`<resource>` and `<table>`, put the result in
`analytics/<product>_api.blood`, and fill in domain logic.

## Ownership rules (hard constraints)

- You own exactly: `analytics/<product>_api.blood` (one new file; a second
  `<product>_<part>.blood` only if the vertical is large), `verify/<product>.py`,
  and your generated-route entries.
- Never edit `analytics/server.blood`, `analytics/routes_generated.blood`,
  `analytics/hogql.blood`, `analytics/main.blood`, `analytics/postgres*.blood`,
  `analytics/context.blood` or any other product's files. If your vertical
  needs a change there, note it in the PR description instead.
- Register entry points with markers directly above the fn definitions:

  ```blood
  // @route
  priv fn <product>_api(server: Server, req: Request) -> Option<PgResponse> needs { std.sys.Dns, std.sys.Net, std.sys.Poll, std.sys.Clock, std.sys.Random } fails { std.Malformed } {

  // @migrate
  priv fn <product>_migrate(pg: Postgres) needs { ... } fails { std.Malformed } {
  ```

  then run `python3 tooling/port/gen_routes.py` (repo root) and commit the
  regenerated `analytics/routes_generated.blood` with your change. It is a
  three-line diff for a typical vertical.

## Parity-v1 bar (what "done" means for a slice)

1. The upstream route(s) exist at the same paths and methods.
2. Requests without valid auth are rejected by the central gate (401);
   rows are always team-scoped (`team_id = server.team_id`).
3. CRUD happy path works (list/detail/create/update/delete as upstream
   supports them), returning upstream-shaped bodies and status codes
   (201 create, 204 delete where upstream does that, 404 detail shape
   `{"detail":"Not found."}`, 405 for unsupported methods).
4. Bad input returns 400, never 503. A 503 means your SQL failed — fix the
   SQL, do not ship it.
5. `verify/<product>.py` exercises the above against a real binary
   (template in this directory) and cites the upstream test files it ports.

Edge fidelity (ordering nuances, exact DRF error text for every field,
timezone corner cases) is a second pass — note gaps in the PR body.

## Blood/SQL gotchas (learned the hard way)

- `pg_query(pg, sql, [])` = simple protocol: multi-statement OK.
  `pg_query(pg, sql, [args])` = prepared protocol: exactly ONE command,
  and every `$N` param must be referenced (cast it if needed) or PG
  cannot infer its type.
- In Blood SQL text, binds are `$$1`, `$$2`...; `$name` is Blood
  interpolation; `"$$pageview"` in Blood source is the wire name
  `$pageview`. A literal `$$` in a Blood string collapses to `$`.
- `pg_query` returns one text column of one row (empty string if no
  row). Pack multi-field results with `jsonb_build_object(...)::text`.
- `field(json, "x")` returns `""` for JSON numbers; use
  `trend_field(json, "x").as_u64()` for numeric ids/levels.
- Blood tests for pure logic belong in the same file
  (`test "..." { ... }` blocks); keep them fast and DB-free.

## Gates (run before handing back — seconds, cached)

```sh
python3 tooling/port/gen_routes.py --check
(cd analytics && <toolchain>/blood check && <toolchain>/blood test && <toolchain>/blood lint)
```

`<toolchain>` is `.reference/toolchain/blood` in this repo (or
`/private/tmp/blood-toolchain/compiler/blood` in CI-style worktrees).
Full stack suites run in CI only — do not rebuild Docker locally.

## PR shape

Branch `port/<product>-v1` off fresh `origin/main`. One product per PR.
Title: `<Product>: parity-v1 CRUD for <resource>`. Body: upstream paths
cited, what is intentionally stubbed/deferred, known divergences.
