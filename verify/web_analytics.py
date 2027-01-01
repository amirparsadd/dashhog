"""HTTP cases adapted from products/web_analytics/backend/ at verify/posthog.rev:
WebAnalyticsFilterPresetViewSet (web/frontend/src/lib/api.ts
webAnalyticsFilterPresets: list/get/create/update, delete = PATCH deleted:true)
and the weekly_digest action (GET /web_analytics/weekly_digest/).

Requires the wiring reported with analytics/web_analytics.blood:
web_analytics_migrations() interpolated in pg_migrations() after
cohort_migrations(), and web_analytics_api() dispatched in scoped_route().
Divergences exercised here, by design: hard DELETE soft-deletes (upstream
forbids it), and weekly_digest/overview accept date_from/date_to to pin an
exact window (prior period = equal-length window before it).
"""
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

    base = '/api/projects/1/web_analytics_filter_presets/'
    app.request(base, auth='', expected=401)

    def send(method, path, data, status=200):
        from http.client import HTTPConnection
        client = HTTPConnection('127.0.0.1', app.port, timeout=10)
        try:
            client.request(method, path, json.dumps(data) if data is not None else None, {
                'Authorization': 'Bearer ' + app.admin, 'Content-Type': 'application/json'})
            response = client.getresponse()
            body = response.read()
            check(response.status == status, f'{method} {path}: {response.status}, expected {status}: {body[:200]}')
            return json.loads(body) if body else None
        finally:
            client.close()

    me = app.request('/api/users/@me/')
    check(me.get('id'), f'me serializer has no id: {me}')

    filters = {'properties': [{'key': '$host', 'value': 'example.com', 'operator': 'exact', 'type': 'event'}]}
    created = send('POST', base, {
        'name': 'Organic traffic', 'description': 'example.com only', 'filters': filters}, 201)
    check(created['name'] == 'Organic traffic' and created['description'] == 'example.com only', f'preset: {created}')
    check(len(created['short_id']) == 12, f'short_id: {created}')
    check(created['filters'] == filters, f'filters round-trip: {created}')
    check(created['pinned'] is False and created['deleted'] is False, f'preset flags: {created}')
    check(created['created_by'] and created['created_by']['id'] == me['id'], f'created_by: {created}')
    check(created['last_modified_by'] and created['last_modified_by']['id'] == me['id'], f'last_modified_by: {created}')

    send('POST', base, {'name': '  ', 'filters': {}}, 400)
    send('POST', base, {'name': 'x' * 401, 'filters': {}}, 400)
    send('POST', base, {'name': 'bad filters', 'filters': [1, 2]}, 400)
    send('POST', base, {'name': 'bad pinned', 'filters': {}, 'pinned': 'yes'}, 400)

    listed = app.request(base + '?order=-last_modified_at&limit=20')
    check(listed['count'] == 1 and listed['results'][0]['short_id'] == created['short_id'], f'list: {listed}')
    check(app.request(base + '?order=bogus', expected=400) is None, 'invalid order')
    check(app.request(base + created['short_id'] + '/')['name'] == 'Organic traffic', 'retrieve by short_id')

    renamed = send('PATCH', base + created['short_id'] + '/', {'name': 'Organic v2', 'pinned': True})
    check(renamed['name'] == 'Organic v2' and renamed['pinned'] is True, f'patch: {renamed}')
    check(renamed['filters'] == filters, f'patch keeps filters: {renamed}')
    send('PUT', base + created['short_id'] + '/', {'filters': {}}, 400)

    def capture(distinct, session, stamp, path, referrer=''):
        app.request('/batch/', {'api_key': app.token, 'batch': [{
            'event': '$pageview', 'distinct_id': distinct, 'uuid': str(uuid4()),
            'timestamp': stamp,
            'properties': {'$session_id': session, '$host': 'example.com',
                           '$pathname': path, '$referring_domain': referrer},
        }]}, auth='')

    # Prior week (2024-01-01..07): A one /pricing view from google.com, C one / view.
    capture('visitor-a', 's0', '2024-01-02T10:00:00Z', '/pricing', 'google.com')
    capture('visitor-c', 's9', '2024-01-03T10:00:00Z', '/')
    # Current week (2024-01-08..14): A two /pricing views (one session), B bounced.
    capture('visitor-a', 's1', '2024-01-08T10:00:00Z', '/pricing', 'google.com')
    capture('visitor-a', 's1', '2024-01-08T10:02:00Z', '/pricing', 'google.com')
    capture('visitor-b', 's2', '2024-01-10T10:00:00Z', '/pricing', 'google.com')

    digest_path = '/api/projects/1/web_analytics/weekly_digest/?date_from=2024-01-08&date_to=2024-01-14'
    digest = app.request(digest_path)
    check(digest['pageviews'] == {'current': 3, 'previous': 2, 'change': digest['pageviews']['change']}, f'pageviews: {digest}')
    check(digest['pageviews']['change']['percent'] == 50 and digest['pageviews']['change']['direction'] == 'Up',
          f"pageview change: {digest['pageviews']}")
    check(digest['visitors']['current'] == 2 and digest['visitors']['previous'] == 2, f"visitors: {digest['visitors']}")
    check(digest['sessions']['current'] == 2 and digest['sessions']['previous'] == 2, f"sessions: {digest['sessions']}")
    check(digest['bounce_rate']['current'] == 50.0 and digest['bounce_rate']['previous'] == 100.0,
          f"bounce_rate: {digest['bounce_rate']}")
    check(digest['avg_session_duration']['current'] == '1m', f"avg duration: {digest['avg_session_duration']}")
    check(digest['top_pages'][0]['path'] == '/pricing' and digest['top_pages'][0]['host'] == 'example.com'
          and digest['top_pages'][0]['visitors'] == 2, f"top_pages: {digest['top_pages']}")
    check(digest['top_pages'][0]['change']['percent'] == 100, f"top page change: {digest['top_pages']}")
    check(digest['top_sources'][0]['name'] == 'google.com' and digest['top_sources'][0]['visitors'] == 2,
          f"top_sources: {digest['top_sources']}")
    check(digest['goals'] == [], f"goals: {digest['goals']}")
    check(digest['metadata']['data_status'] == 'ok' and digest['metadata']['date_from'] == '2024-01-08'
          and digest['metadata']['date_to'] == '2024-01-14' and digest['metadata']['filter_test_accounts'] is False,
          f"metadata: {digest['metadata']}")
    overview = app.request('/api/projects/1/web_analytics/overview/?date_from=2024-01-08&date_to=2024-01-14')
    check(overview['pageviews']['current'] == 3, f'overview alias: {overview}')
    default = app.request('/api/projects/1/web_analytics/weekly_digest/')
    check(default['metadata']['date_from'] and default['metadata']['date_to'], f"default window: {default['metadata']}")
    app.request('/api/projects/1/web_analytics/weekly_digest/?days=0', expected=400)
    app.request('/api/projects/1/web_analytics/weekly_digest/?days=91', expected=400)
    app.request('/api/projects/1/web_analytics/weekly_digest/?compare=bogus', expected=400)

    # Frontend delete is PATCH deleted:true; hard DELETE soft-deletes too (divergence).
    send('PATCH', base + created['short_id'] + '/', {'deleted': True})
    app.request(base + created['short_id'] + '/', expected=404)
    check(app.request(base)['count'] == 0, 'deleted preset excluded from list')

    second = send('POST', base, {'name': 'Disposable', 'filters': {}}, 201)
    send('DELETE', base + second['short_id'] + '/', None, 204)
    app.request(base + second['short_id'] + '/', expected=404)
    print('PASS  Web analytics filter presets CRUD (+soft delete), weekly_digest/overview aggregation over $pageview')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-web-analytics-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
