"""HTTP regressions for <product> from <upstream test paths> at verify/posthog.rev.

Template: copy to verify/<product>.py, replace <product>/<resource>,
add cases ported from the upstream tests cited above.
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
            check(response.status == status, f'{method} {path}: {response.status}, expected {status}')
            return json.loads(body) if body else None
        finally:
            client.close()

    # Entry: python3 verify/<product>.py <binary>
    base = '/api/projects/1/<resource>/'
    app.request(base, auth='', expected=401)

    listing = send('GET', base)
    check(listing['count'] == 0 and listing['results'] == [], f'empty list: {listing}')
    created = send('POST', base, {'name': 'one'}, 201)
    check(created.get('name') == 'one', f'create: {created}')
    detail = send('GET', f"{base}{created['id']}/")
    check(detail.get('id') == created['id'], f'detail: {detail}')
    patched = send('PATCH', f"{base}{created['id']}/", {'name': 'two'})
    check(patched.get('name') == 'two', f'patch: {patched}')
    send('DELETE', f"{base}{created['id']}/", status=204)
    send('GET', f"{base}{created['id']}/", status=404)
    print('PASS  <product> parity-v1 CRUD')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-<product>-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
