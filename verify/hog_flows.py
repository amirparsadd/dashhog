"""HTTP regressions for hog flows from
products/workflows/backend/presentation/views/hog_flow.py and
products/workflows/backend/test/test_transactional_email_workflows.py
(upstream test_the_stored_workflow_passes_the_workflows_api_validation:
create-as-active 201, retrieve 200, derived trigger) at verify/posthog.rev.

Parity-v1 scope: stored-row CRUD at /api/projects/1/hog_flows/ (list/detail/
create/update/hard-delete) plus hog_flow_templates stored-row CRUD.
Execution semantics (publish/run/invocations/schedules/metrics/revisions/
drafts), worker reloads, bytecode compilation and secret handling are
deferred (see analytics/hog_flows_api.blood header).
"""
from http.client import HTTPConnection
import json
from pathlib import Path
from urllib.parse import quote
import sys
import tempfile
from uuid import UUID

sys.dont_write_bytecode = True
from stack import App, Stack, check


TRIGGER = {'id': 'trigger-1', 'name': 'Trigger', 'type': 'trigger', 'config': {'type': 'manual'}}
EXIT = {'id': 'exit-1', 'name': 'Exit', 'type': 'exit', 'config': {}}
EDGES = [{'from': 'trigger-1', 'to': 'exit-1', 'type': 'continue'}]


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

    base = '/api/projects/1/hog_flows/'
    app.request(base, auth='', expected=401)

    listing = send('GET', base)
    check(listing['count'] == 0 and listing['results'] == [], f'empty list: {listing}')

    # Create (upstream: test_transactional_email_workflows.py:276-285).
    created = send('POST', base, {
        'name': 'Welcome flow',
        'actions': [TRIGGER, EXIT],
        'edges': EDGES,
    }, 201)
    UUID(created['id'])  # upstream ids are UUIDs (UUIDTModel), not integers
    check(created.get('name') == 'Welcome flow', f'create: {created}')
    check(created.get('status') == 'draft', f'default status: {created}')
    check(created.get('version') == 1, f'default version: {created}')
    check(created.get('trigger') == {'type': 'manual'}, f'derived trigger: {created}')
    check(created.get('exit_condition') == 'exit_on_conversion', f'default exit_condition: {created}')
    check(created.get('kind') == 'automation' and created.get('channels') == [], f'kind/channels: {created}')
    check(created.get('billable_action_types') == [], f'billable: {created}')
    check(created.get('tags') == [] and created.get('origin_product') is None, f'defaults: {created}')
    check(created.get('created_at', '').endswith('Z'), f'created_at: {created}')
    check(created.get('schedules') == [], f'full serializer schedules: {created}')
    check('source_record' not in created and 'entry_attempt_id' not in created,
          f'write-only fields leaked: {created}')

    detail = send('GET', f"{base}{created['id']}/")
    check(detail == created, f'detail round-trip: {detail} vs {created}')

    # Minimal list serializer omits full-only fields (hog_flow.py:3967-3999).
    listing = send('GET', base)
    check(listing['count'] == 1, f'list count: {listing}')
    check('schedules' not in listing['results'][0], f'minimal list leaked full fields: {listing}')
    check(listing['results'][0]['actions'] == [TRIGGER, EXIT], f'list actions: {listing}')

    # Update + filters.
    patched = send('PATCH', f"{base}{created['id']}/", {'name': 'Renamed flow', 'tags': ['welcome']})
    check(patched.get('name') == 'Renamed flow' and patched.get('tags') == ['welcome'], f'patch: {patched}')
    check(send('GET', base + '?status=draft')['count'] == 1, 'status filter hit')
    check(send('GET', base + '?status=active')['count'] == 0, 'status filter miss')
    check(send('GET', base + '?search=Renamed')['count'] == 1, 'search filter')
    check(send('GET', base + '?search=' + 'x' * 201, status=400) is not None, 'long search 400')
    check(send('GET', base + '?type=automation')['count'] == 1, 'type filter hit')
    check(send('GET', base + '?type=bogus', status=400) is not None, 'type filter 400')
    check(send('GET', base + '?origin_product=transactional_email_keys', status=400) is not None,
          'unlisted origin_product 400 (hog_flow.py:6516-6518)')
    check(send('GET', base + '?created_by=not-a-uuid', status=400) is not None, 'created_by 400')
    trigger_q = quote(json.dumps({'type': 'manual'}))
    check(send('GET', base + '?trigger=' + trigger_q)['count'] == 1, 'trigger filter')
    tags_q = quote(json.dumps(['welcome']))
    check(send('GET', base + '?tags=' + tags_q)['count'] == 1, 'tags filter')

    # Origin product drives kind (WorkflowKind, facade/enums.py).
    loop = send('POST', base, {
        'name': 'Loop flow', 'origin_product': 'loops',
        'actions': [TRIGGER, EXIT], 'edges': EDGES,
    }, 201)
    check(loop.get('kind') == 'loop', f'loop kind: {loop}')
    check(send('GET', base + '?type=loop')['count'] == 1, 'loop type filter')
    check(send('GET', base + '?origin_product=loops')['count'] == 1, 'origin filter')

    # Messaging steps drive channels/kind/billable_action_types.
    email_step = {'id': 'email-1', 'name': 'Email', 'type': 'function_email',
                  'config': {'template_id': 'template-email'}}
    messaging = send('POST', base, {
        'name': 'Email flow',
        'actions': [TRIGGER, email_step, EXIT],
        'edges': [{'from': 'trigger-1', 'to': 'email-1', 'type': 'continue'},
                  {'from': 'email-1', 'to': 'exit-1', 'type': 'continue'}],
    }, 201)
    check(messaging.get('channels') == ['email'], f'channels: {messaging}')
    check(messaging.get('kind') == 'messaging', f'messaging kind: {messaging}')
    check(messaging.get('billable_action_types') == ['function_email'], f'billable: {messaging}')

    # Row-scoped triggers force exit_only_at_end (hog_flow.py:4790-4791).
    row_trigger = {'id': 'trigger-1', 'name': 'Trigger', 'type': 'trigger',
                   'config': {'type': 'internal-event'}}
    scoped = send('POST', base, {
        'name': 'Scoped flow', 'exit_condition': 'exit_on_conversion',
        'actions': [row_trigger, EXIT], 'edges': EDGES,
    }, 201)
    check(scoped.get('exit_condition') == 'exit_only_at_end', f'row-scoped exit: {scoped}')

    # Pagination smoke.
    page = send('GET', base + '?limit=2&offset=0')
    check(page['count'] == 4 and len(page['results']) == 2, f'pagination: {page}')

    # Bad input is 400, never 503.
    send('POST', base, {'name': 'No actions'}, 400)
    send('POST', base, {'actions': [EXIT]}, 400)
    send('POST', base, {'actions': [TRIGGER, TRIGGER]}, 400)
    send('POST', base, {'actions': [TRIGGER, EXIT], 'status': 'live'}, 400)
    send('POST', base, {'actions': [{'id': 'x', 'type': 'webhook', 'config': {}}]}, 400)
    send('POST', base, {'name': 'x' * 401, 'actions': [TRIGGER, EXIT]}, 400)
    send('POST', base, {'actions': [TRIGGER, EXIT], 'source_record': 'Bad Record'}, 400)
    send('POST', base, {'actions': [TRIGGER, EXIT], 'tags': ['t'] * 11}, 400)
    send('POST', base, '{not json', 400, raw=True)
    send('POST', base, ['not', 'an', 'object'], 400)

    # 404 shapes: unknown UUID and malformed id (never 503 from the uuid cast).
    missing = send('GET', base + '00000000-0000-0000-0000-000000000000/', status=404)
    check(missing == {'detail': 'Not found.'}, f'404 shape: {missing}')
    send('GET', base + 'not-a-uuid/', status=404)

    # Hard DELETE -> 204 (hog_flow.py:6934-6936), then gone.
    send('DELETE', f"{base}{created['id']}/", status=204)
    send('GET', f"{base}{created['id']}/", status=404)
    send('DELETE', f"{base}{created['id']}/", status=404)

    # Unsupported methods.
    send('POST', f"{base}{loop['id']}/", {}, 405)
    send('DELETE', base, status=405)
    send('PATCH', base, {}, 405)

    # hog_flow_templates bonus: stored-row CRUD in the same file.
    tbase = '/api/projects/1/hog_flow_templates/'
    check(send('GET', tbase)['count'] == 0, 'empty templates list')
    tpl = send('POST', tbase, {
        'name': 'Welcome template', 'scope': 'team',
        'actions': [TRIGGER, EXIT], 'edges': EDGES,
    }, 201)
    UUID(tpl['id'])
    check(tpl.get('trigger') == {'type': 'manual'}, f'template derived trigger: {tpl}')
    check(tpl.get('scope') == 'team' and tpl.get('description') == '', f'template defaults: {tpl}')
    check(send('GET', f"{tbase}{tpl['id']}/") == tpl, 'template detail round-trip')
    renamed = send('PATCH', f"{tbase}{tpl['id']}/", {'name': 'Renamed template'})
    check(renamed.get('name') == 'Renamed template', f'template patch: {renamed}')
    # Global templates are code-stored and refused for writes (403).
    send('POST', tbase, {'name': 'G', 'scope': 'global', 'actions': [TRIGGER, EXIT]}, 403)
    send('PATCH', f"{tbase}{tpl['id']}/", {'scope': 'global'}, 403)
    # name/scope/actions required on create; sandbox steps refused in templates.
    send('POST', tbase, {'scope': 'team', 'actions': [TRIGGER, EXIT]}, 400)
    send('POST', tbase, {'name': 'X', 'actions': [TRIGGER, EXIT]}, 400)
    sandbox = {'id': 'sb-1', 'name': 'Sandbox', 'type': 'email_sandbox', 'config': {}}
    send('POST', tbase, {'name': 'X', 'scope': 'team', 'actions': [TRIGGER, sandbox, EXIT]}, 400)
    send('GET', tbase + 'not-a-uuid/', status=404)
    send('DELETE', f"{tbase}{tpl['id']}/", status=204)
    send('GET', f"{tbase}{tpl['id']}/", status=404)
    send('POST', f"{tbase}{loop['id']}/", {}, 405)
    print('PASS  hog flows parity-v1 CRUD')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-hogflows-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
