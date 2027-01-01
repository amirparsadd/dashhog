"""HTTP regressions for warehouse tables from
products/data_warehouse/backend/tests/api/test_table.py at verify/posthog.rev.

Parity-v1 scope: stored-row list/detail/update/delete at
/api/projects/1/warehouse_tables/. Upstream create is refused (400), so
rows are seeded directly into posthog_datawarehousetable, mirroring how
upstream tests create DataWarehouseTable.objects rows. Schema discovery /
upload actions are deferred (see analytics/warehouse_tables_api.blood).
"""
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
import tempfile
from uuid import UUID, uuid4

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
            body = data if raw else (json.dumps(data) if data is not None else None)
            client.request(method, path, body, {
                'Authorization': 'Bearer ' + (auth if auth is not None else app.admin),
                'Content-Type': 'application/json'})
            response = client.getresponse()
            payload = response.read()
            check(response.status == status, f'{method} {path}: {response.status}, expected {status}')
            return json.loads(payload) if payload else None
        finally:
            client.close()

    def sql(statement):
        return stack.pg_query(stack.databases['alpha'], statement)

    base = '/api/projects/1/warehouse_tables/'
    app.request(base, auth='', expected=401)

    listing = send('GET', base)
    check(listing['count'] == 0 and listing['results'] == [], f'empty list: {listing}')

    # Upstream create is always refused (TableViewSet.create,
    # SELF_MANAGED_CREATE_BLOCKED_MESSAGE; test_create_is_refused).
    refused = send('POST', base, {'name': 'bucket_table', 'url_pattern': 'https://your-org.s3.amazonaws.com/b/x.pqt',
                                  'format': 'Parquet'}, 400)
    check(refused['detail'].startswith('PostHog no longer links tables'), f'create refused: {refused}')
    check(send('GET', base)['count'] == 0, 'refused create stored a row')

    # Seed stored rows (upstream tests use DataWarehouseTable.objects.create).
    team_id = sql('SELECT id FROM dashhog.posthog_team ORDER BY id LIMIT 1')
    check(team_id.isdigit(), f'team lookup: {team_id!r}')
    ids = {}

    def seed(key, data):
        ids[key] = str(uuid4())
        encoded = json.dumps(data).replace("'", "''")
        sql(f"INSERT INTO dashhog.posthog_datawarehousetable(id, team_id, data) "
            f"VALUES('{ids[key]}', {team_id}, '{encoded}'::jsonb)")

    seed('a', {'name': 'test_table', 'format': 'Parquet',
               'url_pattern': 'https://your-org.s3.amazonaws.com/bucket/*.pqt',
               'columns': {'id': {'clickhouse': 'Nullable(Int64)', 'hogql': 'IntegerDatabaseField', 'valid': True}},
               'options': {}, 'created_via': 'api'})
    seed('b', {'name': 'test_table2', 'format': 'Parquet',
               'url_pattern': 'https://your-org.s3.amazonaws.com/bucket2/*.pqt',
               'columns': {}, 'options': {}})
    seed('c', {'name': 'googleanalytics_devices', 'format': 'Parquet',
               'url_pattern': 'https://example.com/devices.parquet',
               'columns': {'id': {'clickhouse': 'Int32', 'hogql': 'IntegerDatabaseField', 'valid': True}},
               'external_data_source': {'id': str(uuid4()), 'source_type': 'GoogleAnalytics', 'prefix': '',
                                        'access_method': 'warehouse'}})
    seed('deleted', {'name': 'gone_table', 'format': 'Parquet', 'url_pattern': 'https://example.com/g.parquet',
                     'deleted': True})
    seed('direct', {'name': 'direct_table', 'format': 'Parquet', 'url_pattern': 'https://example.com/d.parquet',
                    'external_data_source': {'source_type': 'Postgres', 'access_method': 'direct'}})
    for value in ids.values():
        UUID(value)

    listing = send('GET', base)
    check(listing['count'] == 3, f'list excludes deleted/direct rows: {listing}')
    check([r['name'] for r in listing['results']] == ['googleanalytics_devices', 'test_table2', 'test_table'],
          f'list order -created_at: {listing}')

    detail = send('GET', f"{base}{ids['a']}/")
    check(detail['id'] == ids['a'] and detail['name'] == 'test_table' and detail['deleted'] is False,
          f'detail: {detail}')
    check(detail['hogql_name'] == 'test_table' and detail['format'] == 'Parquet' and detail['credential'] is None,
          f'detail serializer fields: {detail}')
    check(detail['created_via'] == 'api' and detail['created_at'].endswith('Z'), f'detail meta: {detail}')
    check([c['name'] for c in detail['columns']] == ['id'], f'detail columns: {detail}')
    send('GET', f"{base}{ids['deleted']}/", status=404)
    send('GET', f"{base}{ids['direct']}/", status=404)

    # Sourced row: dotted hogql_name; include_columns=false empties columns
    # (test_list_tables_exposes_hogql_name_and_honors_include_columns).
    sourced = send('GET', f"{base}{ids['c']}/")
    check(sourced['hogql_name'] == 'googleanalytics.devices', f'hogql_name: {sourced}')
    skipped = send('GET', base + '?include_columns=false')
    check(all(r['columns'] == [] for r in skipped['results']), f'include_columns=false: {skipped}')

    # SearchFilter on name (TableViewSet.search_fields).
    check(send('GET', base + '?search=test_table')['count'] == 2, 'search filter')

    # PATCH happy paths (test_update_of_an_existing_table_still_works).
    patched = send('PATCH', f"{base}{ids['a']}/", {'name': 'renamed_table'})
    check(patched['name'] == 'renamed_table', f'patch name: {patched}')
    check(send('PATCH', f"{base}{ids['a']}/", {'name': 'renamed_table'})['name'] == 'renamed_table', 'patch same name')
    check(send('PATCH', f"{base}{ids['a']}/", {'url_pattern': 'https://your-org.s3.amazonaws.com/bucket/*.pqt'})['name']
          == 'renamed_table', 'patch same url')
    check(send('PATCH', f"{base}{ids['a']}/", {'format': 'CSV', 'options': {'csv_allow_double_quotes': True}})['format']
          == 'CSV', 'patch format/options')
    # Read-only fields are not writable.
    check(send('PATCH', f"{base}{ids['a']}/", {'created_via': 'web', 'columns': {}})['created_via'] == 'api',
          'read-only created_via overwritten')

    # PATCH validation: duplicate/invalid/reserved names, bad format/options,
    # unsafe or managed URL changes, credential on a credential-less table.
    dup = send('PATCH', f"{base}{ids['b']}/", {'name': 'renamed_table'}, 400)
    check(dup['detail'] == 'A table or view with this name already exists. Choose a different name.', f'dup: {dup}')
    send('PATCH', f"{base}{ids['a']}/", {'name': 'bad-name'}, 400)
    send('PATCH', f"{base}{ids['a']}/", {'name': 'models'}, 400)
    send('PATCH', f"{base}{ids['a']}/", {'format': 'nope'}, 400)
    send('PATCH', f"{base}{ids['a']}/", {'options': [1]}, 400)
    send('PATCH', f"{base}{ids['a']}/", {'name': 42}, 400)
    send('PATCH', f"{base}{ids['a']}/", '{not json', 400, raw=True)
    send('PATCH', f"{base}{ids['a']}/", {'url_pattern': 'https://127.0.0.1/latest/meta-data/'}, 400)
    send('PATCH', f"{base}{ids['a']}/", {'url_pattern': 'http://localhost/x'}, 400)
    managed = send('PATCH', f"{base}{ids['a']}/", {'url_pattern': 'https://other.example.com/x.parquet'}, 400)
    check('url_pattern' in managed, f'managed url change: {managed}')
    send('PATCH', f"{base}{ids['a']}/", {'credential': {'access_key': 'k', 'access_secret': 's'}}, 400)

    # PUT requires the full writable core fields upstream.
    send('PUT', f"{base}{ids['a']}/", {'name': 'renamed_table'}, 400)
    put = send('PUT', f"{base}{ids['a']}/", {'name': 'renamed_table', 'format': 'Parquet',
                                             'url_pattern': 'https://your-org.s3.amazonaws.com/bucket/*.pqt'})
    check(put['format'] == 'Parquet', f'put: {put}')

    # 404 shapes: unknown UUID and malformed id (never 503 from the uuid cast).
    missing = send('GET', base + '00000000-0000-0000-0000-000000000000/', status=404)
    check(missing == {'detail': 'Not found.'}, f'404 shape: {missing}')
    send('GET', base + 'not-a-uuid/', status=404)

    # DELETE: sourced rows are refused (test_delete_table_with_source);
    # manual rows soft-delete with 204 (test_delete_table).
    refused_delete = send('DELETE', f"{base}{ids['c']}/", status=400)
    check(refused_delete == {'message': "Can't delete a sourced table"}, f'sourced delete: {refused_delete}')
    send('POST', f"{base}{ids['a']}/", {}, 405)
    send('DELETE', base, status=405)
    send('DELETE', f"{base}{ids['a']}/", status=204)
    send('GET', f"{base}{ids['a']}/", status=404)
    send('DELETE', f"{base}{ids['a']}/", status=404)
    check(all(r['id'] != ids['a'] for r in send('GET', base)['results']), 'deleted row listed')

    # Soft delete via PATCH deleted=true (test_delete_table patch variant).
    check(send('PATCH', f"{base}{ids['b']}/", {'deleted': True})['deleted'] is True, 'patch deleted flag')
    send('GET', f"{base}{ids['b']}/", status=404)
    print('PASS  warehouse tables parity-v1')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-warehouse-tables-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
