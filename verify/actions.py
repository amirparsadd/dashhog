"""HTTP cases adapted from products/actions/backend/tests/api/test_action.py at verify/posthog.rev."""
import json
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

sys.dont_write_bytecode = True
from stack import App, Stack, check


def run(stack, binary):
    stack.postgres(('alpha',))
    stack.clickhouse()
    app = App(stack, binary, 'alpha')
    app.start()

    base = '/api/projects/1/actions/'
    app.request(base, auth='', expected=401)

    def send(method, path, data, status=200, auth=None):
        from http.client import HTTPConnection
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

    def capture(event, browser, distinct):
        app.request('/batch/', {'api_key': app.token, 'batch': [{
            'event': event, 'distinct_id': distinct, 'uuid': str(uuid4()),
            'timestamp': '2020-01-10T00:00:00Z',
            'properties': {'$browser': browser},
        }]}, auth='')

    capture('$pageview', 'Chrome', 'chrome-user')
    capture('$pageview', 'Chrome', 'chrome-user-2')
    capture('$pageview', 'Firefox', 'firefox-user')

    created = send('POST', base, {
        'name': 'Chrome pageviews',
        'steps': [{'event': '$pageview', 'properties': [
            {'key': '$browser', 'value': 'Chrome', 'operator': 'exact', 'type': 'event'}]}],
    }, 201)
    check(created['name'] == 'Chrome pageviews', f'action name: {created}')
    check(created['is_action'] is True and created['deleted'] is False, f'action flags: {created}')
    check(created['steps'][0]['event'] == '$pageview', f'action steps: {created}')
    check(created['steps'][0]['selector'] is None, f'step serializer: {created}')

    app.request(base, {'name': 'Chrome pageviews', 'steps': []}, expected=400)
    app.request(base, {'name': '  ', 'steps': []}, expected=400)
    app.request(base, {'name': 'Bad autocapture', 'steps': [{'event': '$autocapture', 'selector': 'a'}]}, expected=400)

    listed = app.request(base + '?search=Chrome')
    check(listed['count'] == 1 and listed['results'][0]['id'] == created['id'], f'list: {listed}')
    check(app.request(base + str(created['id']) + '/')['name'] == 'Chrome pageviews', 'retrieve')

    def trends(series):
        return app.request('/api/projects/1/query/', {'query': {
            'kind': 'TrendsQuery', 'series': [series],
            'dateRange': {'date_from': '2020-01-09', 'date_to': '2020-01-20'},
        }})

    by_event = trends({'kind': 'EventsNode', 'event': '$pageview', 'properties': [
        {'key': '$browser', 'value': 'Chrome', 'operator': 'exact', 'type': 'event'}]})
    by_action = trends({'kind': 'ActionsNode', 'id': created['id']})
    check(by_action['results'][0]['count'] == by_event['results'][0]['count'] == 2,
          f'action/event trend parity: {by_action} vs {by_event}')
    check(by_action['results'][0]['label'] == 'Chrome pageviews', f'action label: {by_action}')

    reader = send('POST', '/api/personal_api_keys/', {
        'label': 'reader', 'scopes': ['action:read'], 'scoped_teams': [1]}, 201)['value']
    check(app.request(base, auth=reader)['count'] == 1, 'scoped read key')
    app.request(base, {'name': 'Nope'}, expected=403, auth=reader)

    send('PATCH', base + str(created['id']) + '/', {'deleted': True})
    app.request(base + str(created['id']) + '/', expected=404)
    gone = trends({'kind': 'ActionsNode', 'id': created['id']})
    check(gone['results'][0]['count'] == 0, f'deleted action matches nothing: {gone}')
    print('PASS  Actions CRUD, duplicate-name rejection, Trends ActionsNode parity, scoped keys, soft delete')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-actions-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
