"""HTTP regressions for data warehouse saved queries from upstream tests at verify/posthog.rev.

Ported from (products/data_warehouse/backend):
- tests/api/test_saved_query.py (create/upsert :394-414 equivalents,
  folder create/list/delete :1138-1248, folder_id does_not_exist :145-182,
  alias prefixes :547/:630)
- tests/api/test_saved_query_column_annotation.py (create/upsert, team and
  deleted parent rejection, column-name validation :28-137)
- presentation/views/saved_query/folders.py:57-63 (PUT not in
  http_method_names) and viewset.py:305-432 (soft delete, 201/200 upsert).
Parity-v1 only: HogQL column inference, DAG lineage, materialization runs
and per-object access control are deferred (see analytics/warehouse_saved_queries_api.blood).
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

    def send(method, path, data=None, status=200, auth=None, raw=None):
        client = HTTPConnection('127.0.0.1', app.port, timeout=10)
        try:
            body = raw if raw is not None else (json.dumps(data) if data is not None else None)
            client.request(method, path, body, {
                'Authorization': 'Bearer ' + (auth if auth is not None else app.admin),
                'Content-Type': 'application/json'})
            response = client.getresponse()
            payload = response.read()
            check(response.status == status, f'{method} {path}: {response.status}, expected {status}: {payload[:300]}')
            return json.loads(payload) if payload else None
        finally:
            client.close()

    base = '/api/environments/1/warehouse_saved_queries/'
    pbase = '/api/projects/1/warehouse_saved_queries/'
    folders = '/api/environments/1/warehouse_saved_query_folders/'
    annotations = '/api/projects/1/saved_query_column_annotations/'

    # Central auth gate (401) on every resource.
    for path in (base, pbase, folders, annotations):
        app.request(path, auth='', expected=401)

    # Empty list + folder list is a bare array (pagination_class=None upstream).
    listing = send('GET', base)
    check(listing['count'] == 0 and listing['results'] == [], f'empty list: {listing}')
    check(send('GET', folders) == [], 'empty folder list')
    check(send('GET', annotations)['count'] == 0, 'empty annotation list')
    # Creates return 201 under both router prefixes (regression: folder POST
    # via environments once returned the detail helper's 200).
    pfolder = send('POST', '/api/projects/1/warehouse_saved_query_folders/', {'name': 'Ops'}, 201)
    send('DELETE', f"/api/projects/1/warehouse_saved_query_folders/{pfolder['id']}/", status=204)
    check(send('GET', folders) == [], 'folder list clean after projects-prefix create/delete')

    # Create (201) and read back through both router prefixes.
    view_body = {'name': 'event_view', 'query': {'kind': 'HogQLQuery', 'query': 'select event as event from events LIMIT 100'}}
    created = send('POST', base, view_body, 201)
    check(created['name'] == 'event_view' and created['deleted'] is False, f'create: {created}')
    check(created['query']['query'].startswith('select event'), 'query echo')
    check(created['folder_id'] is None and created['folder_name'] is None, 'no folder')
    check(created['sync_frequency'] is None and created['is_materialized'] is False, 'defaults')
    check(created['latest_history_id'] and created['columns'] == [], f"create shape: {created}")
    vid = created['id']
    check(send('GET', f'{base}{vid}/')['id'] == vid, 'detail via environments')
    check(send('GET', f'{pbase}{vid}/')['name'] == 'event_view', 'detail via projects')

    # UPSERT by name: same-name POST updates in place with 200 (viewset.py:394).
    again = send('POST', base, {'name': 'event_view', 'sync_frequency': '24hour'}, 200)
    check(again['id'] == vid and again['sync_frequency'] == '24hour', f'upsert: {again}')

    # Client-typed columns (types payload) surface in `columns`.
    typed = send('POST', pbase, {
        'name': 'typed_view',
        'query': {'kind': 'HogQLQuery', 'query': 'SELECT hub_id FROM t'},
        'types': [['hub_id', 'Int64'], ['occupied_at', 'String']]}, 201)
    cols = {c['name']: c for c in typed['columns']}
    check(cols['hub_id']['type'] == 'integer' and cols['occupied_at']['type'] == 'string', f'typed columns: {cols}')

    # Validation: bad input is 400, never 503.
    for bad, note in [
        ({'query': {'kind': 'HogQLQuery', 'query': 'select 1'}}, 'missing name'),
        ({'name': 'ok_view'}, 'missing query'),
        ({'name': '1bad', 'query': {'kind': 'HogQLQuery', 'query': 'select 1'}}, 'bad name'),
        ({'name': 'models', 'query': {'kind': 'HogQLQuery', 'query': 'select 1'}}, 'reserved name'),
        ({'name': 'x_view', 'query': {'kind': 'HogQLQuery', 'query': 'select 1'}, 'sync_frequency': '3hour'}, 'bad cadence'),
    ]:
        send('POST', base, bad, 400)
    err = send('POST', base, {'name': 'x_view', 'query': {'kind': 'HogQLQuery', 'query': 'select 1'},
                              'folder_id': str(uuid.uuid4())}, 400)
    check(err.get('attr') == 'folder_id' and err.get('code') == 'does_not_exist', f'folder 400 shape: {err}')
    send('POST', base, raw='not json', status=400)

    # 404 shapes: unknown UUID and non-UUID pk both read as not found.
    missing = send('GET', f'{base}{uuid.uuid4()}/', status=404)
    check(missing == {'detail': 'Not found.'}, f'404 shape: {missing}')
    send('GET', f'{base}not-a-uuid/', status=404)
    send('PATCH', f'{base}{uuid.uuid4()}/', {'name': 'nope'}, 404)

    # Stale query edit conflicts (400); fresh edited_history_id applies.
    send('PATCH', f'{base}{vid}/', {'query': {'kind': 'HogQLQuery', 'query': 'select 2'}}, 400)
    current = send('GET', f'{base}{vid}/')
    patched = send('PATCH', f'{base}{vid}/', {
        'query': {'kind': 'HogQLQuery', 'query': 'select event from events'},
        'edited_history_id': current['latest_history_id']})
    check(patched['query']['query'] == 'select event from events', 'query patch')
    check(patched['latest_history_id'] != current['latest_history_id'], 'revision advances')

    # Search, include_columns=false, and pagination envelope.
    found = send('GET', base + '?search=typed')
    check(found['count'] == 1 and found['results'][0]['name'] == 'typed_view', f'search: {found}')
    slim = send('GET', base + '?include_columns=false')
    check(all(r['columns'] == [] for r in slim['results']), 'include_columns=false blanks columns')
    check(slim['count'] == 2, f'list count: {slim}')

    # Trivial actions return upstream shapes (no DAG/materialization in v1).
    check(send('POST', f'{base}{vid}/ancestors', {}) == {'ancestors': []}, 'ancestors stub')
    check(send('POST', f'{base}{vid}/descendants', {}) == {'descendants': []}, 'descendants stub')
    check(send('GET', f'{base}{vid}/dependencies') == {'upstream_count': 0, 'downstream_count': 0}, 'dependencies stub')
    check(send('GET', f'{base}{vid}/run_history') == {'run_history': []}, 'run_history stub')
    check(send('POST', f'{base}{vid}/run', {})['node_ids'] == [vid], 'run stub')
    check(send('POST', f'{base}{vid}/cancel', {}, 400)['error'] == 'Cannot cancel a query that is not running', 'cancel')
    send('POST', f'{base}{vid}/materialize', {'sync_frequency': '24hour'})
    check(send('GET', f'{base}{vid}/')['is_materialized'] is True, 'materialize stub sets flag')
    send('POST', f'{base}{vid}/revert_materialization', {})
    check(send('GET', f'{base}{vid}/')['is_materialized'] is False, 'revert stub clears flag')
    check(send('POST', f'{base}{vid}/resume', {}) == {'resumed': False}, 'resume stub')
    check(send('POST', f'{base}check_incremental/', {'query': 'SELECT 1'})['eligible'] is False, 'check_incremental')
    send('POST', f'{base}check_incremental/', {}, 400)
    send('POST', f'{base}resume_schedules/', {'view_ids': [vid]}, 202)
    send('POST', f'{base}resume_schedules/', {'view_ids': []}, 400)
    send('POST', f'{base}{vid}/', {}, 405)

    # Folders: create/list/view_count/rename/delete (PUT is 405 upstream).
    folder = send('POST', folders, {'name': 'Finance'}, 201)
    check(folder['view_count'] == 0 and folder['name'] == 'Finance', f'folder create: {folder}')
    fid = folder['id']
    send('POST', folders, {'name': 'Finance'}, 400)
    send('POST', folders, {'name': '  '}, 400)
    send('POST', folders, {}, 400)
    filed = send('PATCH', f'{base}{vid}/', {'folder_id': fid})
    check(filed['folder_id'] == fid and filed['folder_name'] == 'Finance', 'file into folder')
    listed_folders = send('GET', folders)
    check(listed_folders[0]['view_count'] == 1, f'folder view_count: {listed_folders}')
    renamed = send('PATCH', f'{folders}{fid}/', {'name': 'Revenue'})
    check(renamed['name'] == 'Revenue', 'folder rename')
    send('PUT', f'{folders}{fid}/', {'name': 'X'}, 405)
    send('DELETE', f'{folders}{fid}/', status=204)
    send('GET', f'{folders}{fid}/', status=404)
    # Deleting the folder soft-deletes its (non-endpoint) views upstream.
    send('GET', f'{base}{vid}/', status=404)

    # Column annotations on the typed view.
    tid = typed['id']
    ann = send('POST', annotations, {'saved_query': tid, 'column_name': 'hub_id', 'description': 'hub id'}, 201)
    check(ann['description_source'] == 'user_edited' and ann['is_user_edited'] is True, f'annotation: {ann}')
    check(ann['saved_query'] == tid and ann['column_name'] == 'hub_id', 'annotation parent')
    # Duplicate create upserts on (saved_query, column_name), still 201.
    ann2 = send('POST', annotations, {'saved_query': tid, 'column_name': 'hub_id', 'description': 'second'}, 201)
    check(ann2['id'] == ann['id'] and ann2['description'] == 'second', 'annotation upsert')
    filtered = send('GET', annotations + f'?saved_query_id={tid}')
    check(filtered['count'] == 1 and filtered['results'][0]['description'] == 'second', f'annotation filter: {filtered}')
    # Unknown column is rejected when the view's columns are known.
    send('POST', annotations, {'saved_query': tid, 'column_name': 'typo', 'description': 'x'}, 400)
    # Foreign / missing parents are does_not_exist 400s.
    err = send('POST', annotations, {'saved_query': str(uuid.uuid4()), 'column_name': 'x', 'description': 'x'}, 400)
    check(err.get('attr') == 'saved_query', f'annotation missing parent: {err}')
    send('POST', annotations, {'saved_query': tid, 'column_name': 'hub_id'}, 400)
    edited = send('PATCH', f"{annotations}{ann['id']}/", {'description': 'third', 'column_name': 'occupied_at'})
    check(edited['description'] == 'third' and edited['column_name'] == 'hub_id', 'annotation patch keeps target')
    send('DELETE', f"{annotations}{ann['id']}/", status=204)
    send('GET', f"{annotations}{ann['id']}/", status=404)

    # Soft delete: detail 404s, list excludes, same name can be recreated.
    send('DELETE', f'{base}{tid}/', status=204)
    send('GET', f'{base}{tid}/', status=404)
    send('DELETE', f'{base}{tid}/', status=404)
    recreated = send('POST', base, {'name': 'typed_view', 'query': {'kind': 'HogQLQuery', 'query': 'select 1'}}, 201)
    check(recreated['id'] != tid, 'recreate after soft delete')
    print('PASS  warehouse parity-v1 CRUD (saved queries, folders, column annotations)')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-warehouse-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
