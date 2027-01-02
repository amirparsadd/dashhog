"""HTTP regressions for pipeline destinations from
products/cdp/backend/api/test/test_plugin.py and
products/cdp/backend/api/test/test_property_access.py at verify/posthog.rev.

Parity-v1 scope: stored-config CRUD at the exact upstream routers
(products/cdp/backend/routes.py) --
  /api/organizations/@current/pipeline_destinations/   (org-scoped Plugin)
  /api/projects/1/pipeline_destination_configs/        (team PluginConfig)
Plugin archive install-from-url, source editing, check_for_updates/upgrade,
activity logging and event delivery are deferred (see the header of
analytics/pipeline_api.blood).
"""
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
import tempfile

sys.dont_write_bytecode = True
from stack import App, Stack, check

SECRET = '**************** POSTHOG SECRET FIELD ****************'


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

    dests = '/api/organizations/@current/pipeline_destinations/'
    configs = '/api/projects/1/pipeline_destination_configs/'
    app.request(dests, auth='', expected=401)
    app.request(configs, auth='', expected=401)

    # --- pipeline_destinations (PluginViewSet filtered to destinations) ---
    listing = send('GET', dests)
    check(listing['count'] == 0 and listing['results'] == [], f'empty dest list: {listing}')
    check(send('GET', dests + 'unused/') == [], 'unused empty')

    created = send('POST', dests, {
        'url': 'https://github.com/PostHog/helloworldplugin?private_token=sekret',
        'plugin_type': 'repository',
        'capabilities': {'methods': ['onEvent']},
        'config_schema': [
            {'key': 'api_key', 'secret': True},
            {'key': 'channel', 'type': 'string'},
        ],
    }, 201)
    check(isinstance(created.get('id'), int), f'dest id: {created}')
    check(created.get('organization_id'), f'dest org: {created}')
    check(created.get('organization_name'), f'dest org name: {created}')
    # get_url strips the private token query (plugin.py get_url).
    check(created.get('url') == 'https://github.com/PostHog/helloworldplugin', f'url strip: {created}')
    check(created.get('capabilities') == {'methods': ['onEvent']}, f'capabilities: {created}')
    check(created.get('hog_function_migration_available') is False, f'migration flag: {created}')
    check('created_at' not in created, f'PluginSerializer has no timestamps: {created}')
    dest_id = created['id']

    detail = send('GET', f'{dests}{dest_id}/')
    check(detail == created, f'dest round-trip: {detail} vs {created}')
    check(send('GET', dests)['count'] == 1, 'dest list count')
    check(send('GET', dests + 'unused/') == [dest_id], 'unused lists unconfigured dest')

    patched = send('PATCH', f'{dests}{dest_id}/', {'name': 'Hello', 'is_global': True})
    check(patched.get('name') == 'Hello' and patched.get('is_global') is True, f'dest patch: {patched}')
    # Global plugins cannot be uninstalled upstream (destroy -> 400).
    send('DELETE', f'{dests}{dest_id}/', status=400)
    patched = send('PATCH', f'{dests}{dest_id}/', {'is_global': False})
    check(patched.get('is_global') is False, f'dest unglobal: {patched}')

    # Bad input is 400, never 503; read-only/foreign fields are ignored.
    send('POST', dests, {'name': 'no url'}, 400)
    send('POST', dests, {'url': 'https://x.example/r', 'plugin_type': 'nope'}, 400)
    send('POST', dests, {'url': 'https://x.example/r', 'capabilities': [1]}, 400)
    send('POST', dests, '{not json', 400, raw=True)
    send('POST', dests, ['not', 'an', 'object'], 400)
    send('GET', dests + '999999999/', status=404)
    send('GET', dests + 'not-a-number/', status=404)
    send('POST', f'{dests}{dest_id}/', {}, 405)

    second = send('POST', dests, {
        'url': 'https://example.com/webhook-dest', 'plugin_type': 'custom',
        'name': 'Second', 'organization_id': '00000000-0000-0000-0000-000000000000',
    }, 201)
    check(second.get('organization_id') == created.get('organization_id'), f'org forced: {second}')

    # --- pipeline_destination_configs (PluginConfigViewSet) ---
    clisting = send('GET', configs)
    check(clisting['count'] == 0 and clisting['results'] == [], f'empty cfg list: {clisting}')

    cfg = send('POST', configs, {
        'plugin': dest_id, 'order': 1, 'enabled': True,
        'config': {'api_key': 'real-secret', 'channel': '#general'},
    }, 201)
    check(cfg.get('plugin') == dest_id and cfg.get('team_id'), f'cfg create: {cfg}')
    check(cfg.get('plugin_info') is not None and cfg['plugin_info']['id'] == dest_id,
          f'cfg detail plugin_info: {cfg}')
    check(cfg.get('error') is None, f'cfg error: {cfg}')
    check(cfg.get('name') == patched.get('name'), f'cfg name falls back to plugin: {cfg}')
    # Secret config_schema fields are masked (plugin.py get_config).
    check(cfg.get('config', {}).get('api_key') == SECRET, f'cfg secret masked: {cfg}')
    check(cfg.get('config', {}).get('channel') == '#general', f'cfg plain kept: {cfg}')
    cfg_id = cfg['id']

    clisting = send('GET', configs)
    check(clisting['count'] == 1, f'cfg list: {clisting}')
    check(clisting['results'][0]['plugin_info'] is None, f'cfg list plugin_info null: {clisting}')
    check(clisting['results'][0]['config']['api_key'] == SECRET, f'cfg list masked: {clisting}')
    check(send('GET', dests + 'unused/') == [second['id']], 'unused excludes enabled-configured dest')

    cfg2 = send('POST', configs, {'plugin': second['id'], 'order': 2, 'name': 'Mine'}, 201)
    arranged = send('PATCH', configs + 'rearrange/', {'orders': {str(cfg_id): 5, str(cfg2['id']): 3}})
    check(arranged is None, f'rearrange null body: {arranged}')
    ordered = send('GET', configs)
    check([r['id'] for r in ordered['results']] == [cfg2['id'], cfg_id], f'rearrange order: {ordered}')

    patched_cfg = send('PATCH', f'{configs}{cfg_id}/', {'name': 'Renamed'})
    check(patched_cfg.get('name') == 'Renamed' and patched_cfg.get('plugin') == dest_id,
          f'cfg patch: {patched_cfg}')
    deleted_cfg = send('PATCH', f'{configs}{cfg_id}/', {'deleted': True})
    check(deleted_cfg.get('enabled') is False, f'cfg deleted disables: {deleted_cfg}')
    check(send('GET', configs)['count'] == 1, 'deleted cfg hidden from list')
    check(send('GET', f'{configs}{cfg_id}/')['id'] == cfg_id, 'deleted cfg still retrievable')

    # Config DELETE only disables (PluginConfigViewSet.destroy -> 204).
    send('DELETE', f'{configs}{cfg2["id"]}/', status=204)
    after = send('GET', f'{configs}{cfg2["id"]}/')
    check(after.get('enabled') is False, f'cfg delete disables: {after}')

    # Bad config input is 400, never 503.
    send('POST', configs, {'order': 1}, 400)
    send('POST', configs, {'plugin': 999999999, 'order': 1}, 400)
    send('POST', configs, {'plugin': second['id']}, 400)
    send('POST', configs, {'plugin': second['id'], 'order': 1, 'config': 'nope'}, 400)
    send('POST', configs, '{not json', 400, raw=True)
    send('GET', configs + '999999999/', status=404)
    send('GET', configs + 'not-a-number/', status=404)
    send('POST', f'{configs}{cfg_id}/', {}, 405)

    # Deleting a destination cascades its configs and removes it.
    send('DELETE', f'{dests}{second["id"]}/', status=204)
    send('GET', f'{dests}{second["id"]}/', status=404)
    send('GET', f'{configs}{cfg2["id"]}/', status=404)
    send('DELETE', f'{dests}{dest_id}/', status=204)
    send('GET', f'{configs}{cfg_id}/', status=404)
    check(send('GET', dests)['count'] == 0, 'dest list drained')
    print('PASS  pipeline destinations parity-v1 CRUD')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-pipeline-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
