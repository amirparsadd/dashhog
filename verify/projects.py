"""One owner, two organizations and multiple projects sharing PostgreSQL and ClickHouse.

Exercise posthog/api/{project,user}.py selection, name validation, and permissions
using the disposable PostgreSQL cluster described in verify/stack.md.
"""
import json
from http.client import HTTPConnection
from pathlib import Path
import sys
import tempfile
from uuid import uuid4

sys.dont_write_bytecode = True
from stack import App, EVENTS, ME, Stack, check
from stack_services import http


def run(stack, binary):
    stack.postgres(('alpha',))
    stack.clickhouse()
    stack.redis()
    app = App(stack, binary, 'alpha')
    app.start()

    def edit(method, path, body=None, expected=200):
        client = HTTPConnection('127.0.0.1', app.port, timeout=5)
        try:
            client.request(method, path, json.dumps(body or {}), {
                'Authorization': 'Bearer ' + app.admin, 'Content-Type': 'application/json'})
            response = client.getresponse()
            raw = response.read()
            check(response.status == expected, f'{method} {path}: expected {expected}, got {response.status}')
            return json.loads(raw) if raw else None
        finally:
            client.close()

    first = app.request(ME)
    org = first['organization']['id']
    base = f'/api/organizations/{org}/projects/'
    other = edit('POST', base, {'name': ' Second '}, 201)
    project = other['id']
    token = other['api_token']
    check(project == other['project_id'] and project != 1 and token != app.token, 'Project must have a unique token and share its root team ID')
    check(other['name'] == 'Second', 'Project name was not trimmed')
    edit('POST', base, {'name': ' SeConD '}, 409)
    edit('PATCH', f'/api/projects/{project}/', {'name': ' DASHHOG '}, 409)
    check(app.request('/api/projects/@current/')['id'] == project, 'Creating a project did not select it')
    check(app.request(f'{base}@current/')['id'] == project, 'Nested current project mismatch')
    check(app.request('/api/projects/?search=seconD')['count'] == 1, 'Search failed')
    check(app.request(base)['count'] == 2, 'Expected two projects')
    check(len(app.request(ME)['organization']['teams']) == 2, 'User context omitted sibling teams')
    check(app.request(f'/project/{project}/_app_context')['app_context']['current_team']['id'] == project,
          'Deferred app context resolved wrong project')
    app.request(f'/api/environments/{project}/', auth=token, expected=401)
    for tid, key in [(1, app.token), (project, token)]:
        path = f'/api/projects/{tid}/feature_flags/'
        f = edit('POST', path, {'key': 'isolation', 'active': tid != 1, 'filters': {'groups': [{}]}}, 201)
        check(f['team_id'] == tid, 'Flag written under wrong team')
        foreign = project if tid == 1 else 1
        app.request(f'/api/projects/{foreign}/feature_flags/{f["id"]}/', expected=404)
        edit('PATCH', f'/api/projects/{foreign}/feature_flags/{f["id"]}/', {'active': False}, 404)
        result = app.request('/flags/', {'api_key': key, 'distinct_id': 'same-id'}, auth='')
        check(bool(result.get('featureFlags', {}).get('isolation')) == (tid != 1), 'Wrong flags for SDK token')
        app.request('/capture/', {'api_key': key, 'uuid': str(uuid4()), 'distinct_id': f'person-{tid}', 'event': 'e'}, auth='')
        app.request('/batch/', {'api_key': key, 'batch': [{'distinct_id': f'person-{tid}', 'event': 'b'}]}, auth='')

    def rows(tid):
        return app.request(f'/api/environments/{tid}/query/', EVENTS)['results']

    for tid in (1, project):
        check([r[1] for r in rows(tid)] == [f'person-{tid}'] * 2, 'Capture or query crossed project boundaries')
    app.request('/capture/', {'api_key': token, 'distinct_id': 'another', 'event': 'e'}, auth='')
    check(len(rows(1)) == 2 and len(rows(project)) == 3, 'Cache invalidation crossed project boundaries')

    second = edit('POST', '/api/organizations/', {'name': 'Other org'}, 201)
    org2 = second['id']
    other_base = f'/api/organizations/{org2}/projects/'
    default = second['teams'][0]
    check(app.request('/api/organizations/@current/')['id'] == org2, 'New organization was not selected')
    app.request(base + '@current/', expected=404)
    app.request(other_base + str(project) + '/', expected=404)
    edit('PATCH', other_base + str(project) + '/', {'name': 'bad'}, 404)
    check(app.request(other_base)['count'] == 1, 'Organization list leaked projects')
    check(edit('POST', other_base, {}, 201)['name'] == 'Default project 2', 'Default name not unique')
    edit('POST', other_base, {'name': 'Second'}, 201)
    edit('PATCH', ME, {'set_current_team': project, 'set_current_organization': org2}, 400)
    check(app.request('/api/organizations/@current/')['id'] == org2, 'Invalid switch changed organization')
    edit('PATCH', ME, {'set_current_team': project})
    check(app.request(ME)['organization']['id'] == org, 'Team selection did not switch org')
    edit('PATCH', ME, {'set_current_organization': org2})
    check(app.request(ME)['team']['id'] == default['id'], 'Organization selection must use its first team')

    keys = '/api/personal_api_keys/'
    settings = {'label': 'Analytics', 'scoped_teams': [project, default['id']], 'scoped_organizations': [org],
                'scopes': ['query:read', 'project:read', 'organization:read', 'user:read']}
    for bad in [{'scopes': ['unknown:read']}, {'scoped_teams': [999999]}, {'expires_at': '2000-01-01'}]:
        edit('POST', keys, {**settings, **bad}, 400)
    created = edit('POST', keys, settings, 201)
    secret = created['value']
    detail = f"{keys}{created['id']}/"
    check(secret.startswith('phx_') and secret not in json.dumps(app.request(keys)), 'Secret exposed in list')
    check('hash_value' not in app.request(detail), 'Key hash exposed')
    check(app.request('/api/projects/', auth=secret)['count'] == 1, 'Key leaked projects')
    check(app.request('/api/organizations/', auth=secret)['count'] == 1, 'Key leaked organizations')
    user = app.request(ME, auth=secret)
    check(user['team']['id'] == project and len(user['organizations']) == 1
          and len(user['organization']['teams']) == 1, 'Key leaked context')
    for tid in (1, default['id'], '@current'):
        app.request(f'/api/projects/{tid}/query/', EVENTS, 404, auth=secret)
    query = f'/api/environments/{project}/query/'
    check(len(app.request(query, EVENTS, auth=secret)['results']) == 3, 'Scoped query failed')
    app.request(keys, settings, 403, auth=secret)
    app.request(f'/api/projects/{project}/feature_flags/', {}, 403, auth=secret)
    app.request(f'/api/projects/{project}/persons/', expected=403, auth=secret)
    rotated = edit('POST', detail + 'roll/')['value']
    app.request(query, EVENTS, 401, auth=secret)
    edit('PATCH', detail, {'scopes': ['project:read', 'person:read', 'feature_flag:write']})
    app.request(f'/api/projects/{project}/persons/batch_by_distinct_ids/', {'distinct_ids': ['another']}, auth=rotated)
    app.request(f'/api/projects/{project}/feature_flags/', {'key': 'scoped'}, 201, auth=rotated)
    app.request('/api/projects/1/feature_flags/', {'key': 'scoped'}, 404, auth=rotated)
    app.request(query, EVENTS, 403, auth=rotated)

    app.service.stop()
    app.service.start()
    app.service.ready(lambda: http(app.port, '/_ready')[0] == 200)
    check(app.request(ME)['team']['id'] == default['id'], 'Selection did not persist across restart')
    check(len(rows(project)) == 3, 'Events did not persist across restart')
    app.request(f'{base}{project}/', auth=rotated)
    database = stack.databases['alpha']
    stack.pg_query(database, f"UPDATE dashhog.posthog_organizationmembership SET level=1 WHERE organization_id='{org}'")
    app.request(f'/api/projects/{project}/', expected=404)
    app.request(f'/api/organizations/{org}/', expected=404)
    app.request(f'{base}{project}/', expected=404, auth=rotated)
    edit('PATCH', ME, {'set_current_team': project}, 400)
    stack.pg_query(database, f"UPDATE dashhog.posthog_organizationmembership SET level=15 WHERE organization_id='{org}'")
    stack.pg_query(database, "UPDATE dashhog.posthog_personalapikey SET expires_at=now()-interval '1 minute'")
    app.request(f'{base}{project}/', expected=401, auth=rotated)
    edit('PATCH', detail, {'expires_at': None})
    app.request(f'{base}{project}/', auth=rotated)
    edit('DELETE', detail, expected=204)
    app.request(f'{base}{project}/', expected=401, auth=rotated)

    context = f'/project/{project}/_app_context'
    marker = f"dashhog:v1:{other['uuid']}:default_event_info:{project}"
    for event in ('$screen', '$pageview'):
        app.request('/capture/', {'api_key': token, 'distinct_id': 'mobile', 'event': event}, auth='')
        info = app.request(context)['app_context']
        check(info['has_screen'] and info['has_pageview'] == (event == '$pageview'), 'Wrong event context')
        check(bool(stack.redis_cmd('GET', marker)) == (event == '$pageview'), 'Incorrect Redis marker')
    check(not app.request('/project/1/_app_context')['app_context']['has_screen'], 'Cache leaked across teams')
    stack.ch.stop()
    check(app.request(context)['app_context']['has_pageview'], 'Cache miss with ClickHouse offline')
    stack.ch.start()
    stack.ch.ready(lambda: http(app.port, '/_ready')[0] == 200)
    edit('DELETE', f'/api/organizations/{org2}/', expected=204)
    app.request(other_base, expected=404)
    check(app.request(ME)['team']['id'] == 1, 'Deleted organization remained selected')
    edit('DELETE', f'/api/projects/{project}/', expected=204)
    app.request(f'/api/projects/{project}/', expected=404)
    app.request('/capture/', {'api_key': token, 'event': 'e', 'distinct_id': 'person'}, expected=401, auth='')
    check(len(rows(1)) == 2, 'Remaining project data changed')
    print('PASS  Membership, personal key scopes and lifecycle, flags, Redis context fallback, event isolation, restart and deletion')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-projects-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
