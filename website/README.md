# DashHog docs

Run these commands in `website/` with Node.js 24 and npm. The site imports artwork from the parent checkout.

```sh
npm ci
npm run check:examples
npm run build
npm run check:links
```

Use `npm run dev` for live editing or `npm run preview` to serve the production output. The default local path is `/dashhog/`. Set `PAGES_URL` to the full published URL for both the build and link check to test another base path.

The [Pages workflow](../.github/workflows/docs.yml) uses the repository's configured Pages URL. Choose **GitHub Actions** as the publishing source in the repository's Pages settings. Relevant changes on `main` or a manual dispatch build and check the site before publishing `website/dist/`.

Edit pages in `src/content/docs/` and register new pages in the sidebar in `astro.config.mjs`. Use directory links with trailing slashes. The checker resolves internal links, fragments and asset references in the generated HTML.

The example check parses shell snippets without executing them, compares the README with the quickstart and checks the capture, query and filter JSON against each other. See the [verification guide](../docs/verification.md) for separate deployment and backend checks.
