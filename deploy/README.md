# Deploy DashHog

Use the [Compose guide](../website/src/content/docs/docker.md) or the [Kubernetes guide](../website/src/content/docs/kubernetes.md) for a fresh installation. The [backend contract](contract.md) lists the required credentials, ports and paths.

Both deployments use a DashHog API, PostgreSQL for transactional data and ClickHouse for events. Kafka adds a separate worker. Redis is optional. Keep them on trusted infrastructure. ClickHouse traffic uses HTTP and the API expects loopback Host and Origin headers. Keep the ingestion credential separate from the administrative bearer token. Back up the workspace and database together and save credentials outside the checkout.

## Container image

Use the [Compose file](../compose.yaml) alone with Docker Compose 2.23.1 or later. Each release provides a copy pinned to its multi-platform GHCR image. The source copy follows `ghcr.io/amirparsadd/dashhog:main`. Set `DASHHOG_IMAGE` to override that reference for both the API and Kafka worker.

If port 8000 is occupied, set `DASHHOG_PORT=18080` in the Compose environment and use `http://127.0.0.1:18080` for requests. Compose keeps the database on an internal network and stores data in two project-specific named volumes.

## Chart

The chart uses two single-replica StatefulSets by default. Supply an existing Secret in the release namespace. Choose a storage class with dynamic provisioning and support for writable volumes with the pod's file system group. The ClickHouse ingress policy requires a network plugin that enforces NetworkPolicy. Use a private namespace and port forwarding. Neither service publishes a host port.

The source chart defaults to `ghcr.io/amirparsadd/dashhog:main`. For forks and mirrors, configure `image.repository` and `image.tag`. A packaged release uses its app version when the tag is empty.

When rotating database credentials, update the database role and the Secret together, then restart the API and any worker. Secret changes alone do not update a running process's environment. Keep the default StatefulSet claims on uninstall to reuse the workspace and database with the same release name.

## Verification

Run the following from the repository root with Docker Compose v2, Helm, Python 3 and OpenSSL installed. The first command checks missing credentials, validates Compose, lints the chart and renders a versioned package with overrides. If available, kubeconform also checks the manifests against Kubernetes 1.34 schemas.

```sh
./deploy/test.sh
./deploy/test.sh --live
```

The live check requires a local Docker daemon, curl and Python 3. It runs the selected image, creates a randomly named Compose project and uses loopback port 18080 by default. Override with `DASHHOG_TEST_PORT` if needed. It verifies access control, event capture, a Trends query, separate health and readiness during a database outage, rejection of writes during that outage and persistence after recreating the containers. It removes its own test containers and volumes on exit.

For a cluster check, follow the Kubernetes guide using a disposable cluster and verify all pods become ready. Port-forward the backend and run the [capture and query example](../website/src/content/docs/events.md). Repeat the query after restarting the API and databases.
