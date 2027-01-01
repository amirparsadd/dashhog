"""HTTP cases adapted from products/error_tracking/backend/presentation/views/issues.py at verify/posthog.rev.

Requires the wiring reported with analytics/error_tracking.blood:
error_tracking_migrations() interpolated in pg_migrations(), error_tracking_api()
dispatched in scoped_route, and error_tracking_ingest() called from
persist_events after person_ingest.
"""
import json
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

sys.dont_write_bytecode = True
from stack import App, Stack, check


def run(stack, binary):
    stack.postgres(('alpha',))
    stack.clickhouse()
    app = App(stack, binary, 'alpha')
    app.start()

    base = '/api/projects/1/error_tracking/issues/'
    app.request(base, auth='', expected=401)


    def send(method, path, data, status=200):
        from http.client import HTTPConnection
        client = HTTPConnection('127.0.0.1', app.port, timeout=10)
        try:
            client.request(method, path, json.dumps(data) if data is not None else None, {
                'Authorization': 'Bearer ' + app.admin, 'Content-Type': 'application/json'})
            response = client.getresponse()
            body = response.read()
            check(response.status == status, f'{method} {path}: {response.status}, expected {status}: {body[:200]}')
            return json.loads(body) if body else None
        finally:
            client.close()

    me = app.request('/api/users/@me/')
    check(me.get('id'), f'me serializer has no id: {me}')

    def capture(uuid, exception_list, stamp):
        app.request('/batch/', {'api_key': app.token, 'batch': [{
            'event': '$exception', 'distinct_id': 'error-user', 'uuid': uuid,
            'timestamp': stamp, 'properties': {'$exception_list': exception_list},
        }]}, auth='')

    def exc_value(value, source):
        return [{'type': 'TypeError', 'value': value, 'stacktrace': {'frames': [
            {'source': source, 'resolved_name': 'loadBilling'},
            {'filename': 'http://localhost:8234/static/api.ts?v=1', 'function': 'api.get'},
        ]}}]

    first, second, third = str(uuid4()), str(uuid4()), str(uuid4())
    capture(first, exc_value('Cannot read property x', '../src/billing.tsx'),
            '2024-01-01T00:00:00Z')
    # Same V2 fingerprint: path prefix and query-string differences normalize away (Cymbal V2).
    capture(second, [{'type': 'TypeError', 'value': 'Cannot read property x', 'stacktrace': {'frames': [
        {'source': 'src/billing.tsx', 'resolved_name': 'loadBilling'},
        {'source': './src/api.ts', 'resolved_name': 'api.get'},
    ]}}], '2024-01-02T00:00:00Z')
    capture(third, exc_value('Different failure', '../src/other.tsx'), '2024-01-01T12:00:00Z')
    app.request('/batch/', {'api_key': app.token, 'batch': [{
        'event': '$pageview', 'distinct_id': 'error-user', 'uuid': str(uuid4()),
        'timestamp': '2024-01-01T00:00:00Z', 'properties': {},
    }]}, auth='')

    listed = app.request(base)
    check(listed['count'] == 2, f'grouped issues: {listed}')
    check(all(len(row['fingerprint']) == 128 for row in listed['results']), f'fingerprints: {listed}')
    check(app.request(base + '?status=unresolved')['count'] == 2, 'status=unresolved filter')
    check(app.request(base + '?status=active')['count'] == 2, 'status=active alias filter')
    check(app.request(base + '?search=Different')['count'] == 1, 'search filter')
    check(app.request(base + '?status=bogus', expected=400) is None, 'invalid status filter')

    by_title = [row for row in listed['results'] if 'Cannot read' in row['title']]
    check(len(by_title) == 1, f'grouped row: {listed}')
    issue = by_title[0]
    check(issue['event_count'] == 2, f'event_count: {issue}')
    check(issue['status'] == 'unresolved' and issue['name'] == issue['title'], f'detail fields: {issue}')
    check(set(issue['occurrence_uuids']) == {first, second}, f'occurrences: {issue}')

    detail = app.request(base + issue['id'] + '/')
    check(detail['id'] == issue['id'] and detail['exception_type'] == 'TypeError', f'detail: {detail}')
    check(app.request(base + issue['fingerprint'] + '/')['id'] == issue['id'], 'detail by fingerprint')
    app.request(base + str(uuid4()) + '/', expected=404)

    resolved = send('PATCH', base + issue['id'] + '/', {'status': 'resolved'})
    check(resolved['status'] == 'resolved' and resolved['resolved_at'], f'resolve: {resolved}')

    fourth = str(uuid4())
    capture(fourth, exc_value('Cannot read property x', '../src/billing.tsx'), '2024-01-03T00:00:00Z')
    reopened = app.request(base + issue['id'] + '/')
    check(reopened['status'] == 'unresolved' and reopened['event_count'] == 3, f'reopen: {reopened}')
    check(fourth in reopened['occurrence_uuids'], f'reopen occurrences: {reopened}')

    send('PATCH', base + issue['id'] + '/', {'status': 'bogus'}, 400)
    send('PATCH', base + issue['id'] + '/', {'assignee_id': 999999}, 400)
    assigned = send('PATCH', base + issue['id'] + '/', {'assignee_id': me['id']})
    check(assigned['assignee'] == {'id': me['id'], 'type': 'user'}, f'assignee: {assigned}')
    check(app.request(base + f'?assignee_id={me["id"]}&status=unresolved')['count'] == 1, 'assignee filter')

    snoozed = send('PATCH', base + issue['id'] + '/', {'snoozed_until': '2030-01-01T00:00:00Z'})
    check(snoozed['status'] == 'suppressed' and str(snoozed['snoozed_until']).startswith('2030-01-01'),
          f'snooze: {snoozed}')
    woken = send('PATCH', base + issue['id'] + '/', {'status': 'active', 'snoozed_until': None})
    check(woken['status'] == 'unresolved' and woken['snoozed_until'] is None, f'wake: {woken}')

    send('DELETE', base + issue['id'] + '/', None, 405)
    print('PASS  Error tracking grouping, fingerprint normalization, reopen, assign, snooze, filters, no-delete')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-error-tracking-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
