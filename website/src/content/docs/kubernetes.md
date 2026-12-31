---
title: Kubernetes and Helm
description: Use Helm to deploy DashHog with PostgreSQL and ClickHouse on a private Kubernetes cluster.
---

Use a private namespace, a default storage class that provisions persistent volumes, and a container registry accessible to your cluster. Install Helm, kubectl, OpenSSL and curl. Run commands from the repository root. Check the current context before making changes.

```sh
kubectl config current-context
kubectl get storageclass
helm show values ./deploy/helm/dashhog
```

## Plan storage and access

PostgreSQL and ClickHouse each need persistent storage. Check your storage class’s reclaim policy before removing a claim or a namespace. A deleted volume can take the project identity or its events with it. Choose storage sizes before installing and use a cluster with NetworkPolicy enforcement.

## Choose a backend image

The release chart uses its matching image from GitHub Packages. The source chart follows `ghcr.io/amirparsadd/dashhog:main`. To pin a release or install from a fork, set the lowercase repository path and the published version shown on its Packages page.

```sh
export IMAGE_REPOSITORY=ghcr.io/amirparsadd/dashhog
export IMAGE_TAG=main
```

For a private registry, supply an image pull secret in the chart’s `imagePullSecrets` list. The API, startup checks and Kafka worker use the same image.

## Create credentials

For a fresh installation, create a dedicated namespace and four independent credentials. Save them in your secret manager. Reuse the existing Secret on upgrades.

```sh
kubectl create namespace dashhog
export DASHHOG_TOKEN="phc_$(openssl rand -hex 24)"
export DASHHOG_ADMIN_TOKEN="$(openssl rand -hex 32)"
export DASHHOG_POSTGRES_PASSWORD="$(openssl rand -hex 32)"
export DASHHOG_CLICKHOUSE_PASSWORD="$(openssl rand -hex 32)"
kubectl create secret generic dashhog-credentials -n dashhog --from-env-file=/dev/stdin <<EOF
DASHHOG_TOKEN=$DASHHOG_TOKEN
DASHHOG_ADMIN_TOKEN=$DASHHOG_ADMIN_TOKEN
DASHHOG_POSTGRES_PASSWORD=$DASHHOG_POSTGRES_PASSWORD
DASHHOG_CLICKHOUSE_PASSWORD=$DASHHOG_CLICKHOUSE_PASSWORD
EOF
```

To use an existing PostgreSQL server **instead of the bundled one**, replace the PostgreSQL password line in the Secret with `DASHHOG_POSTGRES_URL=$DASHHOG_POSTGRES_URL` after loading the [full URL](../configuration/#required-databases) into your shell. Add `--set postgres.external=true` to the Helm command below. Choose this before the first installation. Switching an existing workspace also requires transferring its PostgreSQL data.

## Install the chart

```sh
helm upgrade --install analytics ./deploy/helm/dashhog \
  --namespace dashhog --wait --timeout 10m \
  --set-string existingSecret=dashhog-credentials \
  --set-string image.repository="$IMAGE_REPOSITORY" \
  --set-string image.tag="$IMAGE_TAG"
kubectl get pods,pvc -n dashhog
```

With bundled databases, look for a ready backend, PostgreSQL and ClickHouse, and two bound database claims. An external PostgreSQL server needs no in-cluster claim. If a claim stays pending, check the storage class. If the API fails to start, check database readiness and the keys in the Secret.

## Connect privately

Forward the service to your workstation in a second terminal.

```sh
kubectl port-forward -n dashhog svc/analytics-dashhog 8000:8000
```

In the first terminal, run the [readiness probes](../configuration/#troubleshooting) and [track an event](../events/). Stop forwarding with Ctrl+C.

## Add optional services

Follow the [Redis](../scaling/#redis) and [Kafka](../scaling/#kafka) guides to connect existing services. The examples use this release name, namespace and Secret. After replacing a pod, restart the port forward before repeating the checks.

## Upgrade safely

[Rehearse a restore](../scaling/#rehearse-a-restore) before upgrading. Keep the existing credentials and claims, pin the image version and render the new chart before applying it. Afterward, verify the project identity and a fixed historical event count. If the new version fails validation, pause writers and check the release history.

```sh
helm history analytics -n dashhog
```

Choose the last working revision. Restore its Secret settings and confirm database schema compatibility before rolling back. Helm cannot undo database changes or restore an external Secret.

```sh
: "${REVISION:?Set the previous working revision number}"
helm rollback analytics "$REVISION" -n dashhog --wait --timeout 10m
```

Restart the port forward, verify readiness and repeat the historical query before resuming traffic.
