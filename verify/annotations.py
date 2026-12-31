"""HTTP regressions from products/annotations/backend/tests/api/test_annotation.py at verify/posthog.rev."""
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
import tempfile

sys.dont_write_bytecode = True
from stack import App, Stack, check, ME


def run(stack, binary):
    stack.postgres(('alpha',))
    stack.clickhouse()
    app = App(stack, binary, 'alpha')
    app.start()

    def send(method, path, data, status=200, auth=None):
        client = HTTPConnection('127.0.0.1', app.port, timeout=10)
        try:
            client.request(method, path, json.dumps(data), {
                'Authorization': 'Bearer ' + (auth or app.admin), 'Content-Type': 'application/json'})
            response = client.getresponse()
            body = response.read()
            check(response.status == status, f'{method} {path}: {response.status}, expected {status}')
            return json.loads(body) if body else None
        finally:
            client.close()

    base = '/api/projects/1/annotations/'
    app.request(base, auth='', expected=401)

    def key(scope):
        return send('POST', '/api/personal_api_keys/', {
            'label': scope, 'scopes': [scope], 'scoped_teams': [1]}, 201)['value']

    reader = key('annotation:read')
    writer = key('annotation:write')
    app.request(base, {}, 403, auth=reader)
    app.request(base, expected=403, auth=key('project:read'))
    note = send('POST', base, {'content': ' shipping ', 'emoji': ' ', 'id': 42}, 201, writer)
    path = f"{base}{note['id']}/"
    check(note['scope'] == 'dashboard_item' and note['emoji'] is None and note['id'] != 42, 'Defaults')
    check(app.request(path, auth=reader)['content'] == 'shipping', 'Key read')
    send('PATCH', path, {'content': 'edited'}, 200, writer)
    send('DELETE', path, {}, 405)
    send('PATCH', path, {'deleted': True})
    app.request(path, expected=404)
    send('PUT', path, {'deleted': False}, 404)
    send('PATCH', path, {'deleted': False})
    for invalid in [{'scope': 'recording'}, {'scope': 'dashboard_item'}, {'scope': 'dashboard'},
                    {'emoji': 'x' * 17}, {'content': 'x' * 8193}, {'creation_type': 'bot'}, {'date_marker': 'now'}]:
        send('POST', base, invalid, 400)
    check(send('GET', base + '?scope=wrong', {}, 400)['detail'] == 'Invalid scope: wrong', 'Scope error')
    for query in ['date_from=bad', 'date_to=2026-02-30', 'date_from=2026-02-01&date_to=2026-01-01']:
        app.request(base + '?' + query, expected=400)
    stamp = '2026-01-01T00:00:00Z'
    for hidden in [True, False, None]:
        row = send('POST', base, {'content': 'Release beta', 'date_marker': stamp, 'scope': 'project',
                                  'hidden_in_user_interface': hidden, 'creation_type': 'GIT', 'emoji': '🚀'}, 201)
    check(row['date_marker'] == stamp and row['created_by']['type'] == 'human', 'Serializer')
    check(row == app.request(f"{base}{row['id']}/"), 'Detail serialization')
    page = app.request(base + '?search=Beta+release&date_from=' + stamp + '&date_to=' + stamp + '&limit=1')
    check(page['count'] == 3 and page['results'][0]['id'] == row['id'], 'Date and search ordering')
    check(app.request(page['next'])['results'][0]['id'] == row['id'] - 1, 'Tie break')
    check(app.request(base + '?hidden_in_user_interface=no')['count'] == 3, 'Null visibility')
    check(app.request(base + '?hidden_in_user_interface=YES')['count'] == 1, 'Hidden filter')
    app.request(path + '?scope=project', expected=404)
    send('PATCH', path + '?scope=project', {'deleted': True}, 404)
    check(app.request(base + '?scope=insight')['count'] == 1, 'Insight alias')
    for resource, field, scope in [('dashboards', 'dashboard_id', 'dashboard'), ('insights', 'dashboard_item', 'dashboard_item')]:
        root = f'/api/projects/1/{resource}/'
        body = {'name': 'Sales'}
        if resource == 'insights':
            body['query'] = {'kind': 'TrendsQuery', 'series': []}
        parent = send('POST', root, body, 201)['id']
        child = send('POST', base, {field: parent, 'scope': scope}, 201)
        check((child['dashboard_name'] or child['insight_name']) == 'Sales', 'Parent metadata')
        target = f"{base}{child['id']}/"
        send('PATCH', target, {field: None}, 400)
        attached = send('POST', base, {field: parent, 'scope': 'project'}, 201)
        send('PATCH', f'{root}{parent}/', {'deleted': True})
        app.request(target, expected=404)
        send('PATCH', target, {'scope': 'project'}, 404)
        send('POST', base, {field: parent}, 400)
        echo = f"{base}{attached['id']}/"
        send('PATCH', echo, {field: parent, 'content': 'edited'})
        send('PATCH', echo, {'scope': scope}, 400)

    app.service.stop()
    app.start()
    check(app.request(path)['content'] == 'edited', 'Restart')
    org = app.request(ME)['organization']['id']
    project = send('POST', f'/api/organizations/{org}/projects/', {'name': 'Sibling'}, 201)['id']
    sibling = f'/api/environments/{project}/annotations/'
    app.request(sibling, expected=404, auth=reader)
    check(app.request(sibling)['count'] == 0, 'Private rows leaked')
    foreign = send('POST', f'/api/projects/{project}/dashboards/', {'name': 'Private'}, 201)
    send('POST', base, {'dashboard_id': foreign['id']}, 400)
    shared = send('POST', base, {'scope': 'organization'}, 201)['id']
    other = send('POST', '/api/organizations/', {'name': 'Other'}, 201)['teams'][0]['id']
    app.request(f'/api/projects/{other}/annotations/{shared}/', expected=404)
    send('PUT', f'{sibling}{shared}/', {'scope': 'project'})
    app.request(f'{base}{shared}/', expected=404)
    check(app.request(sibling)['count'] == 1, 'Organization scope takeover')
    print('PASS  Annotations, filters, parent visibility, restoration, scoped keys, tenancy and restart')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-annotations-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
