"""HTTP regressions for CDP hog functions from
products/cdp/backend/api/test/test_hog_function.py at verify/posthog.rev.

Parity-v1 scope: stored-config CRUD at /api/projects/1/hog_functions/
(list/detail/create/update, soft delete via PATCH {"deleted": true}).
Execution/HogVM semantics, invocations/logs/metrics, drafts, revisions and
hog_function_templates are deferred (see analytics/cdp_api.blood header).
"""
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
import tempfile
from uuid import UUID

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

    base = '/api/projects/1/hog_functions/'
    app.request(base, auth='', expected=401)

    listing = send('GET', base)
    check(listing['count'] == 0 and listing['results'] == [], f'empty list: {listing}')

    # Create (upstream: test_create_hog_function_works_for_free_template, 201).
    created = send('POST', base, {
        'name': 'Slack',
        'type': 'destination',
        'hog': "fetch('https://example.com');",
        'inputs': {'channel': {'value': '#general'}},
    }, 201)
    UUID(created['id'])  # upstream ids are UUIDs (UUIDTModel), not integers
    check(created.get('name') == 'Slack' and created.get('type') == 'destination', f'create: {created}')
    check(created.get('enabled') is False, f'default enabled: {created}')
    check(created.get('status') == {'state': 0, 'tokens': 0}, f'default status: {created}')
    check(created.get('created_at', '').endswith('Z'), f'created_at: {created}')
    check('template_id' not in created and 'deleted' not in created, f'write-only fields leaked: {created}')

    detail = send('GET', f"{base}{created['id']}/")
    check(detail == created, f'detail round-trip: {detail} vs {created}')

    # Minimal list serializer omits full-only fields; ?full=true includes them
    # (hog_function.py get_serializer_class).
    listing = send('GET', base)
    check(listing['count'] == 1, f'list count: {listing}')
    check('inputs_schema' not in listing['results'][0], f'minimal list leaked full fields: {listing}')
    full = send('GET', base + '?full=true')
    check(full['results'][0]['inputs_schema'] == [] and full['results'][0]['hog'] == created['hog'],
          f'full list: {full}')

    # Update (upstream: test_internal_destinations_can_be_managed_without_addon).
    patched = send('PATCH', f"{base}{created['id']}/", {'name': 'New name', 'enabled': True})
    check(patched.get('name') == 'New name' and patched.get('enabled') is True, f'patch: {patched}')

    # Type filter (HogFunctionFilterSet type=in).
    check(send('GET', base + '?type=transformation')['count'] == 0, 'type filter miss')
    check(send('GET', base + '?type=destination,transformation')['count'] == 1, 'type filter hit')
    check(send('GET', base + '?enabled=true')['count'] == 1, 'enabled filter')
    check(send('GET', base + '?search=New')['count'] == 1, 'search filter')

    # Transformations get an execution_order assigned on create.
    transform = send('POST', base, {'name': 'T1', 'type': 'transformation', 'hog': '1'}, 201)
    check(transform.get('execution_order') == 1, f'execution_order: {transform}')
    transform2 = send('POST', base, {'name': 'T2', 'type': 'transformation', 'hog': '2'}, 201)
    check(transform2.get('execution_order') == 2, f'execution_order sequence: {transform2}')

    # Bad input is 400, never 503.
    send('POST', base, {'type': 'nope'}, 400)
    send('POST', base, {'type': 'destination', 'hog': 42}, 400)
    send('POST', base, '{not json', 400, raw=True)
    send('POST', base, ['not', 'an', 'object'], 400)

    # 404 shapes: unknown UUID and malformed id (never 503 from the uuid cast).
    missing = send('GET', base + '00000000-0000-0000-0000-000000000000/', status=404)
    check(missing == {'detail': 'Not found.'}, f'404 shape: {missing}')
    send('GET', base + 'not-a-uuid/', status=404)

    # Hard DELETE is forbidden upstream (ForbidDestroyModel -> 405);
    # soft delete is PATCH {"deleted": true} (test_deletes_via_update).
    send('DELETE', f"{base}{created['id']}/", status=405)
    deleted = send('PATCH', f"{base}{created['id']}/", {'deleted': True})
    check(deleted.get('id') == created['id'], f'soft delete: {deleted}')
    send('GET', f"{base}{created['id']}/", status=404)
    check(all(r['id'] != created['id'] for r in send('GET', base)['results']), 'deleted row listed')
    # Undelete restores visibility (test_can_undelete_hog_function).
    send('PATCH', f"{base}{created['id']}/", {'deleted': False})
    check(send('GET', f"{base}{created['id']}/")['id'] == created['id'], 'undelete')

    # warehouse_source_webhook rows are excluded from the generic queryset
    # (safely_get_queryset), so they are created but not listable/retrievable.
    wh = send('POST', base, {'name': 'WH', 'type': 'warehouse_source_webhook'}, 201)
    send('GET', f"{base}{wh['id']}/", status=404)
    check(all(r['id'] != wh['id'] for r in send('GET', base)['results']), 'warehouse row listed')

    # Unsupported method on a detail path.
    send('POST', f"{base}{created['id']}/", {}, 405)
    print('PASS  CDP hog functions parity-v1 CRUD')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-cdp-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
