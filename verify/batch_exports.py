"""HTTP regressions for batch exports from upstream at verify/posthog.rev.

Upstream sources ported (products/batch_exports/backend/):
- tests/api/test_create.py (201 create, defaults model=events)
- tests/api/test_list.py (limit/offset paging, newest first, deleted excluded)
- tests/api/test_get.py (detail fields, derived offset_day/offset_hour)
- tests/api/test_update.py, test_delete.py (204 delete, then 404)
- tests/api/test_pause.py (pause -> {paused:true}, unpause -> {paused:false})
- tests/api/test_runs.py (runs list; cancel/retry on a run)
- tests/api/backfills/test_create.py, test_list.py, test_get.py, test_cancel.py
Parity-v1: export execution (Temporal/cloud destinations) is out of scope,
so no runs are produced; see analytics/batch_exports_api.blood header.
"""
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
import tempfile
from uuid import UUID, uuid4

sys.dont_write_bytecode = True
from stack import App, ME, Stack, check


def run(stack, binary):
    stack.postgres(('alpha',))
    stack.clickhouse()
    app = App(stack, binary, 'alpha')
    app.start()

    def send(method, path, data=None, status=200, auth=None):
        client = HTTPConnection('127.0.0.1', app.port, timeout=10)
        try:
            client.request(method, path, json.dumps(data) if data is not None else None, {
                'Authorization': 'Bearer ' + (auth if auth is not None else app.admin),
                'Content-Type': 'application/json'})
            response = client.getresponse()
            body = response.read()
            check(response.status == status, f'{method} {path}: {response.status}, expected {status}, body={body[:300]}')
            return json.loads(body) if body else None
        finally:
            client.close()

    base = '/api/projects/1/batch_exports/'
    app.request(base, auth='', expected=401)

    listing = send('GET', base)
    check(listing['count'] == 0 and listing['results'] == [], f'empty list: {listing}')
    send('DELETE', base, status=405)
    send('GET', base + 'not-a-uuid/', status=404)

    destination = {
        'type': 'AwsS3',
        'config': {
            'bucket_name': 'my-bucket', 'region': 'us-east-1', 'prefix': 'posthog-events/',
            'aws_access_key_id': 'key', 'aws_secret_access_key': 'secret',
        },
    }
    payload = {
        'name': 'nightly', 'destination': destination, 'interval': 'day',
        'timezone': 'US/Pacific', 'offset_hour': 2,
    }
    # Bad input is 400, never 503 (Blood/SQL gotchas in scaffold README).
    send('POST', base, {'interval': 'hour', 'destination': {'type': 'NoOp', 'config': {}}}, 400)
    send('POST', base, {'name': 'x', 'interval': 'fortnightly', 'destination': {'type': 'NoOp', 'config': {}}}, 400)
    send('POST', base, {'name': 'x', 'interval': 'hour', 'offset_hour': 2,
                        'destination': {'type': 'NoOp', 'config': {}}}, 400)
    send('POST', base, {'name': 'x', 'interval': 'hour', 'model': 'hogql',
                        'destination': {'type': 'NoOp', 'config': {}}}, 400)
    send('POST', base, {'name': 'x', 'interval': 'hour', 'model': 'persons',
                        'destination': {'type': 'HTTP', 'config': {}}}, 400)

    created = send('POST', base, payload, 201)
    UUID(created['id'])
    check(created['name'] == 'nightly' and created['interval'] == 'day', f'create: {created}')
    check(created['model'] == 'events', f'default model: {created}')
    check(created['incremental_mode'] == 'APPEND', f'default incremental_mode: {created}')
    check(created['timezone'] == 'US/Pacific', f'timezone: {created}')
    check(created['offset_day'] is None and created['offset_hour'] == 2, f'derived offsets: {created}')
    check(created['paused'] is False and created['latest_runs'] == [], f'paused/latest_runs: {created}')
    check(created['destination']['type'] == 'AwsS3' and created['destination']['integration'] is None,
          f'destination: {created}')
    check('aws_secret_access_key' not in created['destination']['config']
          and 'aws_access_key_id' not in created['destination']['config'],
          f'secret config stripped: {created}')
    check(created['team_id'] == 1 and created['created_at'] and created['last_updated_at'], f'team/times: {created}')

    detail_path = f"{base}{created['id']}/"
    detail = send('GET', detail_path)
    check(detail['id'] == created['id'] and detail['destination'] == created['destination'], f'detail: {detail}')

    weekly = send('POST', base, {
        'name': 'weekly', 'destination': {'type': 'NoOp', 'config': {}}, 'interval': 'week',
        'timezone': 'Europe/Berlin', 'offset_day': 1, 'offset_hour': 2}, 201)
    check(weekly['offset_day'] == 1 and weekly['offset_hour'] == 2, f'weekly offsets: {weekly}')

    # Newest first (test_list.py:46), limit/offset paging over count.
    page = send('GET', base + '?limit=1&offset=0')
    check(page['count'] == 2 and [r['id'] for r in page['results']] == [weekly['id']], f'page 1: {page}')
    page = send('GET', base + '?limit=1&offset=1')
    check([r['id'] for r in page['results']] == [created['id']], f'page 2: {page}')

    # Update: PATCH is partial, PUT requires the full representation fields.
    patched = send('PATCH', detail_path, {'name': 'nightly-2', 'interval': 'hour'})
    check(patched['name'] == 'nightly-2' and patched['interval'] == 'hour', f'patch: {patched}')
    check(patched['offset_day'] is None and patched['offset_hour'] is None, f'patch offsets: {patched}')
    send('PUT', detail_path, {'interval': 'hour'}, 400)
    send('POST', detail_path, {'name': 'x'}, 405)

    # Pause / unpause (exports.py:689-733; pause is idempotent, test_pause.py).
    check(send('POST', detail_path + 'pause/', {}) == {'paused': True}, 'pause')
    paused = send('GET', detail_path)
    check(paused['paused'] is True and paused['last_paused_at'], f'paused detail: {paused}')
    check(send('POST', detail_path + 'pause/', {}) == {'paused': True}, 'pause again')
    send('POST', detail_path + 'unpause/', {'backfill': 'yes'}, 400)
    check(send('POST', detail_path + 'unpause/', {'backfill': False}) == {'paused': False}, 'unpause')
    check(send('GET', detail_path)['paused'] is False, 'unpaused detail')
    send('POST', f"{base}{uuid4()}/pause/", {}, 404)

    # Runs: no execution in parity-v1, so the list is empty and run actions 404.
    runs = send('GET', detail_path + 'runs/')
    check(runs['results'] == [] and runs['count'] == 0, f'runs: {runs}')
    send('GET', detail_path + f'runs/{uuid4()}/', status=404)
    send('POST', detail_path + f'runs/{uuid4()}/cancel/', {}, 404)
    send('POST', detail_path + f'runs/{uuid4()}/retry/', {}, 404)
    send('GET', f"{base}{uuid4()}/runs/", status=404)

    # Backfills: stored rows, cancel flips Starting -> Cancelled.
    backfill = send('POST', detail_path + 'backfills/',
                    {'start_at': '2021-01-01T00:00:00+00:00', 'end_at': '2021-01-01T01:00:00+00:00'}, 201)
    check(set(backfill) == {'backfill_id'}, f'backfill create: {backfill}')
    UUID(backfill['backfill_id'])
    listed = send('GET', detail_path + 'backfills/')
    check(listed['count'] == 1 and listed['results'][0]['id'] == backfill['backfill_id'], f'backfill list: {listed}')
    row = listed['results'][0]
    check(row['status'] == 'Starting' and row['batch_export'] == created['id'] and row['team'] == 1,
          f'backfill row: {row}')
    check(send('GET', f"{detail_path}backfills/{backfill['backfill_id']}/") == row, 'backfill detail')
    check(send('POST', f"{detail_path}backfills/{backfill['backfill_id']}/cancel/", {}) == {'cancelled': True},
          'backfill cancel')
    cancelled = send('GET', f"{detail_path}backfills/{backfill['backfill_id']}/")
    check(cancelled['status'] == 'Cancelled' and cancelled['finished_at'], f'cancelled row: {cancelled}')
    send('POST', f"{detail_path}backfills/{backfill['backfill_id']}/cancel/", {}, 400)
    missing_parent = send('POST', f"{base}{uuid4()}/backfills/", {'start_at': None, 'end_at': None}, 404)
    check(missing_parent.get('detail') == 'BatchExport not found.', f'backfill parent: {missing_parent}')

    # Destination-test describe guard (exports.py:774-785): 400 without the
    # destination param; describing a test is out of scope (404 empty).
    send('GET', base + 'test/', status=400)
    send('GET', base + 'test/?destination=AwsS3', status=404)

    # Delete: 204, then detail 404 and list excludes it (test_list.py:48-55).
    send('DELETE', detail_path, status=204)
    gone = send('GET', detail_path, status=404)
    check(gone == {'detail': 'Not found.'}, f'404 shape: {gone}')
    check(send('GET', base)['count'] == 1, 'deleted excluded from list')
    send('DELETE', detail_path, status=404)

    # Team/project scoping: a sibling project must not see project 1 rows.
    org = app.request(ME)['organization']['id']
    sibling = send('POST', f'/api/organizations/{org}/projects/', {'name': 'Sibling'}, 201)['id']
    sibling_base = f'/api/projects/{sibling}/batch_exports/'
    send('GET', sibling_base + f"{weekly['id']}/", status=404)

    print('PASS  batch_exports parity-v1 CRUD, pause/unpause, runs/backfills, delete')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-batch_exports-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
