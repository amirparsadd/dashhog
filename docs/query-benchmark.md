# Query benchmark notes

The original experiment compared two local Blood 0.0.26 builds on macOS ARM64 with ClickHouse 27.1.1.2710 on loopback. Both returned the same seven daily Trends buckets. A local Python proxy measured response body bytes between ClickHouse and Blood. The client timed the full Trends request through that proxy, discarded one warm-up, then took the median of ten requests. The workload used 100 distinct actors and one event type. Each event included a 64-character property.

| Events | Payload scan | Grouped result | Scan median | Grouped median |
| ---: | ---: | ---: | ---: | ---: |
| 2,000 | 423,800 B | 56 B | 3.54 ms | 3.73 ms |
| 20,000 | 4,238,000 B | 63 B | 24.02 ms | 19.04 ms |

This measures the effect of replacing a local event scan with ClickHouse aggregation. It says nothing about relative performance against PostHog, production concurrency or other query shapes. The smaller input had slightly higher latency after grouping. Timing varies between runs.

## Repeating the experiment

Use a disposable local ClickHouse database. Set DASHHOG_CLICKHOUSE_PORT, DASHHOG_CLICKHOUSE_DATABASE, DASHHOG_CLICKHOUSE_USER and DASHHOG_CLICKHOUSE_PASSWORD for that instance. These tests insert fixtures. The measured builds share a filesystem workspace identity and predate PostgreSQL metadata. Supply matching binaries to the script. Neither binary is distributed here.

```sh
python3 verify/query-benchmark.py "$BASELINE" "$CANDIDATE" --rows 2000
python3 verify/query-benchmark.py "$BASELINE" "$CANDIDATE" --rows 20000
```

The original local binary SHA-256 digests were `80d840a7423b921565ed1860a2514d745d5e809b5973fc63c509d57ecb129e9c` for the payload scan and `b5c84f4082cfc03982915527c5ea661860fdd903a81183adab935eb08b436312` for the grouped build.
