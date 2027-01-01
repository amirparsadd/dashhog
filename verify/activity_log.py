"""HTTP regressions for the activity log read surface at verify/posthog.rev.

Ported from (all at the pin):
- posthog/api/test/test_activity_log.py (TestActivityLog list + scope filter)
- posthog/api/advanced_activity_logs/test_pagination_ordering.py
  (cursor page_size, ascending-vs-default ordering, tied timestamps,
  cursor/ordering mismatch, follow tail polling)
- posthog/api/advanced_activity_logs/test_filters.py (advanced filters)

Upstream viewsets are list-only (ListModelMixin, viewset.py:427/:704);
this suite also pins the v1 detail read documented in
analytics/activity_log_api.blood. Rows are seeded directly into
dashhog.posthog_activitylog, mirroring upstream tests that create
ActivityLog.objects rows before GETting the endpoints (writers in
production are other verticals' log_activity side effects).
"""
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
import tempfile
from urllib.parse import quote

sys.dont_write_bytecode = True
from stack import App, ME, Stack, check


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
            check(response.status == status, f'{method} {path}: {response.status}, expected {status}: {body[:200]}')
            return json.loads(body) if body else None
        finally:
            client.close()

    def sql(statement):
        return stack.pg_query(stack.databases['alpha'], 'SET search_path=dashhog; ' + statement).removeprefix('SET\n')

    org = app.request(ME)['organization']['id']
    me = app.request(ME)
    admin_uuid = me['uuid']

    def uid(n):
        return f'00000000-0000-7000-8000-{n:012d}'

    # Seed stored rows (upstream tests create ActivityLog rows directly).
    # team 1 is the bootstrapped DashHog team; user_id 1 is the admin user.
    base_time = "2026-01-01T10:00:00Z"
    rows = []
    for i in range(12):
        rows.append(
            f"('{uid(i + 1)}',1,'{org}',1,'FeatureFlag','updated','{i}',"
            f"'{{\"name\": \"flag-{i}\"}}'::jsonb,'{base_time}'::timestamptz + interval '{i} minutes')")
    sql("INSERT INTO posthog_activitylog(id,team_id,organization_id,user_id,scope,activity,item_id,detail,created_at) VALUES "
        + ','.join(rows))
    sql("INSERT INTO posthog_activitylog(id,team_id,organization_id,user_id,scope,activity,item_id,detail,created_at,was_impersonated,is_system,client,ip_address,credential_type,credential_id) VALUES "
        f"('{uid(101)}',1,'{org}',1,'Insight','created','42','{{\"name\": \"Sales insight\"}}'::jsonb,'2026-01-01T12:00:00Z',false,false,'web','203.0.113.7','session','sess-1'),"
        f"('{uid(102)}',1,'{org}',NULL,'Dashboard','deleted','7','{{\"name\": \"Old board\"}}'::jsonb,'2026-01-01T12:05:00Z',NULL,true,'api','10.0.0.9','service_jwt','svc-secret'),"
        f"('{uid(103)}',1,'{org}',1,'Team','updated','team-1','{{\"name\": \"renamed\"}}'::jsonb,'2026-01-01T12:10:00Z',true,false,NULL,NULL,'session','sess-impersonated'),"
        f"('{uid(104)}',1,'{org}',1,'Loop','updated','9','{{\"name\": \"hidden loop\"}}'::jsonb,'2026-01-01T12:15:00Z'),"
        f"('{uid(105)}',NULL,'{org}',1,'Insight','created','org-only','{{\"name\": \"org scoped\"}}'::jsonb,'2026-01-01T12:20:00Z')")

    base = '/api/projects/1/activity_log/'
    adv = '/api/projects/1/advanced_activity_logs/'
    app.request(base, auth='', expected=401)
    app.request(adv, auth='', expected=401)

    # Empty-filter list: cursor mode has next/previous/results and no count
    # (TailFollowingCursorPagination include_count=False, viewset.py:314-315).
    listing = send('GET', base)
    check([r['item_id'] for r in listing['results'][:3]] == ['team-1', '7', '42'], f'default desc order: {listing}')
    check('count' not in listing and listing['next'] is None, f'cursor shape: {listing}')
    check(all(r['scope'] != 'Loop' for r in listing['results']), 'Loop rows must be excluded (viewset.py:72-75)')
    check(all(r['item_id'] != 'org-only' for r in listing['results']), 'org-scoped rows leak without the org-level flag')

    # Serializer shape (ActivityLogSerializer viewset.py:245-273): nested
    # UserBasicSerializer user, unread, credential masking (utils.py:72-74).
    by_item = {r['item_id']: r for r in listing['results']}
    insight = by_item['42']
    check(set(insight) == {'id', 'user', 'unread', 'team_id', 'organization_id', 'was_impersonated',
                            'is_system', 'client', 'ip_address', 'credential_type', 'credential_id',
                            'activity', 'item_id', 'scope', 'detail', 'created_at'}, f'serializer fields: {insight}')
    check(insight['user']['uuid'] == admin_uuid and insight['user']['type'] == 'human', f"user: {insight['user']}")
    check(insight['unread'] is True and insight['credential_id'] == 'sess-1', f"insight row: {insight}")
    check(by_item['7']['user'] is None and by_item['7']['credential_id'] is None, 'service_jwt credential must be hidden')
    team_row = by_item['team-1']
    check(team_row['credential_id'] is None, 'impersonated credential must be hidden')

    # Detail read (v1 addition over upstream list-only registration).
    detail = send('GET', f"{base}{insight['id']}/")
    check(detail == insight, f'detail round-trip: {detail} vs {insight}')
    check(send('GET', f"{adv}{insight['id']}/") == insight, 'advanced detail round-trip')
    missing = send('GET', base + '00000000-0000-7000-8000-000000000999/', status=404)
    check(missing == {'detail': 'Not found.'}, f'404 shape: {missing}')
    send('GET', base + 'not-a-uuid/', status=404)
    send('GET', base + f"{uid(104)}/", status=404)  # Loop row detail also hidden

    # Scope / item / user filters (test_activity_log.py:229-233;
    # safely_get_queryset viewset.py:457-471).
    flags = send('GET', base + '?scope=FeatureFlag&page=1&page_size=100')
    check(flags['count'] == 12 and all(r['scope'] == 'FeatureFlag' for r in flags['results']), f'scope filter: {flags}')
    check(send('GET', base + '?scope=Insight&item_id=42')['results'][0]['id'] == insight['id'], 'item_id filter')
    check(send('GET', base + '?scopes=Insight,Dashboard&page=1')['count'] == 2, 'scopes filter')
    check(send('GET', base + f'?user={admin_uuid}&page=1')['count'] == 14, 'user filter')
    send('GET', base + '?user=not-a-uuid', status=400)  # bad uuid is 400, never 503

    # Advanced filters (AdvancedActivityLogFilterManager filters.py:112ff).
    check(send('GET', adv + '?activities=created&page=1')['count'] == 1, 'activities filter')
    check(send('GET', adv + '?item_ids=42,7&page=1')['count'] == 2, 'item_ids filter')
    check(send('GET', adv + '?users=' + quote(f'["{admin_uuid}"]') + '&page=1')['count'] == 14, 'users JSON list filter')
    check(send('GET', adv + '?search_text=Sales')['results'][0]['id'] == insight['id'], 'search_text filter')
    check(send('GET', adv + '?start_date=2026-01-01T12:00:00Z&end_date=2026-01-01T12:15:00Z&page=1')['count'] == 3,
          'date range filter')
    check(send('GET', adv + '?is_system=true&page=1')['count'] == 1, 'is_system filter')
    check(send('GET', adv + '?was_impersonated=true&page=1')['count'] == 1, 'was_impersonated filter')
    check(send('GET', adv + '?clients=web&page=1')['count'] == 1, 'clients filter')
    check(send('GET', adv + '?ip_addresses=203.0.113.*&page=1')['count'] == 1, 'ip wildcard filter')
    for bad in ['?start_date=bad', '?end_date=2026-02-30', '?ip_addresses=999.0.0.1',
                '?is_system=maybe', '?detail_filters=not-json', '?schema=bogus']:
        send('GET', adv + bad, status=400)

    # Ordering (test_pagination_ordering: ascending opt-in, desc default):
    # item_id sequence of the FeatureFlag rows is 0..11 by created_at.
    asc = send('GET', adv + '?scope=FeatureFlag&ordering=created_at&page=1&page_size=100')
    check([r['item_id'] for r in asc['results']] == [str(i) for i in range(12)], f'ascending: {asc}')
    desc = send('GET', adv + '?scope=FeatureFlag&page=1&page_size=100')
    check([r['item_id'] for r in desc['results']] == [str(i) for i in reversed(range(12))], f'descending: {desc}')
    bad_ordering = send('GET', adv + '?ordering=scope', status=400)
    check(bad_ordering.get('attr') == 'ordering', f'ordering attr: {bad_ordering}')

    # Cursor pagination (test_cursor_page_size_is_honored + tied walk).
    first = send('GET', adv + '?scope=FeatureFlag&page_size=5')
    check(len(first['results']) == 5 and first['next'] is not None, f'cursor first page: {first}')
    seen, url = [], f"{adv}?scope=FeatureFlag&page_size=5"
    while url:
        page = send('GET', url)
        seen.extend(r['item_id'] for r in page['results'])
        url = page['next']
    check(seen == [str(i) for i in reversed(range(12))], f'cursor walk: {seen}')
    bad_size = send('GET', adv + '?page_size=99999', status=400)
    check(bad_size.get('attr') == 'page_size', f'page_size attr: {bad_size}')
    send('GET', adv + '?page_size=0', status=400)
    # Cursor minted under one ordering is rejected under the other (404).
    cursor = first['next'].split('cursor=')[1].split('&')[0]
    send('GET', f"{adv}?scope=FeatureFlag&ordering=created_at&cursor={cursor}", status=404)
    send('GET', adv + '?cursor=garbage', status=404)

    # Numbered pagination carries count/next/previous (viewset.py:354-367).
    page1 = send('GET', adv + '?scope=FeatureFlag&page=1&page_size=5')
    check(page1['count'] == 12 and page1['previous'] is None and page1['next'] is not None, f'page1: {page1}')
    page2 = send('GET', page1['next'])
    check([r['item_id'] for r in page2['results']] == ['6', '5', '4', '3', '2'], f'page2: {page2}')
    send('GET', adv + '?page=99&page_size=5', status=404)
    send('GET', adv + '?page=0', status=400)
    send('GET', adv + '?page=abc', status=400)

    # follow=true keeps the tail cursor usable (test_follow_*: exhausted
    # poll returns [] with a non-null next; new rows then appear).
    tail_base = adv + '?scope=FeatureFlag&ordering=created_at&page_size=100&follow=true'
    exhausted = send('GET', tail_base)
    check(len(exhausted['results']) == 12 and exhausted['next'] is not None, f'follow exhausted: {exhausted}')
    idle = send('GET', exhausted['next'])
    check(idle['results'] == [] and idle['next'] is not None, f'follow idle: {idle}')
    sql("INSERT INTO posthog_activitylog(id,team_id,organization_id,user_id,scope,activity,item_id,detail,created_at) VALUES "
        f"('{uid(201)}',1,'{org}',1,'FeatureFlag','updated','brand-new','{{\"name\": \"n\"}}'::jsonb,'2026-01-01T13:00:00Z')")
    check([r['item_id'] for r in send('GET', idle['next'])['results']] == ['brand-new'], 'follow picks up new rows')
    send('GET', adv + '?scope=FeatureFlag&ordering=created_at&page_size=100')['next'] is None or check(False, 'non-follow ascending stream must terminate')

    # available_filters: static filters from team rows (viewset.py:861-866);
    # detail_fields discovery is {} in v1.
    filters = send('GET', adv + 'available_filters/')
    check({s['value'] for s in filters['static_filters']['scopes']} >= {'FeatureFlag', 'Insight', 'Dashboard'},
          f"available scopes: {filters}")
    check(any(u['value'] == admin_uuid for u in filters['static_filters']['users']), f"available users: {filters}")
    check(filters['detail_fields'] == {}, f"detail_fields v1: {filters}")
    send('POST', adv + 'available_filters/', {}, status=405)

    # Write methods upstream forbids (list-only viewsets) -> 405, never 503.
    for method in ['POST', 'PUT', 'PATCH', 'DELETE']:
        send(method, base, {}, status=405)
        send(method, f"{base}{insight['id']}/", {}, status=405)
    # Export is deferred in v1 (upstream POST -> 202 via ExportedAsset).
    send('POST', adv + 'export/', {'format': 'csv'}, status=405)

    # Environments alias and sibling-project isolation.
    check(send('GET', '/api/environments/1/activity_log/?scope=Insight')['results'][0]['id'] == insight['id'],
          'environments alias')
    app.request('/api/projects/2/activity_log/', expected=404)

    # Restart: stored rows survive (migration is IF NOT EXISTS).
    app.service.stop()
    app.start()
    check(send('GET', f"{base}{insight['id']}/") == insight, 'detail after restart')
    print('PASS  Activity log parity-v1 read (list/detail, filters, cursor+page pagination, follow, tenancy)')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-activitylog-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
