"""HTTP cases adapted from products/session_replay/backend at verify/posthog.rev.

Captures $snapshot events through /batch/, then exercises the recordings
list/detail/playback/delete API. Object storage is out of scope: chunks are
read back from PostgreSQL.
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

    base = '/api/projects/1/session_recordings/'
    app.request(base, auth='', expected=401)

    def capture(distinct, session, window, when, data):
        app.request('/batch/', {'api_key': app.token, 'batch': [{
            'event': '$snapshot', 'distinct_id': distinct, 'uuid': str(uuid4()),
            'timestamp': when,
            'properties': {
                '$session_id': session, '$window_id': window,
                '$snapshot_data': data, '$current_url': 'https://example.com/watch?x=1',
            },
        }]}, auth='')

    first = [{'type': 2, 'timestamp': 1578614400000, 'data': {'source': 1, 'needToRRweb': True}}]
    second = [{'type': 3, 'timestamp': 1578614405000, 'data': {'source': 0, 'x': 10, 'y': 20}}]
    capture('replay-user', 'sess-verify-1', 'win-1', '2020-01-10T00:00:00Z', first)
    capture('replay-user', 'sess-verify-1', 'win-1', '2020-01-10T00:00:05Z', second)
    capture('other-user', 'sess-verify-2', 'win-2', '2020-01-10T01:00:00Z', [{'type': 2}])

    # Malformed snapshots (no $snapshot_data) are dropped at capture, as in
    # rust/capture MissingSnapshotData, and never create a recording.
    app.request('/batch/', {'api_key': app.token, 'batch': [{
        'event': '$snapshot', 'distinct_id': 'replay-user', 'uuid': str(uuid4()),
        'timestamp': '2020-01-10T02:00:00Z',
        'properties': {'$session_id': 'sess-broken-1', '$window_id': 'win-1'},
    }]}, auth='')

    listed = app.request(base)
    check(listed['count'] == 2 and listed['version'] == 4, f'list envelope: {listed}')
    check(listed['results'][0]['id'] == 'sess-verify-2', f'newest first: {listed}')
    check(listed['results'][0]['distinct_id'] == 'other-user', f'distinct_id: {listed}')
    main = [r for r in listed['results'] if r['id'] == 'sess-verify-1'][0]
    check(main['recording_duration'] == 5, f'duration: {main}')
    check(main['snapshot_count'] == 2 and main['event_count'] == 2, f'counts: {main}')
    check(main['total_size'] > 0 and main['size_bytes'] == main['total_size'], f'size: {main}')
    check(main['snapshot_source'] == 'web' and main['start_url'] == 'https://example.com/watch', f'metadata: {main}')
    check(main['viewed'] is False and main['viewers'] == [] and main['matches_filters'] is True, f'serializer defaults: {main}')

    filtered = app.request(base + '?distinct_id=replay-user')
    check(filtered['count'] == 1 and filtered['results'][0]['id'] == 'sess-verify-1', f'distinct filter: {filtered}')
    dated = app.request(base + '?date_from=2020-01-10&date_to=2020-01-10')
    check(dated['count'] == 2, f'date filter: {dated}')
    ranged_out = app.request(base + '?date_from=2020-01-11')
    check(ranged_out['count'] == 0, f'date range excludes: {ranged_out}')

    person_uuid = stack.pg_query(stack.databases['alpha'], """
        SELECT p.uuid::text FROM dashhog.posthog_persondistinctid d
        JOIN dashhog.posthog_person p ON p.team_id=d.team_id AND p.id=d.person_id
        WHERE d.distinct_id='replay-user'
    """).strip()
    check(person_uuid, 'person row for replay-user')
    by_person = app.request(base + '?person_uuid=' + person_uuid)
    check(by_person['count'] == 1 and by_person['results'][0]['id'] == 'sess-verify-1', f'person filter: {by_person}')

    detail = app.request(base + 'sess-verify-1/')
    check(detail['id'] == 'sess-verify-1' and detail['distinct_id'] == 'replay-user', f'detail: {detail}')
    check(detail['start_time'].startswith('2020-01-10T00:00:00') and detail['end_time'].startswith('2020-01-10T00:00:05'), f'window: {detail}')
    app.request(base + 'sess-missing-1/', expected=404)
    app.request(base + 'bad_session/', expected=404)

    playback = app.request(base + 'sess-verify-1/snapshots/')
    check(playback['count'] == 2 and len(playback['results']) == 2, f'playback: {playback}')
    check([c['seq'] for c in playback['results']] == [0, 1], f'chunk order: {playback}')
    check(playback['results'][0]['data'] == first and playback['results'][1]['data'] == second, f'chunk data round-trip: {playback}')
    check(playback['results'][0]['window_id'] == 'win-1', f'window: {playback}')
    windowed = app.request(base + 'sess-verify-1/snapshots/?window_id=win-1&offset=1&limit=1')
    check(windowed['count'] == 2 and len(windowed['results']) == 1 and windowed['results'][0]['seq'] == 1, f'chunk range: {windowed}')
    app.request(base + 'sess-missing-1/snapshots/', expected=404)

    def send(method, path, data, status=200):
        from http.client import HTTPConnection
        client = HTTPConnection('127.0.0.1', app.port, timeout=10)
        try:
            client.request(method, path, json.dumps(data), {
                'Authorization': 'Bearer ' + app.admin, 'Content-Type': 'application/json'})
            response = client.getresponse()
            body = response.read()
            check(response.status == status, f'{method} {path}: {response.status}, expected {status}')
            return json.loads(body) if body else None
        finally:
            client.close()

    bulk = send('POST', base + 'bulk_delete/', {
        'session_recording_ids': ['sess-verify-2', 'sess-missing-1']})
    check(bulk['deleted_count'] == 1 and bulk['total_requested'] == 2, f'bulk delete: {bulk}')
    check(bulk['failed_ids'] == ['sess-missing-1'] and bulk['success'] is False, f'bulk failures: {bulk}')
    app.request(base + 'sess-verify-2/', expected=404)
    send('POST', base + 'bulk_delete/', {'session_recording_ids': []}, status=400)

    send('DELETE', base + 'sess-verify-1/', None, 204)
    app.request(base + 'sess-verify-1/', expected=404)
    app.request(base + 'sess-verify-1/snapshots/', expected=404)
    check(app.request(base)['count'] == 0, 'all recordings deleted')
    print('PASS  Session replay capture, chunk order, list/detail/playback, person+date filters, bulk and single delete')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-session-replay-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
