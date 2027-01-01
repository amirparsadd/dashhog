"""HTTP regressions for LLM evaluations.

Ported from products/ai_observability/backend/api/test/test_evaluations.py
at verify/posthog.rev (TestEvaluationConfigsApi: unauthenticated 401,
test_can_create_evaluation_config, test_can_retrieve_list_of_evaluation_configs,
test_can_filter_evaluations_by_evaluation_type, test_can_search_evaluation_configs,
test_can_get_single_evaluation_config, test_can_edit_evaluation_config,
test_delete_method_returns_405, test_deleted_evaluation_configs_not_returned,
_create_payload at line 2938), narrowed to parity-v1 evaluations CRUD.
The overview/test_hog/test_on_sample/sample_traffic actions, runs,
score distributions, reports and provider-key validation are deferred
with the Blood implementation.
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
            body = json.dumps(data) if data is not None else None
            client.request(method, path, body, {
                'Authorization': 'Bearer ' + (auth if auth is not None else app.admin),
                'Content-Type': 'application/json'})
            response = client.getresponse()
            raw = response.read()
            check(response.status == status, f'{method} {path}: {response.status}, expected {status}')
            return json.loads(raw) if raw else None
        finally:
            client.close()

    base = '/api/projects/1/evaluations/'
    app.request(base, auth='', expected=401)

    listing = send('GET', base)
    check(listing['count'] == 0 and listing['results'] == [], f'empty list: {listing}')

    # Upstream _create_payload (test_evaluations.py:2938): hog/boolean.
    created = send('POST', base, {
        'name': 'Test Evaluation',
        'description': 'Test Description',
        'evaluation_type': 'hog',
        'evaluation_config': {'source': 'return true'},
        'output_type': 'boolean',
    }, 201)
    check(created.get('name') == 'Test Evaluation', f'create: {created}')
    check(created.get('evaluation_type') == 'hog' and created.get('output_type') == 'boolean',
          f'create types: {created}')
    check(created.get('evaluation_config') == {'source': 'return true'},
          f'create config: {created}')
    check(created.get('output_config') == {'allows_na': False, 'true_is_failure': False},
          f'create output defaults: {created}')
    check(created.get('enabled') is False and created.get('status') == 'paused',
          f'create disabled by default: {created}')
    check(created.get('deleted') is False and created.get('target') == 'generation'
          and created.get('conditions') == [] and created.get('directory_id') is None
          and created.get('model_configuration') is None and created.get('created_by') is None
          and 'user_access_level' in created, f'create defaults: {created}')
    eval_id = created['id']
    detail_path = f'{base}{eval_id}/'

    send('POST', base, {'evaluation_type': 'hog', 'output_type': 'boolean'}, 400)
    send('POST', base, {'name': '  ', 'evaluation_type': 'hog', 'output_type': 'boolean'}, 400)
    send('POST', base, {'name': 'x', 'evaluation_type': 'bogus', 'output_type': 'boolean'}, 400)
    send('POST', base, {'name': 'x', 'evaluation_type': 'hog', 'output_type': 'bogus'}, 400)
    send('POST', base, {'name': 'x', 'evaluation_type': 'hog', 'output_type': 'boolean',
                        'evaluation_config': []}, 400)
    send('POST', base, {'name': 'x', 'evaluation_type': 'hog', 'output_type': 'boolean',
                        'enabled': 'yes'}, 400)
    send('POST', base, {'name': 'x', 'evaluation_type': 'hog', 'output_type': 'boolean',
                        'directory_id': 'not-a-uuid'}, 400)
    send('POST', base, {'name': 'x', 'evaluation_type': 'sentiment', 'output_type': 'sentiment',
                        'target': 'trace'}, 400)
    send('POST', base, {'name': 'x', 'evaluation_type': 'hog', 'output_type': 'boolean',
                        'model_configuration': {'provider': 'openai', 'model': 'gpt-5-mini'}}, 400)
    send('POST', base, 'not an object', 400)

    second = send('POST', base, {
        'name': 'Accuracy Evaluation',
        'description': 'Tests accuracy',
        'evaluation_type': 'hog',
        'evaluation_config': {'source': 'return 7;'},
        'output_type': 'numeric',
        'output_config': {'min': 0, 'max': 10},
        'enabled': True,
        'conditions': [{'id': 'cond-1', 'rollout_percentage': 50, 'properties': []}],
    }, 201)
    check(second.get('enabled') is True and second.get('status') == 'active',
          f'enabled derives active status: {second}')
    check(second.get('output_config', {}).get('allows_na') is False
          and second.get('output_config', {}).get('min') == 0, f'numeric defaults: {second}')
    check(len(second.get('conditions', [])) == 1, f'conditions: {second}')

    detail = send('GET', detail_path)
    check(detail.get('id') == eval_id and detail.get('evaluation_config') == {'source': 'return true'},
          f'detail: {detail}')

    # PATCH: name/output_config merge over stored config (upstream partial
    # update keeps saved keys), enabled toggles status.
    patched = send('PATCH', detail_path, {'name': 'Renamed evaluation',
                                          'evaluation_config': {'source': 'return false'},
                                          'output_config': {'allows_na': True}})
    check(patched.get('name') == 'Renamed evaluation'
          and patched.get('evaluation_config') == {'source': 'return false'}
          and patched.get('output_config') == {'allows_na': True, 'true_is_failure': False},
          f'patch: {patched}')
    patched = send('PATCH', detail_path, {'enabled': True})
    check(patched.get('enabled') is True and patched.get('status') == 'active', f'patch enable: {patched}')
    patched = send('PATCH', detail_path, {'enabled': False})
    check(patched.get('enabled') is False and patched.get('status') == 'paused', f'patch disable: {patched}')

    # PUT is a full update: required fields enforced, config replaced.
    send('PUT', detail_path, {'name': 'Put'}, 400)
    put = send('PUT', detail_path, {'name': 'Put Evaluation', 'evaluation_type': 'hog',
                                    'evaluation_config': {'source': 'return 1'},
                                    'output_type': 'boolean', 'output_config': {}})
    check(put.get('name') == 'Put Evaluation' and put.get('evaluation_config') == {'source': 'return 1'},
          f'put: {put}')

    check([r['id'] for r in send('GET', base + '?search=accuracy')['results']] == [second['id']],
          'search filter')
    check(send('GET', base + '?evaluation_type=hog')['count'] == 2, 'evaluation_type filter')
    send('GET', base + '?evaluation_type=numeric', None, 400)
    check([r['id'] for r in send('GET', base + '?enabled=true')['results']] == [second['id']],
          'enabled filter')
    check(send('GET', base + '?directory_id__isnull=true')['count'] == 2, 'directory isnull filter')
    check([r['id'] for r in send('GET', base + f"?id__in={second['id']}")['results']] == [second['id']],
          'id__in filter')
    send('GET', base + '?evaluation_type=bogus', None, 400)
    send('GET', base + '?order_by=bogus', None, 400)
    send('GET', base + '?id__in=not-a-uuid', None, 400)
    ordered = send('GET', base + '?order_by=name')
    check([r['name'] for r in ordered['results']] == ['Accuracy Evaluation', 'Put Evaluation'],
          f'order_by name: {ordered}')
    page = send('GET', base + '?limit=1')
    check(page['count'] == 2 and len(page['results']) == 1 and page['next'], f'pagination: {page}')
    check(send('GET', page['next'])['results'][0]['id'] != page['results'][0]['id'], 'second page')

    # Hard delete forbidden (ForbidDestroyModel): 405 with empty body.
    send('DELETE', detail_path, status=405)
    send('POST', detail_path, {}, 405)
    send('PATCH', base, {'name': 'x'}, 405)
    missing = send('GET', base + '00000000-0000-0000-0000-000000000000/', None, 404)
    check('No evaluation' in missing.get('detail', ''), f'404 shape: {missing}')
    send('GET', base + 'not-a-uuid/', None, 404)

    # Soft delete via PATCH {deleted: true}; hidden from list/detail, but
    # still updatable (PUT/PATCH queryset includes deleted rows upstream).
    deleted = send('PATCH', detail_path, {'deleted': True})
    check(deleted.get('deleted') is True, f'soft delete: {deleted}')
    send('GET', detail_path, None, 404)
    check(send('GET', base)['count'] == 1, 'list excludes soft-deleted')
    restored = send('PATCH', detail_path, {'deleted': False})
    check(restored.get('deleted') is False, f'undelete: {restored}')
    check(send('GET', detail_path).get('id') == eval_id, 'restored detail readable')

    env_base = '/api/environments/1/evaluations/'
    check(send('GET', env_base)['count'] == 2, 'environments alias')

    app.service.stop()
    app.start()
    check(app.request(detail_path)['name'] == 'Put Evaluation', 'Restart persistence')
    print('PASS  LLM evaluations parity-v1 CRUD')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-evaluations-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
