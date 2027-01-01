"""HTTP regressions for warehouse view links (DataWarehouseJoin CRUD).

Ports the CRUD cases of products/data_warehouse/backend/tests/api/test_view_link.py
at verify/posthog.rev (test_create, test_create_with_configuration,
test_field_name_periods, test_update_with_configuration, test_delete, plus
the empty-list case) to the parity-v1 bar: upstream paths/methods
(warehouse_view_links + the singular warehouse_view_link alias registered in
products/data_warehouse/backend/routes.py), inherited central auth,
team-scoped rows, 201/204/404/405 and 400-never-503 on bad input.
Upstream cases needing a HogQL database (invalid table/key creates,
reading_dot_notation table-name rewriting, validate execution) are
documented gaps in analytics/warehouse_views_api.blood and are not asserted
here beyond the validate action's deferred shape.
"""
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
import tempfile
import uuid

sys.dont_write_bytecode = True
from stack import App, Stack, check


def run(stack, binary):
    stack.postgres(('alpha',))
    stack.clickhouse()
    app = App(stack, binary, 'alpha')
    app.start()

    def send(method, path, data=None, status=200, auth=None, raw=False):
        client = HTTPConnection('127.0.0.1', app.port, timeout=10)
        try:
            body = (data if raw else (json.dumps(data) if data is not None else None))
            client.request(method, path, body, {
                'Authorization': 'Bearer ' + (auth if auth is not None else app.admin),
                'Content-Type': 'application/json'})
            response = client.getresponse()
            payload = response.read()
            check(response.status == status, f'{method} {path}: {response.status}, expected {status}: {payload[:300]}')
            return json.loads(payload) if payload else None
        finally:
            client.close()

    base = '/api/projects/1/warehouse_view_links/'
    singular = '/api/projects/1/warehouse_view_link/'
    env_base = '/api/environments/1/warehouse_view_links/'
    payload = {
        'source_table_name': 'events',
        'joining_table_name': 'persons',
        'source_table_key': 'uuid',
        'joining_table_key': 'id',
        'field_name': 'some_field',
        'configuration': None,
    }

    # Central auth gate rejects unauthenticated requests (401).
    app.request(base, auth='', expected=401)

    listing = send('GET', base)
    check(listing['count'] == 0 and listing['results'] == [], f'empty list: {listing}')
    check(send('GET', singular)['count'] == 0, 'singular alias empty list')

    # test_create: exact upstream serializer shape (id/created_by/created_at dynamic).
    created = send('POST', base, payload, 201)
    check(set(created) == {'id', 'deleted', 'created_by', 'created_at', 'source_table_name',
                           'source_table_key', 'joining_table_name', 'joining_table_key',
                           'field_name', 'configuration'}, f'create keys: {sorted(created)}')
    check(created['deleted'] is False and created['configuration'] is None
          and created['source_table_name'] == 'events' and created['source_table_key'] == 'uuid'
          and created['joining_table_name'] == 'persons' and created['joining_table_key'] == 'id'
          and created['field_name'] == 'some_field', f'create: {created}')
    uuid.UUID(created['id'])  # upstream id is a UUID (UUIDTModel), not a number
    check(isinstance(created['created_at'], str) and created['created_at'], f'created_at: {created}')

    detail = send('GET', f"{base}{created['id']}/")
    check(detail == created, f'detail: {detail} != {created}')
    check(send('GET', f"{env_base}{created['id']}/") == created, 'environments alias detail')
    check(send('GET', f"{singular}{created['id']}/") == created, 'singular alias detail')

    # test_create_with_configuration
    configured = send('POST', base, {**payload, 'field_name': 'cfg_field',
                                     'configuration': {'experiments_optimized': True,
                                                       'experiments_timestamp_key': 'timestamp'}}, 201)
    check(configured['configuration'] == {'experiments_optimized': True,
                                          'experiments_timestamp_key': 'timestamp'}, f'config create: {configured}')

    # Ordering is -created_at upstream: newest first.
    listing = send('GET', base)
    check(listing['count'] == 2 and [r['field_name'] for r in listing['results']] == ['cfg_field', 'some_field'],
          f'ordering: {listing}')

    # Bad input -> 400 (never 503): missing field, dotted field_name
    # (test_field_name_periods), blank join key, wrong types, malformed JSON.
    send('POST', base, {k: v for k, v in payload.items() if k != 'field_name'}, 400)
    send('POST', base, {**payload, 'field_name': 'some_field.other.field'}, 400)
    send('POST', base, {**payload, 'source_table_key': ''}, 400)
    send('POST', base, {**payload, 'source_table_key': 42}, 400)
    send('POST', base, {**payload, 'deleted': 'yes'}, 400)
    send('POST', base, '{"not json', 400, raw=True)
    send('POST', base, [1, 2], 400)

    # test_update_with_configuration: PATCH merges, everything else preserved.
    patched = send('PATCH', f"{base}{created['id']}/",
                   {'configuration': {'experiments_optimized': True, 'experiments_timestamp_key': 'timestamp'}})
    check(patched['configuration'] == {'experiments_optimized': True,
                                       'experiments_timestamp_key': 'timestamp'}
          and patched['field_name'] == 'some_field' and patched['source_table_key'] == 'uuid',
          f'patch: {patched}')
    # PUT is a full update upstream: partial body -> 400, full body -> 200.
    send('PUT', f"{base}{created['id']}/", {'configuration': None}, 400)
    put = send('PUT', f"{base}{created['id']}/", {**payload, 'field_name': 'put_field'})
    check(put['field_name'] == 'put_field' and put['configuration'] is None, f'put: {put}')

    # Soft-delete via PATCH hides the row from list() (upstream excludes
    # deleted=True) but retrieve still returns it (no manager filtering).
    send('PATCH', f"{base}{configured['id']}/", {'deleted': True})
    listing = send('GET', base)
    check(listing['count'] == 1 and listing['results'][0]['id'] == created['id'], f'soft-deleted list: {listing}')
    soft = send('GET', f"{base}{configured['id']}/")
    check(soft['deleted'] is True, f'soft-deleted detail: {soft}')

    # Method and not-found shapes.
    send('POST', f"{base}{created['id']}/", payload, 405)
    send('DELETE', base, status=405)
    send('GET', f"{base}{uuid.uuid4()}/", status=404)
    send('GET', f"{base}not-a-uuid/", status=404)
    send('PATCH', f"{base}{uuid.uuid4()}/", {'configuration': {}}, 404)
    send('DELETE', f"{base}{uuid.uuid4()}/", status=404)
    send('GET', f"{base}{created['id']}/extra/", status=404)

    # validate action (deferred HogQL execution): missing fields -> 400;
    # well-formed -> upstream QueryError 400 shape, never 503.
    send('POST', f"{base}validate/", {'source_table_name': 'events'}, 400)
    verdict = send('POST', f"{base}validate/", {
        'source_table_name': 'events', 'source_table_key': 'uuid',
        'joining_table_name': 'persons', 'joining_table_key': 'id'}, 400)
    check(verdict.get('type') == 'query_error' and verdict.get('code') == 'QueryError', f'validate: {verdict}')
    send('GET', f"{base}validate/", status=405)

    # test_delete: hard delete -> 204, row gone for good.
    send('DELETE', f"{base}{created['id']}/", status=204)
    send('GET', f"{base}{created['id']}/", status=404)
    send('DELETE', f"{base}{configured['id']}/", status=204)
    listing = send('GET', base)
    check(listing['count'] == 0 and listing['results'] == [], f'after delete: {listing}')
    print('PASS  warehouse view links parity-v1 CRUD')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-warehouse-views-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
