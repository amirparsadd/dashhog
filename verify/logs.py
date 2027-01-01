"""HTTP cases for analytics/logs.blood, adapted from
products/logs/backend/presentation/views/api.py + logs_query_runner.py at
verify/posthog.rev.

Upstream logs enter over OTLP into a dedicated `logs` ClickHouse table; the
events-backed DashHog reader instead matches `$log` events captured through
/batch/ (see analytics/logs.blood header for the assumed shape and wiring).
"""
import json
import sys
import tempfile
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

sys.dont_write_bytecode = True
from stack import App, Stack, check

RANGE = 'date_from=2020-01-01&date_to=2020-01-31'


def run(stack, binary):
    stack.postgres(('alpha',))
    stack.clickhouse()
    app = App(stack, binary, 'alpha')
    app.start()

    base = '/api/projects/1/logs/'
    app.request(base, auth='', expected=401)
    check(app.request(base + 'has_logs/') == {'hasLogs': False}, 'has_logs before capture')

    error_id, warn_id, info_id = str(uuid4()), str(uuid4()), str(uuid4())

    def capture(event_id, timestamp, properties):
        app.request('/batch/', {'api_key': app.token, 'batch': [{
            'event': '$log', 'distinct_id': 'log-service', 'uuid': event_id,
            'timestamp': timestamp, 'properties': properties,
        }]}, auth='')

    capture(error_id, '2020-01-10T00:00:00Z', {
        '$log_body': 'payment timeout in db', '$log_severity': 'ERROR',
        'trace_id': 'aaaa1111', 'service_name': 'api', 'k8s.container.name': 'nginx',
    })
    capture(warn_id, '2020-01-10T01:00:00Z', {
        'body': 'slow query warning', 'level': 'WARNING', 'service_name': 'api',
    })
    capture(info_id, '2020-01-10T02:00:00Z', {
        'message': 'service started', 'severity_number': 9, 'service_name': 'worker',
    })
    # A plain non-log event in the same window must not appear in the list.
    app.request('/batch/', {'api_key': app.token, 'batch': [{
        'event': '$pageview', 'distinct_id': 'log-service', 'uuid': str(uuid4()),
        'timestamp': '2020-01-10T03:00:00Z', 'properties': {'$current_url': '/pricing'},
    }]}, auth='')

    check(app.request(base + 'has_logs/') == {'hasLogs': True}, 'has_logs after capture')

    listed = app.request(base + '?' + RANGE)
    results = listed['results']
    check([r['uuid'] for r in results] == [info_id, warn_id, error_id],
          f'latest-first list, non-$log events excluded: {listed}')
    check(listed['hasMore'] is False and 'nextCursor' in listed, f'list envelope: {listed}')
    by_id = {r['uuid']: r for r in results}
    check(by_id[error_id]['body'] == 'payment timeout in db', f"body: {by_id[error_id]}")
    check(by_id[error_id]['severity_text'] == 'error' and by_id[error_id]['level'] == 'error',
          f"severity: {by_id[error_id]}")
    check(by_id[error_id]['severity_number'] == 17, f"severity_number: {by_id[error_id]}")
    check(by_id[error_id]['trace_id'] == 'aaaa1111', f"trace_id: {by_id[error_id]}")
    check(by_id[error_id]['span_id'] == '0000000000000000', f"span padding: {by_id[error_id]}")
    check(by_id[error_id]['attributes'].get('k8s.container.name') == 'nginx',
          f"attributes: {by_id[error_id]}")
    check(by_id[error_id]['resource_attributes'].get('service.name') == 'api',
          f"resource_attributes: {by_id[error_id]}")
    check(by_id[warn_id]['severity_text'] == 'warn', f"WARNING normalises to warn: {by_id[warn_id]}")
    check(by_id[info_id]['severity_text'] == 'info' and by_id[info_id]['severity_number'] == 9,
          f"numeric severity: {by_id[info_id]}")

    errors = app.request(base + '?' + RANGE + '&severity=error')['results']
    check([r['uuid'] for r in errors] == [error_id], f'severity filter: {errors}')
    searched = app.request(base + '?' + RANGE + '&search=TIMEOUT')['results']
    check([r['uuid'] for r in searched] == [error_id], f'case-insensitive search: {searched}')
    traced = app.request(base + '?' + RANGE + '&trace_id=AAAA1111')['results']
    check([r['uuid'] for r in traced] == [error_id], f'trace_id filter: {traced}')
    windowed = app.request(base + '?date_from=-100000w&date_to=2020-01-09')['results']
    check(windowed == [], f'date_to bound excludes captured lines: {windowed}')
    app.request(base + '?date_from=not-a-date', expected=400)

    queried = app.request(base + 'query/', {'query': {
        'dateRange': {'date_from': '2020-01-01', 'date_to': '2020-01-31'},
        'severityLevels': ['warn'], 'serviceNames': ['api'], 'limit': 10,
    }})
    check([r['uuid'] for r in queried['results']] == [warn_id], f'POST query action: {queried}')
    check(queried['results'][0]['severity_text'] == 'warn', 'POST query severity')
    counted = app.request(base + 'count/', {'query': {
        'dateRange': {'date_from': '2020-01-01', 'date_to': '2020-01-31'},
        'severityLevels': ['error'],
    }})
    check(counted == {'count': 1}, f'POST count action: {counted}')

    detail = app.request(base + warn_id + '/')
    check(detail['uuid'] == warn_id and detail['body'] == 'slow query warning',
          f'detail by uuid (DashHog-only convenience): {detail}')
    app.request(base + str(uuid4()) + '/', expected=404)

    page1 = app.request(base + '?' + RANGE + '&limit=2')
    check(page1['hasMore'] is True and page1['nextCursor'], f'page 1 cursor: {page1}')
    page2 = app.request(base + '?' + RANGE + '&limit=2&after=' + quote(page1['nextCursor'], safe=''))
    seen = [r['uuid'] for r in page1['results']] + [r['uuid'] for r in page2['results']]
    check(seen == [info_id, warn_id, error_id] and page2['hasMore'] is False,
          f'cursor pagination disjoint and complete: {seen} vs {page2}')
    print('PASS  Logs list/query/count/has_logs/detail over $log events, severity/search/trace/date filters, cursor pagination')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-logs-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
