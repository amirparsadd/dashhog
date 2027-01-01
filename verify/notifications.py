"""Notifications parity-v1 regressions.

Upstream at verify/posthog.rev:
- posthog/api/test/test_my_notifications.py (list top-10, unread/bookmark
  marking read, 30-day history window) for MyNotificationsViewSet
  (posthog/api/my_notifications.py:166-258, registered at
  posthog/api/rest_router.py:122-124 under /api/projects/<id>/).
  Upstream seeds ActivityLog rows directly (test_my_notifications.py:301),
  so this port seeds dashhog.posthog_activitylog directly too, plus a
  feature flag owned by the seeded user (id 1) created through SQL like
  verify/feature_flags.py does.
- posthog/api/test/test_user_push_token.py (register idempotent/platform
  update, invalid platform 400, missing token 400, unregister 204,
  non-@me 403, 20-token cap) for UserPushTokenViewSet
  (posthog/api/user_push_token.py:69-157, /api/users/@me/push_tokens/).
"""
import json
import sys
import tempfile
from http.client import HTTPConnection
from pathlib import Path

sys.dont_write_bytecode = True
from stack import App, Stack, check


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
                  f'{method} {path}: {response.status}, expected {status}')
            return json.loads(raw) if raw else None
        finally:
            client.close()

    base = '/api/projects/1/my_notifications/'
    app.request(base, auth='', expected=401)
    app.request('/api/users/@me/push_tokens/', auth='', expected=401)

    # Empty feed: upstream shape is {"results": [...], "last_read": ...}, no count.
    empty = send('GET', base)
    check(empty == {'results': [], 'last_read': None}, f'empty list: {empty}')

    # Seed: other user, a flag owned by user 1, and activity rows.
    # psql appends the "INSERT 0 1" command tag after RETURNING output;
    # keep only the id line or it leaks into the seeding SQL below.
    other_id = stack.pg_query(db, """
        INSERT INTO dashhog.posthog_user(uuid,email,first_name,last_name,distinct_id)
        VALUES(gen_random_uuid(),'other-notif@example.com','Other','User',gen_random_uuid()::text)
        RETURNING id
    """).splitlines()[0].strip()
    flag_id = stack.pg_query(db, """
        INSERT INTO dashhog.posthog_featureflag(team_id,key,name,created_by_id)
        VALUES(1,'owned-flag','Owned flag',1) RETURNING id
    """).splitlines()[0].strip()
    stack.pg_query(db, f"""
        INSERT INTO dashhog.posthog_activitylog
            (team_id,organization_id,user_id,activity,item_id,scope,detail,created_at)
        SELECT 1, organization_id, 1, 'updated', '42', 'Insight', '{{}}', now() - interval '2 days'
        FROM dashhog.posthog_team WHERE id=1
    """)
    stack.pg_query(db, f"""
        INSERT INTO dashhog.posthog_activitylog
            (team_id,organization_id,user_id,activity,item_id,scope,detail,created_at)
        SELECT 1, organization_id, {other_id}, 'updated', '42', 'Insight',
               '{{"name":"An insight","changes":[]}}', now() - interval '1 day'
        FROM dashhog.posthog_team WHERE id=1
    """)
    stack.pg_query(db, f"""
        INSERT INTO dashhog.posthog_activitylog
            (team_id,organization_id,user_id,activity,item_id,scope,detail,created_at)
        SELECT 1, organization_id, {other_id}, 'updated', '{flag_id}', 'FeatureFlag',
               '{{"name":"Owned flag","changes":[{{"field":"name","before":"old","after":"new"}}]}}',
               now() - interval '12 hours'
        FROM dashhog.posthog_team WHERE id=1
    """)
    # Not shown: untouched item, own activity, and rows outside the 30-day window.
    stack.pg_query(db, f"""
        INSERT INTO dashhog.posthog_activitylog
            (team_id,organization_id,user_id,activity,item_id,scope,detail,created_at)
        SELECT 1, organization_id, {other_id}, 'updated', '99', 'Insight', '{{}}', now() - interval '1 day'
        FROM dashhog.posthog_team WHERE id=1
    """)
    stack.pg_query(db, """
        INSERT INTO dashhog.posthog_activitylog
            (team_id,organization_id,user_id,activity,item_id,scope,detail,created_at)
        SELECT 1, organization_id, 1, 'updated', '42', 'Insight', '{}', now() - interval '6 hours'
        FROM dashhog.posthog_team WHERE id=1
    """)
    stack.pg_query(db, f"""
        INSERT INTO dashhog.posthog_activitylog
            (team_id,organization_id,user_id,activity,item_id,scope,detail,created_at)
        SELECT 1, organization_id, {other_id}, 'updated', '42', 'Insight', '{{}}', now() - interval '40 days'
        FROM dashhog.posthog_team WHERE id=1
    """)

    listing = send('GET', base)
    check(listing['last_read'] is None, f'last_read before bookmark: {listing}')
    check('count' not in listing, f'upstream list has no count: {listing}')
    results = listing['results']
    check([r['scope'] for r in results] == ['FeatureFlag', 'Insight'], f'shown changes: {results}')
    check([r['unread'] for r in results] == [True, True], f'all unread: {results}')
    check(results[0]['user']['id'] == int(other_id), f'other user on row: {results[0]}')
    check(results[0]['user']['email'] == 'other-notif@example.com', f'user email: {results[0]}')
    check(results[0]['item_id'] == flag_id, f'flag item: {results[0]}')
    check(results[0]['detail']['changes'][0]['after'] == 'new', f'detail kept: {results[0]}')
    check(results[0]['activity'] == 'updated' and results[0]['organization_id'], f'row fields: {results[0]}')

    # Bookmark validation (upstream raises ValidationError without one).
    send('POST', base + 'bookmark/', {}, 400)
    send('POST', base + 'bookmark/', {'bookmark': 'not-a-date'}, 400)
    send('POST', base + 'bookmark/', {'bookmark': None}, 400)
    send('POST', base, {'bookmark': '2027-01-01T00:00:00Z'}, 405)
    send('GET', base + 'bookmark/', status=405)
    # No detail/update/delete exists on the upstream GenericViewSet.
    send('GET', base + '42/', status=404)
    send('PATCH', base + '42/', {'activity': 'deleted'}, 404)
    send('DELETE', base + 'bookmark/', status=405)

    # Mark read up to the newest shown change, as upstream's test does.
    newest = results[0]['created_at']
    send('POST', base + 'bookmark/', {'bookmark': newest}, 204)
    after = send('GET', base)
    check(after['last_read'] == newest, f'last_read after bookmark: {after}')
    check([r['unread'] for r in after['results']] == [False, False],
          f'read up to bookmark: {after["results"]}')
    unread_only = send('GET', base + '?unread=true')
    check(unread_only['results'] == [] and unread_only['last_read'] == newest,
          f'unread filter after bookmark: {unread_only}')

    # Top-10 cap: twelve newer changes on the same insight, newest ten shown.
    stack.pg_query(db, f"""
        INSERT INTO dashhog.posthog_activitylog
            (team_id,organization_id,user_id,activity,item_id,scope,detail,created_at)
        SELECT 1, organization_id, {other_id}, 'updated', '42', 'Insight', '{{}}',
               now() - interval '2 hours' - make_interval(mins => i)
        FROM dashhog.posthog_team t, generate_series(0, 11) AS i WHERE t.id=1
    """)
    top = send('GET', base + '?unread=true')
    check(len(top['results']) == 10 and all(r['scope'] == 'Insight' for r in top['results']),
          f'top ten: {len(top["results"])}')
    check(all(r['unread'] for r in top['results']), f'top ten unread: {top["results"][:1]}')

    # Push tokens: register (200, no token echoed), idempotent re-register.
    tokens = '/api/users/@me/push_tokens/'
    registered = send('POST', tokens, {'token': 'ExponentPushToken[abc]', 'platform': 'ios'})
    check(registered['platform'] == 'ios' and registered['id'] and 'token' not in registered,
          f'register: {registered}')
    refreshed = send('POST', tokens, {'token': 'ExponentPushToken[abc]', 'platform': 'android'})
    check(refreshed['id'] == registered['id'] and refreshed['platform'] == 'android',
          f're-register updates platform: {refreshed}')
    send('POST', tokens, {'token': 'ExponentPushToken[abc]', 'platform': 'blackberry'}, 400)
    send('POST', tokens, {'platform': 'ios'}, 400)
    send('POST', tokens, {'token': 'ExponentPushToken[abc]'}, 400)
    send('POST', tokens, {'token': 'x' * 513, 'platform': 'ios'}, 400)
    send('GET', tokens, status=405)
    send('POST', '/api/users/123e4567-e89b-12d3-a456-426614174000/push_tokens/',
         {'token': 'ExponentPushToken[attacker]', 'platform': 'ios'}, 403)

    # Registering a token held by another user takes it over (upstream register()).
    stack.pg_query(db, f"""
        INSERT INTO dashhog.posthog_user_push_token(user_id,token,platform)
        VALUES({other_id},'ExponentPushToken[shared]','ios')
    """)
    send('POST', tokens, {'token': 'ExponentPushToken[shared]', 'platform': 'android'})
    check(stack.pg_query(db, f"""
        SELECT count(*) FROM dashhog.posthog_user_push_token
        WHERE user_id={other_id} AND token='ExponentPushToken[shared]'
    """) == '0', 'token moved from other user')

    # Unregister is 204 whether or not the row existed; other users unaffected.
    send('POST', tokens + 'unregister/', {'token': 'ExponentPushToken[shared]'}, 204)
    send('POST', tokens + 'unregister/', {'token': 'ExponentPushToken[never]'}, 204)
    send('POST', tokens + 'unregister/', {}, 400)
    send('POST', tokens + 'unregister/', {'token': 'ExponentPushToken[abc]'}, 204)
    check(stack.pg_query(db, """
        SELECT count(*) FROM dashhog.posthog_user_push_token WHERE user_id=1
    """) == '0', 'unregister removed rows')

    # Per-user cap of 20 evicts the oldest tokens.
    for i in range(25):
        send('POST', tokens, {'token': f'ExponentPushToken[cap-{i}]', 'platform': 'ios'})
    check(stack.pg_query(db, """
        SELECT count(*) FROM dashhog.posthog_user_push_token WHERE user_id=1
    """) == '20', 'push token cap')
    check(stack.pg_query(db, """
        SELECT count(*) FROM dashhog.posthog_user_push_token
        WHERE user_id=1 AND token='ExponentPushToken[cap-24]'
    """) == '1', 'newest token kept')

    # Bookmark survives restart.
    app.service.stop()
    app.start()
    persisted = send('GET', base)
    check(persisted['last_read'] == newest and len(persisted['results']) == 10,
          f'bookmark persisted: {persisted["last_read"]}')
    print('PASS  Notifications list/unread/bookmark/top-10/window and push token register/unregister/cap')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-notifications-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
