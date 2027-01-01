"""Alerts CRUD adapted from products/alerts/backend presentation/views/alert.py
at verify/posthog.rev (AlertViewSet at projects/alerts, AlertSerializer).

Requires the orchestrator wiring reported in analytics/alerts.blood:
alerts_api(...) in server.blood scoped_route and alerts_migrate(pg) in
serve() (after dashboard_migrate, whose tables the targets live in).
"""
import json
import sys
import tempfile
from http.client import HTTPConnection
from pathlib import Path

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

    def alert_payload(**overrides):
        payload = {
            'name': 'Revenue drops',
            'target_type': 'insight',
            'target_id': insight_id,
            'threshold_kind': 'below',
            'threshold_value': 100,
            'frequency': 'daily',
            'channels': ['email'],
        }
        payload.update(overrides)
        return payload

    base = '/api/projects/1/alerts/'
    app.request(base, auth='', expected=401)

    board = send('POST', '/api/projects/1/dashboards/', {'name': 'Sales'}, 201)
    dashboard_id = board['id']
    query = {'kind': 'EventsQuery', 'after': 'all', 'select': ['distinct_id']}
    insight = send('POST', '/api/environments/1/insights/',
                   {'name': 'Events', 'query': query, 'dashboards': [dashboard_id]}, 201)
    insight_id = insight['id']

    created = send('POST', base, alert_payload(), 201)
    aid = created['id']
    check(created['name'] == 'Revenue drops', f'alert name: {created}')
    check(created['target_type'] == 'insight' and created['target_id'] == insight_id,
          f'alert target: {created}')
    check(created['threshold_kind'] == 'below' and created['threshold_value'] == 100,
          f'alert threshold: {created}')
    check(created['frequency'] == 'daily' and created['calculation_interval'] == 'daily',
          f'alert frequency: {created}')
    check(created['channels'] == ['email'] and created['enabled'] is True, f'alert channels: {created}')
    check(created['last_evaluated_at'] is None, f'alert last_evaluated_at: {created}')

    board_alert = send('POST', base, alert_payload(
        name='Signups spike', target_type='dashboard', target_id=dashboard_id,
        threshold_kind='above', threshold_value=5, frequency='real_time', channels=[]), 201)
    check(board_alert['target_type'] == 'dashboard' and board_alert['target_id'] == dashboard_id,
          f'dashboard alert: {board_alert}')

    # Validation mirrors upstream serializer/enum bounds from alerts.blood.
    for invalid in (
        alert_payload(name='  '),
        alert_payload(name='x' * 256),
        alert_payload(threshold_kind='sideways'),
        alert_payload(threshold_value='100'),
        alert_payload(target_id=0),
        alert_payload(target_id=1.5),
        alert_payload(target_id=999999),
        alert_payload(target_type='notebook'),
        alert_payload(frequency='fortnightly'),
        alert_payload(channels=['sms']),
        alert_payload(channels='email'),
        alert_payload(enabled='yes'),
    ):
        send('POST', base, invalid, 400)
    missing_threshold = alert_payload()
    del missing_threshold['threshold_value']
    send('POST', base, missing_threshold, 400)

    listed = app.request(base + '?search=Revenue')
    check(listed['count'] == 1 and listed['results'][0]['id'] == aid, f'list search: {listed}')
    check(app.request(base + '?target_type=dashboard')['count'] == 1, 'list target_type filter')
    check(app.request(base + '?enabled=true')['count'] == 2, 'list enabled filter')
    page = app.request(base + '?limit=1')
    check(page['count'] == 2 and page['next'] and 'offset=1' in page['next'], f'pagination: {page}')
    check(app.request(base + str(aid) + '/')['id'] == aid, 'retrieve')
    app.request(base + '999999/', expected=404)

    patched = send('PATCH', base + str(aid) + '/',
                   {'threshold_value': 42.5, 'calculation_interval': 'weekly', 'enabled': False})
    check(patched['threshold_value'] == 42.5 and patched['frequency'] == 'weekly'
          and patched['enabled'] is False, f'patch: {patched}')
    check(app.request(base + '?enabled=false')['count'] == 1, 'list disabled filter')
    send('PATCH', base + str(aid) + '/', {'frequency': 'fortnightly'}, 400)
    check(app.request(base + str(aid) + '/')['frequency'] == 'weekly', 'invalid patch left row unchanged')
    send('PATCH', base + '999999/', {'threshold_value': 1}, 404)
    send('PUT', base, alert_payload(), 405)

    app.service.stop()
    app.service.start()
    app.service.ready(lambda: http(app.port, "/_ready", timeout=2)[0] == 200)
    check(app.request(base + str(aid) + '/')['threshold_value'] == 42.5, 'alert survives restart')

    send('DELETE', base + str(aid) + '/', {}, 204)
    app.request(base + str(aid) + '/', expected=404)
    send('DELETE', base + str(aid) + '/', {}, 404)
    check(app.request(base)['count'] == 1, 'hard delete leaves other alerts')
    print('PASS  Alerts CRUD, threshold/frequency/channel validation, filters, pagination, hard delete, restart')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-alerts-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
