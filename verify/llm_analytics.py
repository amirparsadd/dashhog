"""HTTP regressions for LLM analytics datasets.

Ported from products/ai_observability/backend/api/test/test_datasets.py at
verify/posthog.rev (TestDatasetsApi: lifecycle/name uniqueness, archive and
restore idempotence, list filters), narrowed to parity-v1 datasets CRUD.
dataset_items, revisions with content, exports and retention expiry side
effects are deferred with the Blood implementation.
"""
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
import tempfile

sys.dont_write_bytecode = True
from stack import App, Stack, check


def run(stack, binary):
    stack.postgres(('alpha',))
    stack.clickhouse()
    app = App(stack, binary, 'alpha')
    app.start()

    def send(method, path, data=None, status=200, auth=None):
        client = HTTPConnection('127.0.0.1', app.port, timeout=10)
        try:
            body = json.dumps(data) if data is not None else None
            client.request(method, path, body, {
                'Authorization': 'Bearer ' + (auth if auth is not None else app.admin),
                'Content-Type': 'application/json'})
            response = client.getresponse()
            raw = response.read()
            check(response.status == status, f'{method} {path}: {response.status}, expected {status}')
            return json.loads(raw) if raw else None
        finally:
            client.close()

    base = '/api/projects/1/datasets/'
    app.request(base, auth='', expected=401)

    listing = send('GET', base)
    check(listing['count'] == 0 and listing['results'] == [], f'empty list: {listing}')

    created = send('POST', base, {
        'name': '  Support answers  ',
        'description': 'Representative support requests',
        'metadata': {'owner': 'support'},
        'tags': ['Evaluation', ' beta ', 'BETA'],
    }, 201)
    check(created.get('name') == 'Support answers', f'create trims name: {created}')
    check(created.get('tags') == ['beta', 'evaluation'], f'tags normalized: {created}')
    check(created.get('description') == 'Representative support requests', f'create: {created}')
    check(created.get('metadata') == {'owner': 'support'}, f'create metadata: {created}')
    check(created.get('archived') is False, f'create archived: {created}')
    check(created.get('current_revision') is None and created.get('current_revision_id') is None,
          f'create revisions: {created}')
    check(created.get('team_id') == 1 and 'user_access_level' in created, f'create scope: {created}')
    check(created.get('expires_at') and created.get('expiring_soon') is False, f'create retention: {created}')
    dataset_id = created['id']
    detail_path = f'{base}{dataset_id}/'

    duplicate = send('POST', base, {'name': 'Support answers'}, 409)
    check(duplicate.get('code') == 'dataset_name_conflict', f'duplicate: {duplicate}')
    send('POST', base, {'description': 'no name'}, 400)
    send('POST', base, {'name': '   '}, 400)
    send('POST', base, {'name': 'Bad metadata', 'metadata': [1, 2]}, 400)
    send('POST', base, {'name': 'Bad field', 'id': dataset_id}, 400)
    send('POST', base, {'name': 'Bad tags', 'tags': ['']}, 400)
    send('POST', base, 'not an object', 400)

    second = send('POST', base, {'name': 'Second dataset'}, 201)
    check(second.get('description') == '' and second.get('metadata') == {} and second.get('tags') == [],
          f'defaults: {second}')

    detail = send('GET', detail_path)
    check(detail.get('id') == dataset_id, f'detail: {detail}')

    patched = send('PATCH', detail_path, {'name': 'Renamed dataset', 'metadata': {'reviewed': True},
                                          'tags': ['quality']})
    check(patched.get('name') == 'Renamed dataset' and patched.get('metadata') == {'reviewed': True}
          and patched.get('tags') == ['quality'], f'patch: {patched}')
    conflict = send('PATCH', f"{base}{second['id']}/", {'name': 'Renamed dataset'}, 409)
    check(conflict.get('code') == 'dataset_name_conflict', f'patch conflict: {conflict}')

    check([r['id'] for r in send('GET', base + '?search=renamed')['results']] == [dataset_id], 'search filter')
    check([r['id'] for r in send('GET', base + f"?id__in={second['id']}")['results']] == [second['id']],
          'id__in filter')
    send('GET', base + '?id__in=not-a-uuid', None, 400)
    send('GET', base + '?archived=maybe', None, 400)
    send('GET', base + '?order_by=name', None, 400)
    check(send('GET', base + '?tags=["quality"]')['count'] == 1, 'tags filter')
    page = send('GET', base + '?limit=1')
    check(page['count'] == 2 and len(page['results']) == 1 and page['next'], f'pagination: {page}')
    check(send('GET', page['next'])['results'][0]['id'] != page['results'][0]['id'], 'second page')

    revisions = send('GET', detail_path + 'revisions/')
    check(revisions['count'] == 0 and revisions['results'] == [], f'revisions: {revisions}')
    retention = send('GET', base + 'retention/')
    check(retention['datasets_count'] == 0 and retention['revisions_count'] == 0
          and retention['count'] == 0 and retention['results'] == [], f'retention: {retention}')
    send('GET', base + 'retention/?kind=wat', None, 400)
    extended = send('POST', detail_path + 'extend_retention/', {})
    check(extended.get('dataset_id') == dataset_id and extended.get('revision') is None
          and extended.get('expires_at'), f'extend retention: {extended}')
    send('POST', detail_path + 'extend_retention/', {'revision': 1}, 404)

    archived = send('POST', detail_path + 'archive/', {})
    check(archived.get('archived') is True, f'archive: {archived}')
    check(send('POST', detail_path + 'archive/', {}).get('archived') is True, 'archive idempotent')
    check(send('GET', base)['count'] == 1, 'active list excludes archived')
    check([r['id'] for r in send('GET', base + '?archived=true')['results']] == [dataset_id],
          'archived list')
    check(send('GET', detail_path).get('archived') is True, 'archived detail readable')
    blocked = send('PATCH', detail_path, {'name': 'Nope'}, 409)
    check(blocked.get('code') == 'dataset_archived', f'archived patch: {blocked}')

    restored = send('POST', detail_path + 'restore/', {})
    check(restored.get('archived') is False, f'restore: {restored}')
    check(send('POST', detail_path + 'restore/', {}).get('archived') is False, 'restore idempotent')

    send('DELETE', detail_path, status=405)
    send('PUT', detail_path, {'name': 'x'}, 405)
    send('POST', detail_path, {}, 405)
    send('PATCH', base, {'name': 'x'}, 405)
    missing = send('GET', base + '00000000-0000-0000-0000-000000000000/', None, 404)
    check(missing.get('detail') == 'Not found.', f'404 shape: {missing}')
    send('GET', base + 'not-a-uuid/', None, 404)
    send('GET', detail_path + 'bogus/', None, 404)

    env_base = '/api/environments/1/datasets/'
    check(send('GET', env_base)['count'] == 2, 'environments alias')

    app.service.stop()
    app.start()
    check(app.request(detail_path)['name'] == 'Renamed dataset', 'Restart persistence')
    print('PASS  LLM analytics datasets parity-v1 CRUD')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-llm-analytics-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
