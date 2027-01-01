"""Data management activity regressions at verify/posthog.rev.

Upstream surface (posthog/api/data_management.py:9-23): DataManagementViewSet
is a GenericViewSet with a single GET `activity` action (detail=False) that
returns load_all_activity(scope_list=["EventDefinition",
"PropertyDefinition"], team_id=..., limit, page) paginated by
activity_page_response (posthog/models/activity_logging/activity_page.py:
18-50; load_all_activity at activity_log.py:1380-1385, Django Paginator
semantics at :1324-1344). There is no upstream test file for this viewset at
the pin; row shapes follow ActivityLogSerializer
(posthog/models/activity_logging/serializers.py:47-86). As upstream tests
for activity feeds seed ActivityLog rows directly, this port seeds
dashhog.posthog_activitylog directly too.
"""
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
import tempfile
from uuid import UUID

sys.dont_write_bytecode = True
from stack import App, ME, Stack, check


def run(stack, binary):
    stack.postgres(('alpha',))
    stack.clickhouse()
    app = App(stack, binary, 'alpha')
    app.start()
    db = stack.databases['alpha']

    def send(method, path, data=None, status=200):
        client = HTTPConnection('127.0.0.1', app.port, timeout=10)
        try:
            body = json.dumps(data) if data is not None else None
            client.request(method, path, body, {
                'Authorization': 'Bearer ' + app.admin,
                'Content-Type': 'application/json'})
            response = client.getresponse()
            raw = response.read()
            check(response.status == status,
                  f'{method} {path}: {response.status}, expected {status}: {raw[:300]}')
            return json.loads(raw) if raw else None
        finally:
            client.close()

    base = '/api/projects/1/data_management/'
    activity = base + 'activity/'
    app.request(activity, auth='', expected=401)

    empty = send('GET', activity)
    check(empty == {'results': [], 'next': None, 'previous': None, 'total_count': 0},
          f'empty activity: {empty}')

    owner = app.request(ME)
    # psql appends the "INSERT 0 1" command tag after RETURNING output;
    # keep only the id line or it leaks into the seeding SQL below.
    other_team = stack.pg_query(db, """
        INSERT INTO dashhog.posthog_team(uuid,organization_id,project_id,name,api_token)
        SELECT gen_random_uuid(), organization_id, project_id, 'Other team', 'phc_other_team_token'
        FROM dashhog.posthog_team WHERE id=1
        RETURNING id
    """).splitlines()[0].strip()

    def seed(team, user, is_system, activity_name, scope, item_id, detail, when, client):
        stack.pg_query(db, f"""
            INSERT INTO dashhog.posthog_activitylog
                (team_id,user_id,is_system,was_impersonated,client,activity,item_id,scope,detail,created_at)
            VALUES({team},{user},{'true' if is_system else 'false'},false,
                   {f"'{client}'" if client else 'NULL'},'{activity_name}','{item_id}','{scope}',
                   '{detail}'::jsonb, now() - interval '{when}')
        """)

    # Newest first in the feed: the system PropertyDefinition row, then the
    # owner's EventDefinition row. The Insight row (excluded scope) and the
    # other team's row must never appear.
    seed(1, 'NULL', True, 'changed', 'PropertyDefinition', '7',
         '{"name":"$browser","type":"String","changes":[{"type":"PropertyDefinition","action":"changed","field":"name","before":"browser","after":"$browser"}]}',
         '1 hour', None)
    seed(1, 1, False, 'created', 'EventDefinition', '42',
         '{"name":"purchase","changes":[{"type":"EventDefinition","action":"created","field":"name","after":"purchase"}]}',
         '2 hours', 'mcp')
    seed(1, 1, False, 'created', 'Insight', '9', '{"name":"An insight"}', '30 minutes', None)
    seed(other_team, 1, False, 'created', 'EventDefinition', '42',
         '{"name":"purchase"}', '30 minutes', None)

    listing = send('GET', activity)
    check(listing['total_count'] == 2, f'total_count: {listing}')
    check(listing['next'] is None and listing['previous'] is None, f'pagination links: {listing}')
    results = listing['results']
    check([r['scope'] for r in results] == ['PropertyDefinition', 'EventDefinition'],
          f'scope filter/order: {results}')
    for row in results:
        UUID(row['id'])
        check(row['created_at'].endswith('Z'), f'created_at: {row}')

    system_row, user_row = results
    check(system_row['user'] == {'first_name': 'System', 'email': None, 'is_system': True},
          f'system user: {system_row}')
    check(system_row['is_system'] is True and system_row['client'] is None, f'system row: {system_row}')
    check(system_row['item_id'] == '7' and system_row['detail']['name'] == '$browser',
          f'system detail: {system_row}')
    check(system_row['detail']['changes'][0]['after'] == '$browser', f'change kept: {system_row}')

    check(user_row['user'] == {'first_name': owner['first_name'], 'email': owner['email']},
          f'owner user: {user_row}')
    check(user_row['activity'] == 'created' and user_row['client'] == 'mcp', f'user row: {user_row}')
    check(user_row['was_impersonated'] is False and user_row['is_system'] is False, f'user row: {user_row}')
    check(user_row['detail']['changes'][0]['before'] is None, f'change before: {user_row}')

    # Environments alias resolves to the same team feed.
    alias = send('GET', '/api/environments/1/data_management/activity/')
    check(alias['total_count'] == 2, f'environments alias: {alias}')

    # Pagination: limit/page (activity_page.py), Django Paginator semantics.
    first = send('GET', activity + '?limit=1&page=1')
    check(first['total_count'] == 2 and len(first['results']) == 1, f'page 1: {first}')
    check('page=2' in first['next'] and 'limit=1' in first['next'], f'next link: {first}')
    check(first['previous'] is None, f'page 1 previous: {first}')
    second = send('GET', activity + '?limit=1&page=2')
    check(len(second['results']) == 1 and second['results'][0]['id'] == user_row['id'], f'page 2: {second}')
    check('page=1' in second['previous'] and second['next'] is None, f'page 2 links: {second}')
    past_end = send('GET', activity + '?limit=1&page=3')
    check(past_end['results'] == [] and past_end['total_count'] == 2, f'past-end page: {past_end}')
    check(past_end['next'] is None and 'page=2' in past_end['previous'], f'past-end links: {past_end}')

    # Bad pagination params are 400 with DRF IntegerField messages, never 503.
    bad_limit = send('GET', activity + '?limit=0', status=400)
    check(bad_limit == {'limit': ['Ensure this value is greater than or equal to 1.']}, f'limit=0: {bad_limit}')
    bad_page = send('GET', activity + '?page=abc', status=400)
    check(bad_page == {'page': ['A valid integer is required.']}, f'page=abc: {bad_page}')
    send('GET', activity + '?page=-1', status=400)

    # GenericViewSet has no other handlers: collection/detail are 405 and
    # only GET is defined on the activity action.
    denied = send('POST', activity, {}, status=405)
    check(denied == {'detail': 'Method "post" not allowed.'}, f'POST activity: {denied}')
    send('DELETE', activity, status=405)
    send('GET', base, status=405)
    send('POST', base, {}, status=405)
    send('GET', base + '42/', status=405)
    missing = send('GET', activity + 'extra/', status=404)
    check(missing == {'detail': 'Not found.'}, f'unknown sub-path: {missing}')
    print('PASS  data_management activity parity-v1')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-data_management-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
