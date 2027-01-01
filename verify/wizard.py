"""HTTP regressions for wizard sessions from upstream
products/wizard/backend/tests/sessions/test_session_presentation.py
at verify/posthog.rev (routes.py:14, sessions views.py:136-342,
serializers.py:20-100, logic lifecycle.py:28-173).

Scope parity-v1: stored-row list/retrieve/latest/upsert only.
SSE streaming/pubsub and the killswitch are out of scope; `stream`
returns the upstream WSGI-branch 204 after workflow_id validation.
wizard/runs and the other wizard resources are deferred (runs
dispatches Temporal workflows upstream).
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

    def payload(**overrides):
        data = {
            'session_id': 'onboarding-nextjs-2026-05-19T10:00:00Z',
            'workflow_id': 'onboarding',
            'skill_id': 'nextjs',
            'started_at': '2026-05-19T10:00:00Z',
            'run_phase': 'running',
            'tasks': [
                {'id': '1', 'title': 'Install Next.js plugin', 'status': 'in_progress'},
                {'id': '2', 'title': 'Configure plugin with API key', 'status': 'pending'},
            ],
        }
        data.update(overrides)
        return data

    base = '/api/projects/1/wizard/sessions/'
    app.request(base, auth='', expected=401)

    listing = send('GET', base)
    check(listing['count'] == 0 and listing['results'] == [], f'empty list: {listing}')

    # test_create_session / test_create_session_attributes_run_to_authenticated_user
    created = send('POST', base, payload(handoff_text='    indented code block\n\n# Setup report'), 201)
    check(created.get('session_id') == 'onboarding-nextjs-2026-05-19T10:00:00Z', f'create: {created}')
    check(created.get('workflow_id') == 'onboarding' and created.get('skill_id') == 'nextjs', f'create fields: {created}')
    check(created.get('run_phase') == 'running' and len(created.get('tasks', [])) == 2, f'create tasks: {created}')
    check(created.get('team_id') == 1 and 'run_id' not in created, f'create team: {created}')
    check(created.get('created_by') and created['created_by'].get('email'), f'created_by attribution: {created}')
    check(created.get('is_stale') is False, f'fresh running session is not stale: {created}')

    # test_retrieve_by_session_id
    detail = send('GET', base + 'onboarding-nextjs-2026-05-19T10:00:00Z/')
    check(detail.get('workflow_id') == 'onboarding', f'retrieve: {detail}')

    # test_retrieve_unknown_session_returns_404
    missing = send('GET', base + 'does-not-exist/', status=404)
    check(missing == {'detail': 'Not found.'}, f'404 shape: {missing}')

    # test_repost_same_session_id_upserts + test_handoff_text_persists_across_pushes_without_it
    reposted = send('POST', base, payload(
        run_phase='completed',
        tasks=[{'id': '1', 'title': 'Install SDK', 'status': 'completed'}]), 200)
    check(reposted.get('run_phase') == 'completed' and len(reposted.get('tasks', [])) == 1, f'upsert: {reposted}')
    check(reposted.get('handoff_text') == '    indented code block\n\n# Setup report', f'handoff preserved: {reposted}')
    check(send('GET', base)['count'] == 1, 'upsert must not duplicate the row')

    # test_event_plan_and_error_persisted (separate session)
    send('POST', base, payload(
        session_id='onboarding-nextjs-error-1', run_phase='error',
        event_plan={'events': [{'name': '$pageview'}]},
        error={'type': 'TimeoutError', 'message': 'Anthropic API timed out'}), 201)
    fetched = send('GET', base + 'onboarding-nextjs-error-1/')
    check(fetched.get('event_plan') == {'events': [{'name': '$pageview'}]}, f'event_plan: {fetched}')
    check(fetched.get('error', {}).get('message') == 'Anthropic API timed out', f'error: {fetched}')
    check(fetched.get('is_stale') is False, f'error phase is never stale: {fetched}')

    # test_sensitive_pending_input_is_stored_without_prompt_text
    send('POST', base, payload(
        session_id='onboarding-nextjs-ask-1', pending_input={
            'id': 'ask-1', 'asked_at': '2026-05-19T10:05:00Z',
            'question_count': 1, 'sensitive': True, 'prompts': ['Paste your API key']}), 201)
    asked = send('GET', base + 'onboarding-nextjs-ask-1/')
    check('prompts' not in asked.get('pending_input', {}), f'sensitive prompts stripped: {asked}')
    check(asked.get('pending_input', {}).get('sensitive') is True, f'sensitive flag: {asked}')
    check('asked_at' in asked.get('pending_input', {}), f'asked_at survives read: {asked}')

    # test_list_returns_sessions_ordered_by_started_at_desc (incl. limit=1.0 query form)
    send('POST', base, payload(
        session_id='onboarding-nextjs-2026-05-19T19:00:00Z',
        started_at='2026-05-19T19:00:00Z'), 201)
    listing = send('GET', base)
    check(listing['results'][0]['started_at'] == '2026-05-19T19:00:00Z', f'list order: {listing}')
    second_page = send('GET', base + '?limit=1.0&offset=1.0')
    check(second_page['count'] == 4 and len(second_page['results']) == 1, f'second page: {second_page}')

    # test_list_filters_by_workflow_and_skill + test_list_empty_skill_id_is_ignored
    filtered = send('GET', base + '?workflow_id=onboarding&skill_id=django')
    check(filtered['count'] == 0, f'skill filter: {filtered}')
    unfiltered_skill = send('GET', base + '?workflow_id=onboarding&skill_id=')
    check(unfiltered_skill['count'] == 4, f'empty skill ignored: {unfiltered_skill}')

    # test_list_rejects_invalid_pagination
    send('GET', base + '?limit=invalid', status=400)

    # test_latest_returns_most_recent_session_for_workflow / skill narrowing / 204
    latest = send('GET', base + 'latest/?workflow_id=onboarding')
    check('results' not in latest and latest.get('session_id') == 'onboarding-nextjs-2026-05-19T19:00:00Z', f'latest: {latest}')
    send('GET', base + 'latest/?workflow_id=onboarding&skill_id=django', status=204)
    send('GET', base + 'latest/?workflow_id=no-such-workflow', status=204)
    send('GET', base + 'latest/', status=400)  # test_latest_requires_workflow_id

    # test_invalid_enum_payload_rejected + test_malformed_pending_input_is_rejected
    send('POST', base, payload(session_id='bad-phase-1', run_phase='exploded'), status=400)
    send('POST', base, payload(session_id='bad-task-1', tasks=[{'id': '1', 'title': 'x', 'status': 'pizza'}]), status=400)
    send('POST', base, payload(session_id='bad-pending-1', pending_input={
        'id': 'ask-1', 'sensitive': False, 'prompts': ['q'] * 11}), status=400)
    check(send('GET', base)['count'] == 4, 'rejected payloads must not write rows')

    # test_disallowed_verb_returns_405 (http_method_names get/post only)
    send('DELETE', base + 'onboarding-nextjs-2026-05-19T10:00:00Z/', status=405)
    send('PUT', base + 'onboarding-nextjs-2026-05-19T10:00:00Z/', payload(), status=405)
    send('PATCH', base, payload(), status=405)

    # stream: workflow_id required (test_stream_requires_workflow_id). With
    # it, v1 returns the upstream WSGI-branch 204 (no SSE in v1).
    send('GET', base + 'stream/', status=400)
    send('GET', base + 'stream/?workflow_id=onboarding', status=204)

    print('PASS  wizard parity-v1 sessions CRUD')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-wizard-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
