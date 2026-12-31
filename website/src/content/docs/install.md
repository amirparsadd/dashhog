---
title: Native installation
description: Run the DashHog executable against your own PostgreSQL and ClickHouse databases.
---

Choose this path when you already run both databases. [Docker Compose](../docker/) can provision them for you. Run the following commands from the DashHog repository root.

## 1. Prepare the databases

1. Create a dedicated PostgreSQL database and login with SCRAM-SHA-256 authentication. Grant the login access to the database and permission to create and use tables in its schema.
2. Create a ClickHouse database and service account with permission to create tables, insert events and read them over HTTP. Keep the endpoint on a trusted network.
3. Save the connection details in your secret manager. The example uses a database and account named `dashhog` on each server. Export `DASHHOG_POSTGRES_URL` and `DASHHOG_CLICKHOUSE_PASSWORD` from your secret manager into the shell that will run DashHog. See [connection settings](../configuration/#required-databases) for the URL format.

## 2. Choose one installation method

### Build from source

Install [Blood 0.0.26](https://github.com/anomalyco/blood/releases/tag/v0.0.26) and Clang 16 or newer. On macOS, install the Xcode Command Line Tools.

```sh
mkdir -p build
(cd analytics && blood build -o ../build/dashhog)
export PATH="$PWD/build:$PATH"
```

### Install a published binary

Use this option if the repository has a release for your platform. The installer targets Linux x86-64, Linux ARM64 and Apple Silicon Macs. It needs curl and either `sha256sum` or `shasum`.

```sh
sh install.sh
export PATH="$HOME/.local/bin:$PATH"
```

The installer reads the GitHub repository from your Git remote named `origin`. If you downloaded the script separately, set `DASHHOG_REPO` to the trusted repository in `owner/repository` format. Supply a published `vX.Y.Z` tag as the first argument to pin a version. The script checks the download against the release’s SHA-256 manifest before replacing the executable. Set `DASHHOG_INSTALL_DIR` to an absolute path to change the destination.

## 3. Configure the service

Optionally [set the owner](../configuration/#workspace-setup) before the first start. Generate the two tokens once for a fresh project. Store them before starting the server and reuse them on later starts. Change the ClickHouse settings to match your server.

```sh
export DASHHOG_TOKEN="phc_$(openssl rand -hex 24)"
export DASHHOG_ADMIN_TOKEN="$(openssl rand -hex 32)"
export DASHHOG_CLICKHOUSE_HOST=127.0.0.1
export DASHHOG_CLICKHOUSE_PORT=8123
export DASHHOG_CLICKHOUSE_USER=dashhog
export DASHHOG_CLICKHOUSE_DATABASE=dashhog
```

## 4. Start and verify

```sh
: "${DASHHOG_POSTGRES_URL:?Set your PostgreSQL URL}"
: "${DASHHOG_CLICKHOUSE_PASSWORD:?Set your ClickHouse password}"
dashhog start
```

Leave this terminal open. In a second terminal, load the same project and administrator tokens. [Check readiness](../configuration/#troubleshooting) and [send an event](../events/). Stop the process with Ctrl+C, restart with the same environment and run the query again. The count should be unchanged within the same UTC day.

For upgrades, [test recovery](../scaling/#rehearse-a-restore), keep the previous binary and record the database versions. Restore the previous binary only if the database schemas remain compatible.

## Migrate a file-based workspace

1. Stop capture and the old server. Back up the entire workspace directory, ClickHouse database and original credentials. Test first with isolated copies.
2. Provision an empty PostgreSQL database. Use the original project token and the ClickHouse database that holds this workspace’s events.
3. Before the first start, set `DASHHOG_DATA` to the old base path. For example, if the identity file is `/var/lib/dashhog/events.ndjson.workspace.json`, set the variable to `/var/lib/dashhog/events.ndjson`. Ensure the process can read the identity file.
4. Start DashHog and confirm the project identity and a known historical count before resuming writes. This imports workspace identity only. If your events are still in a local file, keep the old installation intact until you have a separate event migration.
5. If the checks fail, stop the new process and restore the old configuration and backups while capture is still paused. A fresh project identity can leave historical events invisible even when both databases are healthy.
