"""Pinned dashboard add_insight, delete_tile, text tile and insight serializer regressions."""
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
import tempfile

sys.dont_write_bytecode = True
from stack import App, Stack, check, http


def run(stack, binary):
    stack.postgres(('alpha',))
    stack.clickhouse()
    app = App(stack, binary, 'alpha')
    app.start()

    def send(method, path, data, status=200):
        client = HTTPConnection('127.0.0.1', app.port, timeout=10)
        try:
            client.request(method, path, json.dumps(data), {
                'Authorization': 'Bearer ' + app.admin, 'Content-Type': 'application/json'})
            response = client.getresponse()
            body = response.read()
            check(response.status == status, f'{method} {path}: {response.status}, expected {status}')
            return json.loads(body) if body else None
        finally:
            client.close()

    boards = '/api/projects/1/dashboards/'
    insights = '/api/environments/1/insights/'
    app.request(boards, auth='', expected=401)
    board = send('POST', boards, {'name': 'Sales'}, 201)
    did = board['id']
    detail = f'{boards}{did}/'
    query = {'kind': 'EventsQuery', 'after': 'all', 'select': ['distinct_id']}
    item = send('POST', insights, {'name': 'Events', 'query': query, 'dashboards': [did]}, 201)
    iid = item['id']
    tile = item['dashboard_tiles'][0]['id']
    check(app.request(insights + '?short_id=' + item['short_id'])['results'][0]['id'] == iid, 'short_id')
    check(send('POST', detail + 'add_insight/', {'insight_id': iid})['id'] == tile, 'duplicate')
    send('POST', detail + 'delete_tile/', {'tile_id': tile}, 204)
    check(not app.request(detail)['tiles'], 'removed tile')
    check(send('POST', detail + 'add_insight/', {'insight_id': iid})['id'] == tile, 'restore')
    text = send('POST', detail + 'create_text_tile/', {'body': 'Notes'}, 201)
    send('POST', detail + 'update_text_tile/', {'tile_id': text['id'], 'body': 'Edited'})
    send('PATCH', detail, {'name': 'rollback', 'tiles': [{'id': tile, 'color': 'red'}, {'id': 999999}]}, 400)
    before = app.request(detail)
    check(before['name'] == 'Sales' and before['tiles'][0]['color'] is None, 'partial write')
    check(before['tiles'][1]['text']['body'] == 'Edited', 'text edit')
    result = app.request(detail + 'run_insights/?output_format=json')
    check(len(result['results']) == 1 and result['results'][0]['insight']['result'] == [], 'query execution')
    app.request(detail + 'run_insights/?tile_ids=999999', expected=400)
    second = send('POST', boards, {'name': 'Copy'}, 201)
    second_path = f"{boards}{second['id']}/"
    copied = send('POST', second_path + 'copy_tile/', {'fromDashboardId': did, 'tileId': text['id']})
    copied_id = copied['tiles'][0]['id']
    send('POST', second_path + 'update_text_tile/', {'tile_id': copied_id, 'body': 'Detached'})
    check(app.request(detail)['tiles'][1]['text']['body'] == 'Edited', 'shared text mutation')
    changed = send('PATCH', second_path, {'tiles': [{'id': copied_id, 'color': 'blue',
                    'layouts': {'sm': {'x': 0, 'y': 0, 'w': 6, 'h': 4}}}]})
    check(changed['tiles'][0]['layouts']['sm']['w'] == 6, 'layout update')
    page = app.request(boards + '?limit=1')
    check(page['count'] == 2 and app.request(page['next'])['previous'], 'pagination')
    chart = send('POST', insights, {'query': {'kind': 'TrendsQuery', 'series': []}}, 201)
    check(chart['query']['kind'] == 'InsightVizNode', 'chart wrapper')
    send('DELETE', f"{insights}{chart['id']}/", {}, 405)
    send('PATCH', f"{insights}{chart['id']}/", {'deleted': True})
    app.request(f"{insights}{chart['id']}/", expected=404)
    other = send('POST', '/api/projects/', {'name': 'Other'}, 201)['id']
    prefix = f'/api/projects/{other}/'
    app.request(prefix + f'dashboards/{did}/', expected=404)
    app.request(prefix + f'insights/{iid}/', expected=404)
    send('POST', prefix + 'insights/', {'query': query, 'dashboards': [did]}, 400)
    check(app.request(prefix + 'insights/')['count'] == 0, 'foreign placement rollback')
    foreign = send('POST', prefix + 'dashboards/', {'name': 'Private'}, 201)['id']
    send('PATCH', f'{insights}{iid}/', {'dashboards': [foreign]}, 400)
    send('POST', detail + 'move_tile/', {'to_dashboard': foreign, 'tile': {'id': tile}}, 404)
    app.service.stop()
    app.service.start()
    app.service.ready(lambda: http(app.port, "/_ready", timeout=2)[0] == 200)
    check(app.request(detail)['tiles'] == before['tiles'], 'lost or changed tiles on restart')
    send('DELETE', detail, {}, 405)
    send('PATCH', detail, {'deleted': True})
    app.request(detail, expected=404)
    check(not app.request(f'{insights}{iid}/')['dashboard_tiles'], 'deleted dashboard visible')
    print('PASS  Dashboard placements, text, query, rollback, isolation and restart')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-dashboard-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
