# Building and hosting the PostHog frontend

[web/](../../web) contains the original TypeScript workspace and product frontends from [PostHog](https://github.com/PostHog/posthog) at [the shared revision](../../verify/posthog.rev). It includes the upstream [license](../../web/LICENSE) and [Quill license](../../web/packages/quill/LICENSE). Enterprise code under `ee/` is excluded. Keep changes to branding and styles in this directory and [brand/](../../brand), outside the imported tree.

## Build from a DashHog checkout

Use Node 26 (see [web/.nvmrc](../../web/.nvmrc)), pnpm with package-manager version switching enabled or the exact version in [web/package.json](../../web/package.json), and uv with Python 3.12 or newer. Some platforms also need Python, Make and a C++ compiler for native dependencies.

```sh
tooling/posthog/build.sh
(cd build/frontend && shasum -a 256 -c SHA256SUMS)
```

The build copies `web/` into a temporary workspace, installs from its frozen lockfile and runs upstream Turbo and esbuild. No PostHog checkout is required. Django runs only at package time to render the existing templates. The packager checks all JavaScript and WebAssembly files against the compiled output. Keep `build-inputs.txt`, `POSTHOG_REVISION` and `SHA256SUMS` with the build for provenance and dependency review.

## Choose a host

Both modes serve `build/frontend/static/` under `/static/` on the browser's origin. Use correct content types for JavaScript, CSS, fonts, WebAssembly, images, JSON and the web manifest. Return 404 for missing assets. Publish the HTML and assets from the same build.

- **With Blood**, point `DASHHOG_WEB` at `build/frontend`. Blood reads `index.html` and replaces the quoted JSON marker `"__DASHHOG_APP_CONTEXT__"` with the request's app context. Escape `<`, `>` and `&` as JSON Unicode escapes. Never serve this template directly or cache populated HTML across sessions.
- **With a separate static host**, serve `standalone.html` for application routes, including deep links such as `/project/1/insights/new`. This page selects PostHog's [deferred loader](../../web/posthog/templates/head.html). Forward `/_app_context`, `/project/{id}/_app_context`, APIs, authentication and ingestion routes to Blood on the same origin. Preserve cookies, query strings and HTTP errors. If `deferred_app_context=0` is present, forward the page request to Blood with the matching `index.html` for PostHog's inline fallback. Serving the static shell again on fallback can cause a reload loop.

The context endpoint returns a private, non-cacheable JSON object with `app_context` containing the full backend context and `feature_flags` containing the flag map or null. Blood supplies identity, settings, project and permissions for each request. No user or workspace defaults are packaged. See [AppContext](../../web/frontend/src/types.ts), the [deferred merge](../../web/frontend/src/lib/utils/deferredAppContext.ts) and the [user consistency check](../../web/frontend/src/scenes/appContextLogic.ts). Compiling a product does not establish backend support for its APIs.

## Verify or update the source

```sh
tooling/posthog/upstream.sh check
tooling/posthog/upstream.sh update FULL_40_CHARACTER_COMMIT_SHA
```

The check uses the shared shallow reference, loads [the selected files](sparse.txt) into a temporary Git index and compares all paths, contents and file modes with `web/`. Run builds outside `web/` to keep that comparison clean. The update command checks the old tree first, stops for license changes, then refreshes both the workspace and the shared pin. Review the diff, rerun the source check and native build, and check backend compatibility before staging `web/` and `verify/posthog.rev` together. Use `git add -f -A -- web` only after a successful parity check to include files ignored by upstream patterns.
