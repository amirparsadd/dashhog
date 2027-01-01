"""HTTP regressions for signals from products/signals/backend at verify/posthog.rev.

Upstream citations (pin in verify/posthog.rev):
- products/signals/backend/routes.py:75 registers SignalViewSet as `signals`.
- products/signals/backend/views.py:616-621 EmitSignalSerializer fields.
- products/signals/backend/views.py:625-650 SignalViewSet.emit (POST-only
  action, 202 {"status":"ok"}); upstream tests exercise emit_signal itself
  in products/signals/backend/test/test_api.py (TestEmitSignalValidation).
The bare-collection CRUD cases port the scaffold parity-v1 bar
(tooling/port/scaffold/README.md); upstream has no bare-Signal model, and
signals/reports, checks, artefacts and scout/PR sub-resources
(routes.py:37-161) are deferred.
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
            client.request(method, path, json.dumps(data) if data is not None else None, {
                'Authorization': 'Bearer ' + (auth if auth is not None else app.admin),
                'Content-Type': 'application/json'})
            response = client.getresponse()
            body = response.read()
            check(response.status == status, f'{method} {path}: {response.status}, expected {status}: {body[:200]}')
            return json.loads(body) if body else None
        finally:
            client.close()

    base = '/api/projects/1/signals/'
    app.request(base, auth='', expected=401)

    listing = send('GET', base)
    check(listing['count'] == 0 and listing['results'] == [], f'empty list: {listing}')
    created = send('POST', base, {'name': 'one', 'source_product': 'github', 'source_type': 'issue'}, 201)
    check(created.get('name') == 'one', f'create: {created}')
    check(isinstance(created.get('id'), int) and created.get('team_id') == 1, f'create ids: {created}')
    detail = send('GET', f"{base}{created['id']}/")
    check(detail.get('id') == created['id'], f'detail: {detail}')
    patched = send('PATCH', f"{base}{created['id']}/", {'name': 'two'})
    check(patched.get('name') == 'two', f'patch: {patched}')
    put = send('PUT', f"{base}{created['id']}/", {'name': 'three'})
    check(put.get('name') == 'three', f'put: {put}')
    listing = send('GET', base)
    check(listing['count'] == 1 and listing['results'][0]['name'] == 'three', f'list after create: {listing}')
    env_listing = send('GET', '/api/environments/1/signals/')
    check(env_listing['count'] == 1, f'environments twin: {env_listing}')

    # Upstream emit action: 202 {"status":"ok"} (views.py:650).
    emitted = send('POST', base + 'emit/', {
        'source_product': 'github', 'source_type': 'issue',
        'description': 'A valid signal', 'weight': 0.5,
        'extra': {'state': 'open'}}, 202)
    check(emitted == {'status': 'ok'}, f'emit: {emitted}')
    check(send('GET', base)['count'] == 2, 'emit did not store a row')
    send('POST', base + 'emit/', {'source_type': 'issue', 'description': 'x'}, 400)
    send('POST', base + 'emit/', {'source_product': 'g', 'source_type': 'issue', 'description': ''}, 400)
    send('POST', base + 'emit/', {'source_product': 'g' * 101, 'source_type': 'issue', 'description': 'x'}, 400)
    send('POST', base + 'emit/', {'source_product': 'g', 'source_type': 'issue', 'description': 'x', 'weight': 2}, 400)
    send('POST', base + 'emit/', {'source_product': 'g', 'source_type': 'issue', 'description': 'x', 'weight': 'heavy'}, 400)
    send('POST', base + 'emit/', {'source_product': 'g', 'source_type': 'issue', 'description': 'x', 'extra': []}, 400)
    send('GET', base + 'emit/', status=405)

    # Error shapes: 404 detail, 405 unsupported method, 400 bad input (never 503).
    missing = send('GET', f'{base}999999/', status=404)
    check(missing == {'detail': 'Not found.'}, f'404 shape: {missing}')
    send('DELETE', base, status=405)
    send('POST', f"{base}{created['id']}/", {'name': 'x'}, 405)
    send('POST', base, ['not', 'an', 'object'], 400)
    send('POST', base, None, 400)
    send('PATCH', f"{base}{created['id']}/", ['nope'], 400)
    send('GET', base + '?limit=0', status=400)

    # Deferred sub-resources fall through (no 503, no scaffold CRUD claim).
    send('GET', base + 'reports/', status=404)
    send('GET', base + 'scout/runs/', status=404)

    send('DELETE', f"{base}{created['id']}/", status=204)
    send('GET', f"{base}{created['id']}/", status=404)
    send('DELETE', f"{base}{created['id']}/", status=404)
    print('PASS  signals parity-v1 CRUD + emit')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-signals-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
