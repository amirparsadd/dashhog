# Native backend verification

Use a disposable local PostgreSQL cluster with password authentication on 127.0.0.1. Export PGUSER, PGPASSWORD and PGPORT for a role with CREATEDB. PGHOST may point to a local socket directory for psql. The application always connects over loopback TCP. Each run creates randomly named databases and drops only those databases on exit. The outage test temporarily disables connections to its own database.

Run from the repository root with Python 3, Blood, psql and ClickHouse available. The runner looks for local builds first, then searches PATH. Set BLOOD, PSQL or CLICKHOUSE to override executable paths. Supply --binary PATH to reuse a compiled DashHog executable.

```sh
python3 verify/stack.py --profile base
python3 verify/stack.py --profile scaled
mkdir -p build
(cd analytics && ../.reference/toolchain/blood build -o ../build/dashhog-kafka-test)
python3 verify/kafka_partitions.py build/dashhog-kafka-test
npm ci --prefix verify
python3 verify/stack.py --profile release
```

The default runs base and scaled. Both verify separate installations sharing ClickHouse, authentication, forced restart, exact event results and database outages. The redis and kafka profiles exercise each optional service separately. The scaled profile runs both, including cache invalidation, broker restart with queued events, worker restart and delivery checks.

Redis requires redis-server and redis-cli in the same directory. Kafka requires the Kafka 3.9 distribution and Java 17. Set REDIS_SERVER and KAFKA_SERVER_START to the server executable and kafka-server-start.sh if needed. The runner starts its own loopback services with temporary data and does not use configured DashHog endpoints. Keep at least 13 GiB free before launch.

The [partition test](kafka_partitions.py) expands a private Kafka topic to three partitions. It checks per-project person profiles and cache invalidation, then reassigns a token while a batch is queued. After a forced worker restart it checks the skipped offset, the new owner's v1 events, and exact ClickHouse and PostgreSQL event counts. It requires the same services as the scaled profile.

The release profile uses Node.js 24, Git, curl and OpenSSL. It runs the release smoke test and SDK restart suite with four fresh databases and a private ClickHouse instance. The Docker equivalent in [clickhouse.sh](clickhouse.sh) also checks container initialization and invalid startup credentials.
