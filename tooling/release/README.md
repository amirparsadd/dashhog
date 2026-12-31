# Publishing DashHog

Use **Actions → DashHog release → Run workflow** to rehearse a release. This builds Linux x86-64, Linux arm64 and Apple Silicon binaries, runs the native tests and installer checks on each runner, packages the Helm chart and builds and smoke-tests Linux AMD64 and ARM64 images with the same pinned web bundle. The Linux x86-64 job runs the release binary against PostgreSQL and ClickHouse. Manual runs publish nothing. Inspect the release artifact before tagging.

The [packages workflow](../../.github/workflows/packages.yml) publishes pushes to `main` at `ghcr.io/owner/repository:main`. After the first push, make the package public for anonymous pulls or provide registry credentials to your users. Each build also has a `sha-<commit>` tag. The workflow loads the two tested image archives, pushes architecture-specific tags and joins them into one index. It pulls each Linux image by digest from the published index and compares its image ID with the one that passed the Compose tests. Release tags call the same workflow once.

A push of a stable tag such as `v1.2.3` runs the same checks, then publishes the image to `ghcr.io/owner/repository:v1.2.3`, the chart to `oci://ghcr.io/owner/repository/charts/dashhog` at version `1.2.3`, and the binaries, installer, chart, standalone Compose files, notices, source pin and SHA-256 manifest to GitHub Releases. GitHub Actions needs permission to write repository contents and packages. Verify visibility and registry access before advertising the release. The workflow re-downloads the GitHub assets and verifies their checksums.

For local verification put Blood 0.0.26 and Clang on PATH and run from the project root.

```sh
sh tooling/release/build.sh
sh tooling/release/test-install.sh
```

The installer test uses a local download fixture with the freshly built executable. It checks tagged and latest downloads, an invalid version, corrupt bytes and a missing manifest entry. Release checksums detect damaged downloads. They rely on the same GitHub account and HTTPS connection as the binaries.

To run the SDK, restart and outage checks locally, install Node.js 24, Python 3 and Docker, then run the following from the project root.

```sh
npm ci --prefix verify
sh verify/clickhouse.sh
```

Pass a binary path as the first argument to test an existing build. The script starts disposable PostgreSQL and ClickHouse containers on loopback, runs the same initialization SQL as Compose, and removes both containers and their volumes on exit. The SDK fixtures, smoke test and outage test use five separate PostgreSQL databases. The checks cover team isolation, identity after a forced restart, event counts in ClickHouse, rejection of missing or invalid database credentials, PostgreSQL recovery and failed capture during a ClickHouse outage.
