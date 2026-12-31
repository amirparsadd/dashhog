"""HTTP cases adapted from posthog/api/test/test_event_definition.py at verify/posthog.rev."""
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
import tempfile
from uuid import uuid4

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

    base = '/api/projects/1/event_definitions/'
    app.request(base, auth='', expected=401)

    def key(scope):
        return send('POST', '/api/personal_api_keys/', {
            'label': scope, 'scopes': [scope], 'scoped_teams': [1]}, 201)['value']

    reader = key('event_definition:read')
    writer = key('event_definition:write')
    app.request(base, {}, 403, auth=reader)
    app.request(base, expected=403, auth=key('project:read'))
    row = send('POST', base, {'name': 'purchase', 'tags': ['important']}, 201, writer)
    path = base + row['id'] + '/'
    check(row['created_at'] is None and row['last_seen_at'] is None, 'Manual timestamps')
    check(row == app.request(path, auth=reader), 'Detail')
    for bad in [{}, {'name': 'purchase'}, {'name': ' '}, {'name': 'x', 'enforcement_mode': 'reject'}]:
        send('POST', base, bad, 400)
    check(send('POST', base, {'name': 'x', 'description': 'unsupported'}, 400) == {
        'type': 'validation_error', 'code': 'invalid_input', 'attr': 'description',
        'detail': 'This field is not supported by this deployment.'}, 'OSS metadata')
    app.request(base + 'by_name/', expected=400)
    app.request(base + 'by_name/?name=missing', expected=404)
    app.request(base + 'invalid/', expected=404)
    send('PATCH', path, {'primary_property': ' '}, 400)
    send('PATCH', path, {'primary_property': 'sku'}, auth=writer)
    org = app.request(ME)['organization']['id']
    project = send('POST', f'/api/organizations/{org}/projects/', {'name': 'Sibling'}, 201)
    other = f"/api/environments/{project['id']}/event_definitions/"
    app.request(other + row['id'] + '/', expected=404)
    foreign = send('POST', other, {'name': 'purchase'}, 201)
    bulk = base + 'bulk_update_tags/'
    update = send('POST', bulk, {'ids': [row['id'], foreign['id']], 'action': 'add', 'tags': ['billing']})
    check(update == {'updated': [{'id': row['id'], 'tags': ['billing', 'important']}],
                     'skipped': [{'id': foreign['id'], 'reason': 'Not found'}]}, 'Bulk project isolation')
    for action, tags, expected in [('remove', ['billing'], ['important']), ('set', [], [])]:
        change = send('POST', bulk, {'ids': [row['id']], 'action': action, 'tags': tags})
        check(change['updated'][0]['tags'] == expected, 'Bulk ' + action)
    send('POST', bulk, {'ids': ['bad'], 'action': 'set', 'tags': []}, 400)
    send('PUT', path, {'name': 'purchase', 'primary_property': 'sku', 'tags': ['important']})
    batch = [dict(event=name, distinct_id='abc', properties={}, uuid=str(uuid4()), timestamp='2020-01-01T00:00:00Z')
             for name in ['purchase', 'purchase', 'installed_app', 'rated_app', '$pageview', 'entered_free_trial']]
    app.request('/batch/', {'api_key': app.token, 'batch': batch}, auth='')
    app.events.extend(batch)
    seen = app.request(path)
    check(seen['created_at'] and seen['last_seen_at'] and seen['primary_property'] == 'sku', 'First capture')
    send('PATCH', path, {'primary_property': 'product', 'tags': ['edited']})
    before = app.request(path)
    app.request('/batch/', {'api_key': app.token, 'batch': batch}, auth='')
    check(before == app.request(base + 'by_name/?name=purchase'), 'Retry preserves UUID and edits')
    check(app.request(other + 'by_name/?name=purchase') == foreign, 'Scoped ingestion')
    check(app.request(base + 'primary_properties/?names=x&names=purchase') == {
        'primary_properties': {'purchase': 'product'}}, 'Repeated names')
    send('PATCH', path, {'primary_property': None})
    check(app.request(base + 'primary_properties/') == {'primary_properties': {}}, 'Clear primary')
    send('POST', base, {'name': 'watched_movie'}, 201)

    def names(query):
        return [r['name'] for r in app.request(base + '?' + query)['results']]

    check(names('event_type=event_posthog') == ['$pageview'], 'Built-in type')
    check(len(names('event_type=event_custom')) == 5, 'Custom type')
    check(names('search=pgeview&fuzzy_search=true') == ['$pageview'], 'Fuzzy fallback')
    check(names('search=pgeview&fuzzy_search=true&event_type=event_custom') == [], 'Filtered fallback')
    check(names('search=APP') == ['rated_app', 'installed_app'], 'Shortest first')
    check(names('search=app&ordering=name') == ['installed_app', 'rated_app'], 'Explicit ordering')
    check(names('names=purchase,rated_app&names=watched_movie&ordering=-name') ==
          ['watched_movie', 'rated_app', 'purchase'], 'Exact names')
    check(names('tags=%5B%22edited%22%5D') == ['purchase'], 'Tag filter')
    check(len(names('tags=true&excluded_properties=%5B%22purchase%22%5D')) == 5, 'Excluded names')
    check(names('exclude_stale=true') == ['watched_movie'], 'Keep never seen')
    check(names('offset=99999999999999999999') == [], 'Clamp offset')
    for query in ['event_type=events', 'limit=', 'offset=-1', 'limit=0']:
        app.request(base + '?' + query, expected=400)
    page = app.request(base + '?ordering=name&limit=2')
    second = app.request(page['next'])
    check(page['count'] == 6 and not page['count_is_capped'] and
          app.request(second['previous'])['results'] == page['results'], 'Pagination')
    send('PATCH', ME, {'set_current_team': 1})
    app.service.stop()
    app.start()
    check(app.request(path)['tags'] == ['edited'], 'Restart')
    send('DELETE', path, {}, 204)
    app.request(path, expected=404)
    check(app.request(other)['count'] == 1, 'Delete isolation')
    db = stack.databases[app.db]
    env = stack.pg_query(db, """
        INSERT INTO dashhog.posthog_team(uuid,organization_id,project_id,name,api_token)
        SELECT gen_random_uuid(),organization_id,project_id,'Staging',gen_random_uuid()::text
        FROM dashhog.posthog_team WHERE id=1 RETURNING id
    """).splitlines()[0]
    staging = f'/api/environments/{env}/event_definitions/'
    stage = send('POST', staging, {'name': 'from_other_env'}, 201)
    check(app.request(base + stage['id'] + '/') == stage, 'Shared project definition')
    stack.pg_query(db, """
        INSERT INTO dashhog.posthog_eventdefinition(team_id,name) VALUES(1,'legacy')
    """)
    check(app.request(staging + 'by_name/?name=legacy')['name'] == 'legacy', 'Legacy team fallback')
    send('POST', staging, {'name': 'legacy'}, 400)
    stack.pg_query(db, """
        INSERT INTO dashhog.posthog_eventdefinition(team_id,project_id,name)
        SELECT 1,1,'seed_'||i FROM generate_series(1,50001) i
    """)
    large = app.request(base + '?limit=2&offset=10001')
    check(large['count'] == 10000 and large['count_is_capped'] and large['next'], 'Beyond count cap')
    check(app.request(base + '?search=seed&limit=1')['count'] == 50001, 'Exact sparse count')
    print('PASS  Event definitions, pagination, tags, project isolation, ingestion retries and restart')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-event-definitions-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
