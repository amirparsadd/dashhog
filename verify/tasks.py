"""HTTP regressions for Tasks (core `tasks` CRUD) ported from upstream at verify/posthog.rev.

Upstream: products/tasks/backend/routes.py:47 (project-scoped `tasks` registration),
products/tasks/backend/presentation/views/api.py:679 TaskViewSet (list :781, retrieve :865,
create :1039 -> 201 :1200, update/partial_update :1286-1320, destroy :1322-1326 -> 204),
products/tasks/backend/tests/test_api.py (upstream behavioural suite; parity-v1 slice only
covers the CRUD happy path + validation/status shapes it exercises here).
"""
from http.client import HTTPConnection
import json
import re
import uuid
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

    def send(method, path, data=None, status=200, auth=None):
        client = HTTPConnection('127.0.0.1', app.port, timeout=10)
        try:
            client.request(method, path, json.dumps(data) if data is not None else None, {
                'Authorization': 'Bearer ' + (auth if auth is not None else app.admin),
                'Content-Type': 'application/json'})
            response = client.getresponse()
            body = response.read()
            check(response.status == status, f'{method} {path}: {response.status}, expected {status}; body={body!r}')
            return json.loads(body) if body else None
        finally:
            client.close()

    base = '/api/projects/1/tasks/'
    app.request(base, auth='', expected=401)

    listing = send('GET', base)
    check(listing['count'] == 0 and listing['results'] == [], f'empty list: {listing}')
    check(listing['next'] is None and listing['previous'] is None, f'pagination shape: {listing}')

    created = send('POST', base, {
        'title': 'Fix the thing',
        'description': 'Reproduce and fix',
        'origin_product': 'user_created',
        'repository': 'PostHog/posthog',
    }, 201)
    check(re.fullmatch(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', created['id']),
          f'uuid id: {created}')
    check(created['title'] == 'Fix the thing' and created['description'] == 'Reproduce and fix', f'create: {created}')
    check(created['origin_product'] == 'user_created' and created['runtime'] == 'acp', f'defaults: {created}')
    check(created['repositories'] == ['PostHog/posthog'] or created['repositories'] == ['posthog/posthog'],
          f'repository sync: {created}')
    check(created['task_number'] == 1 and created['slug'].endswith('-1'), f'slug/number: {created}')
    check(created['status'] == 'idle' and created['latest_run'] is None and created['created_by'] is None,
          f'status defaults: {created}')
    check(created['internal'] is False and created['archived'] is False and created['archived_at'] is None,
          f'flags: {created}')
    created['id'] = str(uuid.UUID(created['id']))

    detail = send('GET', f"{base}{created['id']}/")
    check(detail == created, f'detail round-trip: {detail} vs {created}')

    second = send('POST', base, {'description': 'Only a description here'}, 201)
    check(second['title'] == 'Only a description here', f'title derived from description: {second}')
    check(second['task_number'] == 2, f'second task_number: {second}')

    listing = send('GET', base)
    check(listing['count'] == 2, f'list count: {listing}')
    searched = send('GET', base + '?search=Only+a+description')
    check(searched['count'] == 1 and searched['results'][0]['id'] == second['id'], f'search: {searched}')
    by_origin = send('GET', base + '?origin_product=error_tracking')
    check(by_origin['count'] == 0, f'origin filter: {by_origin}')

    patched = send('PATCH', f"{base}{created['id']}/", {'title': 'Renamed', 'title_manually_set': True})
    check(patched['title'] == 'Renamed' and patched['title_manually_set'] is True, f'patch: {patched}')
    check(patched['description'] == 'Reproduce and fix', f'patch is partial: {patched}')
    put = send('PUT', f"{base}{created['id']}/", {'description': 'Updated via PUT'})
    check(put['description'] == 'Updated via PUT' and put['title'] == 'Renamed', f'put delegates to partial: {put}')

    archived = send('PATCH', f"{base}{created['id']}/", {'archived': True})
    check(archived['archived'] is True and archived['archived_at'], f'archived_at set: {archived}')
    check(send('GET', base)['count'] == 1, 'archived excluded from default list')
    check(send('GET', base + '?archived=true')['count'] == 1, 'archived=true list')
    check(send('GET', base + '?archived=all')['count'] == 2, 'archived=all list')

    # Validation: 400, never 503 (upstream TaskWriteSerializer, serializers.py:841ff).
    for invalid in [
        {'repository': 'no-slash'},
        {'repository': 'a/b/c'},
        {'origin_product': 'onboarding'},          # server-only origin (models.py:551-590)
        {'origin_product': 'signal_reportx'},
        {'title': 'x' * 256},
        {'title': 42},
        {'description': 42},
        {'runtime': 'nope'},
        {'repositories': ['a/b', 'a/b']},          # duplicates (serializers.py:835-838)
        {'repositories': ['a/b'] * 11},            # max_length=10 (serializers.py:879)
        {'repository': 'a/b', 'repositories': ['c/d']},  # conflict (serializers.py:1120-1124)
        {'archived': 'yes'},
        {'channel': 'not-a-uuid'},
        ['not', 'an', 'object'],
    ]:
        send('POST', base, invalid, 400)
    send('PATCH', f"{base}{created['id']}/", {'repository': 'bad'}, 400)

    # Unknown / malformed ids: upstream UUID lookup regex (api.py:347,692) -> 404 detail shape.
    missing = send('GET', f"{base}{uuid.uuid4()}/", status=404)
    check(missing == {'detail': 'Not found.'}, f'404 shape: {missing}')
    send('GET', base + 'not-a-uuid/', status=404)
    send('PATCH', f"{base}{uuid.uuid4()}/", {'title': 'x'}, 404)
    send('DELETE', f"{base}{uuid.uuid4()}/", status=404)

    # Unsupported methods on existing routes -> 405 (GenericViewSet without those actions).
    send('PUT', base, {'title': 'x'}, 405)
    send('PATCH', base, {'title': 'x'}, 405)
    send('DELETE', base, status=405)
    send('POST', f"{base}{created['id']}/", {'title': 'x'}, 405)

    # Restart persistence.
    app.service.stop()
    app.start()
    check(app.request(f"{base}{second['id']}/")['title'] == 'Only a description here', 'Restart persistence')

    # Delete is a soft delete upstream (api.py:1323-1326): 204, then detail 404 and list excludes it.
    send('DELETE', f"{base}{created['id']}/", status=204)
    send('GET', f"{base}{created['id']}/", status=404)
    send('DELETE', f"{base}{created['id']}/", status=404)
    check(send('GET', base + '?archived=all')['count'] == 1, 'deleted excluded from list')

    # Team scoping: a sibling project must not see alpha tasks (routes.py:47 team_id scope).
    org = app.request(ME)['organization']['id']
    project = send('POST', f'/api/organizations/{org}/projects/', {'name': 'Sibling'}, 201)['id']
    sibling = f'/api/environments/{project}/tasks/'
    check(send('GET', sibling)['count'] == 0, 'Sibling project leaked tasks')
    send('GET', f"{sibling}{second['id']}/", status=404)

    print('PASS  tasks parity-v1 CRUD (auth, CRUD, validation, 404/405, soft delete, scoping, restart)')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-tasks-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
