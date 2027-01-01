"""HTTP regressions for workflow_tasks from products/workflows at verify/posthog.rev.

Upstream: products/workflows/backend/routes.py:41-43 registers
workflow_tasks on the projects router; the GenericViewSet at
products/workflows/backend/presentation/views/workflow_tasks.py:208 has
only create() (:239), returning {"id","run_id"} with 201, or 200 on an
idempotency-key replay (:354-357). Serializer validation is at
:78-196. Tests ported/narrowed from
products/workflows/backend/tests/api/test_workflow_tasks_api.py:
test_a_request_without_a_prompt_is_rejected (:117-127) and
TestWorkflowTaskCreateSerializer (:130-175); the scoped-JWT auth and
422 owner cases (:70-115) are deferred with the tasks service (see the
Blood file header) and central DashHog auth is exercised instead.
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

    def send(method, path, data=None, status=200, auth=None):
        client = HTTPConnection('127.0.0.1', app.port, timeout=10)
        try:
            client.request(method, path, json.dumps(data) if data is not None else None, {
                'Authorization': 'Bearer ' + (auth if auth is not None else app.admin),
                'Content-Type': 'application/json'})
            response = client.getresponse()
            body = response.read()
            check(response.status == status, f'{method} {path}: {response.status}, expected {status}: {body[:300]}')
            return json.loads(body) if body else None
        finally:
            client.close()

    base = '/api/projects/1/workflow_tasks/'
    app.request(base, auth='', expected=401)

    # GenericViewSet with only create: reads/writes other than POST 405,
    # detail paths are not routed (404).
    check(send('GET', base, status=405).get('detail') == 'Method "get" not allowed.', 'collection GET 405')
    send('PATCH', base, {'prompt': 'p'}, 405)
    send('PUT', base, {'prompt': 'p'}, 405)
    send('DELETE', base, status=405)
    missing = send('GET', base + '00000000-0000-0000-0000-000000000000/', status=404)
    check(missing.get('detail') == 'Not found.', f'404 shape: {missing}')
    send('POST', base + '00000000-0000-0000-0000-000000000000/', {'prompt': 'p'}, 404)
    send('GET', base + 'x/y/', status=404)

    # Minimal create (test_accepts_a_minimal_request :172-175): prompt only.
    created = send('POST', base, {'prompt': 'look into the alert'}, 201)
    UUID(created['id'])
    check(created.get('run_id') is None and set(created) == {'id', 'run_id'}, f'create: {created}')

    full = send('POST', base, {
        'prompt': 'triage the alert', 'title': 'Alert', 'event': {'id': 'ev-1'},
        'repositories': ['Org/Repo'], 'model': 'gpt-test', 'reasoning_effort': 'high',
        'connectors': ['inst-1'], 'skills': ['error-triage'],
        'slack_context': {'integration_id': 7, 'channel': 'C1', 'thread_ts': '1.0'},
        'output_fields': {'verdict': 'string', 'count': 'number'},
        'output_field_descriptions': {'verdict': 'the verdict'},
        'sandbox_environment': '00000000-0000-0000-0000-000000000001',
        'posthog_mcp_scopes': 'full', 'max_parallel_tasks': 3,
    }, 201)
    UUID(full['id'])
    check(full['id'] != created['id'], 'distinct creates')

    # Idempotent replay: same key returns the existing task with 200
    # (upstream :354-357); a different key creates a new row.
    keyed = {'prompt': 'retry me', 'idempotency_key': 'wf-run-1'}
    first = send('POST', base, keyed, 201)
    replay = send('POST', base, keyed, 200)
    check(replay['id'] == first['id'], f'idempotent replay: {first} vs {replay}')
    other = send('POST', base, {'prompt': 'retry me', 'idempotency_key': 'wf-run-2'}, 201)
    check(other['id'] != first['id'], 'different key creates')

    # environments alias, same rows (DashHog alias convention).
    env_created = send('POST', '/api/environments/1/workflow_tasks/', {'prompt': 'aliased'}, 201)
    UUID(env_created['id'])

    # Serializer rejections (test_workflow_tasks_api.py:130-170): each is
    # a 400 naming the field, never a 503.
    bad_cases = [
        ({}, 'prompt'),
        ({'prompt': ''}, 'prompt'),
        ({'prompt': '   '}, 'prompt'),
        ({'title': 'no prompt'}, 'prompt'),
        ({'prompt': 'p', 'max_parallel_tasks': 0}, 'max_parallel_tasks'),
        ({'prompt': 'p', 'max_parallel_tasks': 101}, 'max_parallel_tasks'),
        ({'prompt': 'p', 'posthog_mcp_scopes': 'admin'}, 'posthog_mcp_scopes'),
        ({'prompt': 'p', 'connectors': 'inst-1'}, 'connectors'),
        ({'prompt': 'p', 'skills': 'error-triage'}, 'skills'),
        ({'prompt': 'p', 'skills': [{'name': 'error-triage'}]}, 'skills'),
        ({'prompt': 'p', 'skills': [f's-{i}' for i in range(21)]}, 'skills'),
        ({'prompt': 'p', 'event': 'boom'}, 'event'),
        ({'prompt': 'p', 'slack_context': {'integration_id': 1, 'thread_ts': '1.0'}}, 'slack_context'),
        ({'prompt': 'p', 'slack_context': {'integration_id': 'not-a-pk', 'channel': 'C1', 'thread_ts': '1.0'}}, 'slack_context'),
        ({'prompt': 'p', 'output_fields': {'verdict': 'object'}}, 'output_fields'),
        ({'prompt': 'p', 'output_fields': {'task-result': 'string'}}, 'output_fields'),
        ({'prompt': 'p', 'output_fields': {'pr_urls': 'string'}}, 'output_fields'),
        ({'prompt': 'p', 'output_fields': {}}, 'output_fields'),
        ({'prompt': 'p', 'repositories': ['bad']}, 'repositories'),
        ({'prompt': 'p', 'repository': 'bad'}, 'repository'),
        ({'prompt': 'p', 'repositories': ['a/b', 'A/B']}, 'repositories'),
        ({'prompt': 'p', 'sandbox_environment': 'not-a-uuid'}, 'sandbox_environment'),
        ({'prompt': 'p', 'title': 'x' * 256}, 'title'),
    ]
    for payload, field in bad_cases:
        rejected = send('POST', base, payload, 400)
        check(field in rejected, f'400 names {field}: {payload} -> {rejected}')

    send('POST', base, 'not an object', 400)
    check(send('POST', base, {'prompt': 'still works'}, 201)['id'], 'create after rejections')

    # Restart persistence of the keyed row (replay still resolves).
    app.service.stop()
    app.start()
    check(send('POST', base, keyed, 200)['id'] == first['id'], 'idempotent replay after restart')
    print('PASS  workflow_tasks parity-v1 create (201/200 idempotent, 400/404/405)')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-workflow_tasks-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
