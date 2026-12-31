"""Transactional API regression checks. Uses the same isolated services as stack.py."""
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
import tempfile

sys.dont_write_bytecode = True
from stack import App, Stack, check


def run(stack, binary):
    stack.postgres()
    stack.clickhouse()
    app = App(stack, binary, 'alpha')
    app.start()
    base = '/api/projects/1/feature_flags/'

    def write(method, path, body, expected=200):
        http = HTTPConnection('127.0.0.1', app.port, timeout=5)
        try:
            http.request(method, path, json.dumps(body), {
                'Authorization': 'Bearer ' + app.admin, 'Content-Type': 'application/json'})
            response = http.getresponse()
            raw = response.read()
            check(response.status == expected, f'{method} {path}: expected {expected}, got {response.status}')
            return json.loads(raw) if raw else None
        finally:
            http.close()

    app.request(base, expected=401, auth='')
    write('POST', base, {'key': 'not valid!'}, 400)
    for filters in ({'groups': [{'properties': {}}]}, {'groups': [{'rollout_percentage': 101}]},
                    {'groups': [{'rollout_percentage': True}]}, {'multivariate': {'variants': [{}]}}):
        write('POST', base, {'key': 'invalid', 'filters': filters}, 400)
    definition = {'key': 'billing-v2', 'name': "Bob’s bill", 'filters': {'groups': [{}]}}
    flag = write('POST', base, definition, 201)
    detail = base + str(flag['id']) + '/'
    write('POST', base, definition, 400)
    check(app.request(base + '?search=billing%2Dv2')['count'] == 1, 'Search failed')
    check(app.request(detail)['key'] == definition['key'], 'Flag detail failed')
    changed = write('PATCH', detail, {'active': False, 'version': flag['version']})
    check(changed['version'] == flag['version'] + 1, 'Version failed to advance')
    write('PATCH', detail, {'active': True, 'version': flag['version']}, 409)
    write('POST', detail + 'archive/', {})
    check(app.request(base)['count'] == 0, 'Archived flag listed')
    write('POST', detail + 'unarchive/', {})
    write('POST', detail + 'enable/', {})
    write('PATCH', '/api/projects/1/', {'name': "Team's dashboard"})
    write('PATCH', '/api/users/@me/', {'first_name': 'Alex'})
    app.service.stop()
    app.start()
    me = app.request('/api/users/@me/')
    check(me['first_name'] == 'Alex' and me['team']['name'] == "Team's dashboard", 'Lost workspace changes')
    check(app.request(detail)['active'], 'Lost flag changes')
    write('DELETE', detail, {}, 204)
    app.request(detail, expected=404)
    check(app.request(base + '?deleted=true')['count'] == 1, 'Soft deletion failed')
    print('PASS  PostgreSQL admin CRUD, version conflicts, archived/deleted filters, restart')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-admin-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
