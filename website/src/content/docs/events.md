---
title: Track your first event
description: Capture a CSV export and count how often people export reports today.
---

Suppose you added a CSV export button. Record one event each time an export succeeds. Use the same event name for every format and put the format in a property. That gives you a single metric for all exports while preserving the option to filter later.

First [start DashHog](../local/). Run these commands from a trusted terminal where you set `DASHHOG_TOKEN` and `DASHHOG_ADMIN_TOKEN`. Use the generated hexadecimal credentials from the installation guide.

## Send an export

```sh
curl -fsS http://127.0.0.1:8000/capture/ \
  -H 'Content-Type: application/json' \
  --data-binary @- <<JSON
{
  "api_key": "${DASHHOG_TOKEN:?Set the project token}",
  "event": "report_exported",
  "distinct_id": "demo-user",
  "properties": {"format": "csv"}
}
JSON
```

Look for `{"status":1}`. In your own app, replace `demo-user` with a stable identifier so repeated exports belong to the same person. Keep the administrator credential out of application events and browser code.

## Count today's exports

```sh
curl -fsS http://127.0.0.1:8000/api/projects/1/query/TrendsQuery/ \
  -H "Authorization: Bearer ${DASHHOG_ADMIN_TOKEN:?Set the admin token}" \
  -H 'Content-Type: application/json' \
  -d '{
    "query": {
      "kind": "TrendsQuery",
      "series": [{"kind": "EventsNode", "event": "report_exported"}],
      "interval": "day",
      "dateRange": {"date_from": "-0d"}
    }
  }'
```

Read `results[0].count`. On an empty project the first export gives you **1**. Send the event again and rerun the query. Two exports by the same person count as **2**. The day starts at midnight UTC.

If capture succeeds but the query fails, check that you used the administrator token for the query. If the count is zero, check the spelling of the event name and the UTC date. When using [Kafka](../scaling/#kafka), allow time for the event to reach ClickHouse before querying again.

## Count CSV exports only

Replace the object inside `series` in the previous command with the following object. The property filter limits the count to CSV files.

```json
{
  "kind": "EventsNode",
  "event": "report_exported",
  "properties": [
    {"type": "event", "key": "format", "operator": "exact", "value": "csv"}
  ]
}
```

Try capturing another export with `"format": "pdf"`. The original query should count one more export. The filtered query should stay at the previous count.
