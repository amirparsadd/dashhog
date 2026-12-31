"""Project tag and tag-definition regressions at verify/posthog.rev. See verify/stack.md."""

from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.cookies import SimpleCookie
import json
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
from uuid import UUID, uuid4

sys.dont_write_bytecode = True
from stack import App, ME, Stack, check, wait_for


def run(stack, binary):
    stack.postgres(('alpha',))
    stack.clickhouse()
    app = App(stack, binary, 'alpha')
    password = secrets.token_hex(18)
    app.service.env['DASHHOG_ADMIN_PASSWORD'] = password
    app.service.env['PERSISTED_FEATURE_FLAGS'] = ''
    app.start()
    cookies = SimpleCookie()

    def sql(statement):
        return stack.pg_query(stack.databases['alpha'], 'SET search_path=dashhog; ' + statement).removeprefix('SET\n')

    def send(method, path, body=None, expected=200, *, headers=None, session=True):
        client = HTTPConnection('127.0.0.1', app.port, timeout=12)
        try:
            request_headers = {'Content-Type': 'application/json'}
            if session:
                request_headers.update(Cookie=cookies.output(header='', sep=';').strip(),
                                       **{'X-CSRFToken': cookies['posthog_csrftoken'].value})
            request_headers.update(headers or {})
            client.request(method, path, json.dumps(body) if body is not None else None, request_headers)
            response = client.getresponse()
            for header, value in response.getheaders():
                if header.lower() == 'set-cookie':
                    cookies.load(value)
            data = response.read()
            check(response.status == expected, f'{method} {path}: expected {expected}, got {response.status} {data[:300]}')
            return json.loads(data) if data else None
        finally:
            client.close()

    project = '/api/projects/1/'
    base = project + 'tag_definitions/'
    names = project + 'tags/'
    app.request(base, auth='', expected=401)
    app.request(base, expected=403)
    me = app.request(ME)
    send('POST', '/api/login', {'email': me['email'], 'password': password}, session=False)
    send('GET', base, expected=404)
    sql('INSERT INTO tag_management VALUES (1,true)')
    check(send('GET', base)['results'] == [], 'Expected an empty installation')
    check(send('GET', names) == [], 'Expected an empty list')
    send('POST', base, {'name': 'no create'}, 405)
    send('POST', names, {}, 405)
    send('GET', names + 'invalid/', expected=404)
    send('GET', '/api/environments/1/tag_definitions/', expected=404)
    send('GET', base, headers={'X-PostHog-Environment-Id': '0'}, expected=400)

    # TestTaggedItemSerializerMixin and TestTagDefinitions. Both resource
    # tables start at ID 1, so a shared numeric ID must not imply overlap.
    dash = send('POST', project + 'dashboards/', {
        'name': 'Sales', 'tags': [' Customers ', 'customer', 'CUSTOMER', 'project-group:internal']}, 201)
    check(dash['tags'] == ['customer', 'customers', 'project-group:internal'], dash)
    dashboard = project + f"dashboards/{dash['id']}/"
    insight = send('POST', project + 'insights/', {
        'name': 'Orders', 'tags': ['customers', 'aardvark'], 'query': {'kind': 'TrendsQuery', 'series': []}}, 201)
    check(insight['id'] == dash['id'], 'Expected overlapping integer keys')
    saved = project + f"insights/{insight['id']}/"
    check(send('GET', names.rstrip('/') + '?limit=1') == ['aardvark', 'customer', 'customers', 'project-group:internal'],
          'Unpaged tags include system tags')
    first = send('GET', names + '?search=CUSTOMER&limit=1')
    check(first['count'] == 2 and first['results'] == ['customer'] and first['previous'] is None, first)
    second = send('GET', first['next'])
    check(second['results'] == ['customers'] and second['next'] is None and send('GET', second['previous']) == first, second)
    check(send('GET', names + '?search=')['count'] == 4, 'Blank search must paginate')
    check(send('GET', names + '?search=%25')['count'] == 0, 'Literal substring search')
    send('PATCH', dashboard, {'deleted': True})
    records = send('GET', base + '?ordering=-usage_count')['results']
    check([(r['name'], r['usage_count']) for r in records] == [('customers', 2), ('aardvark', 1), ('customer', 1)], records)
    src, unused, dest = records
    detail = base + str(UUID(src['id'])) + '/'
    target = base + dest['id'] + '/'
    check(send('GET', detail) == src, 'Detail')
    page = send('GET', base + '?search=customer&ordering=-usage_count&limit=1')
    check(page['count'] == 2 and page['results'] == [src] and send('GET', page['next'])['results'] == [dest], page)
    check(send('GET', base + '?search=tom+ers')['results'] == [src], 'Search terms')
    check(send('GET', base + '?ordering=usage_count,-name&limit=1')['results'] == [dest], 'Secondary ordering')
    check(send('GET', base + '?ordering=wrong&limit=0')['results'][0] == unused, 'Default ordering')
    send('DELETE', detail, expected=400)
    send('PATCH', detail, {'name': '  CUSTOMER  '}, 400)
    for payload in [{}, {'name': ' '}, {'name': 'pRoject-group:hidden'}, {'name': 'x' * 256}, {'name': False}]:
        send('PATCH', detail, payload, 400)
    check(send('PATCH', detail, {'name': '  NEW name  '}) == {**src, 'name': 'new name'}, 'Rename')
    check(send('GET', saved)['tags'] == ['aardvark', 'new name'], 'Rename propagation')
    preview = detail + 'merge_preview/?target_id=' + dest['id']
    check(send('GET', preview) == {'source_count': 2, 'target_count': 1, 'overlap_count': 1, 'result_count': 2,
                                  'tag': dest}, 'Typed preview counts')

    # The preview must not reserve assignments. A later write changes the outcome.
    experiment = send('POST', project + 'experiments/', {
        'name': 'Pricing', 'feature_flag_key': 'tag-case', 'tags': [' NEW NAME ']}, 201)
    experiment_url = project + f"experiments/{experiment['id']}/"
    check(send('GET', experiment_url)['tags'] == ['new name'], 'Experiment normalization')
    send('POST', detail + 'merge/', {'target_id': src['id']}, 400)
    send('POST', detail + 'merge/', {'target_id': str(uuid4())}, 404)
    send('POST', detail + 'merge/', {}, 400)
    send('GET', detail + 'merge_preview/?target_id=invalid', expected=400)
    system = sql("SELECT id FROM posthog_tag WHERE name='project-group:internal'")
    send('GET', base + system + '/', expected=404)
    send('POST', detail + 'merge/', {'target_id': system}, 404)
    check(send('GET', detail)['usage_count'] == 3, 'Rejected merge changed source')
    # Force the last projection update to fail after the earlier ones. The
    # dependency error must roll back every resource and definition change.
    sql("""ALTER TABLE posthog_insight ADD CONSTRAINT tag_rollback
           CHECK (NOT (tags ? 'customer')) NOT VALID""")
    send('POST', detail + 'merge/', {'target_id': dest['id']}, 503)
    sql('ALTER TABLE posthog_insight DROP CONSTRAINT tag_rollback')
    check(send('GET', detail)['usage_count'] == 3 and send('GET', target) == dest, 'Partial merge')
    check(send('GET', experiment_url)['tags'] == ['new name'], 'Partial projection write')
    outcome = send('POST', detail + 'merge/', {'target_id': dest['id']})
    check(outcome == {'moved_count': 2, 'overlap_count': 1, 'usage_count': 3, 'tag': {**dest, 'usage_count': 3}}, outcome)
    send('GET', detail, expected=404)
    check(send('GET', target) == outcome['tag'], 'Survivor ID')
    check(send('PATCH', dashboard, {'deleted': False})['tags'] == ['customer', 'project-group:internal'],
          'Soft-deleted assignment lost or duplicated')
    check(send('GET', saved)['tags'] == ['aardvark', 'customer'], 'Insight merge')
    check(send('GET', experiment_url)['tags'] == ['customer'], 'Experiment merge')
    # test_bulk_add_discards_tags_prefetched_before_merge
    for resource, item, original in [('dashboards', dash, ['customer', 'project-group:internal']),
                                     ('insights', insight, ['aardvark', 'customer'])]:
        bulk = project + resource + '/bulk_update_tags/'
        payload = {'ids': [item['id'], 999], 'action': 'add', 'tags': [' Extra ', 'extra']}
        updated = send('POST', bulk, payload)
        check(updated == {'updated': [{'id': item['id'], 'tags': sorted(original + ['extra'])}],
                          'skipped': [{'id': 999, 'reason': 'Not found or no edit access'}]}, updated)
        check(send('POST', bulk, {**payload, 'action': 'remove'})['updated'][0]['tags'] == original, 'Bulk remove')
        for change in [{'tags': []}, {'tags': [' ']}, {'tags': ['x' * 256]}, {'ids': []}, {'action': 'bad'},
                       {'ids': list(range(1, 202)), 'tags': [str(n) for n in range(50)]}]:
            send('POST', bulk, {**payload, **change}, 400)
    send('POST', bulk, {'ids': [insight['id']], 'action': 'set', 'tags': ['customer']})
    send('GET', base + unused['id'] + '/', expected=404)
    orphan = str(uuid4())
    sql(f"INSERT INTO posthog_tag(id,team_id,name) VALUES ('{orphan}',1,'orphan')")
    send('PATCH', saved, {'name': 'No tag change'})
    check(send('GET', base + orphan + '/')['usage_count'] == 0, 'Unrelated orphan removed')
    send('DELETE', base + orphan + '/', expected=204)
    send('GET', base + orphan + '/', expected=404)
    print('PASS  Project tags, pagination, typed assignments, rename, preview, merge, delete and cleanup')

    key = send('POST', '/api/personal_api_keys/', {'label': 'tag-test', 'scopes': ['*']}, 201)['value']
    app.request(names, auth=key, expected=403)
    send('POST', bulk, {'ids': [insight['id']], 'action': 'set', 'tags': []}, 403, session=False,
         headers={'Authorization': 'Bearer ' + key})
    gated = [('GET', base, None), ('PATCH', target, {'name': 'fail'}), ('DELETE', target, None),
             ('GET', target + 'merge_preview/?target_id=' + orphan, None),
             ('POST', target + 'merge/', {'target_id': orphan})]
    for method, url, payload in gated:
        send(method, url, payload, 403, session=False, headers={'Authorization': 'Bearer ' + key})
    send('PATCH', target, {'name': 'fail'}, 403, headers={'X-CSRFToken': 'wrong'})
    sql('UPDATE tag_management SET enabled=false WHERE environment_id=1')
    for method, url, payload in gated:
        send(method, url, payload, 404)
    check('customer' in send('GET', names), 'Name suggestions should remain available')
    sql('UPDATE tag_management SET enabled=true WHERE environment_id=1')
    sql('UPDATE posthog_organizationmembership SET level=1 WHERE user_id=1')
    for method, url, payload in gated:
        # The shared pg_scoped_team currently hides member-only workspaces.
        send(method, url, payload, 404)
    sql('UPDATE posthog_organizationmembership SET level=8 WHERE user_id=1')
    check(send('GET', target)['name'] == 'customer', 'Denied write changed destination')
    sql("""INSERT INTO posthog_team(uuid,project_id,organization_id,parent_team_id,name,api_token)
           SELECT gen_random_uuid(),1,organization_id,1,'Child','phc_child' FROM posthog_team WHERE id=1""")
    child = sql("SELECT id FROM posthog_team WHERE name='Child'")
    tab = {'X-PostHog-Environment-Id': child}
    send('GET', base, headers=tab, expected=404)
    sql(f'INSERT INTO tag_management VALUES ({child},true)')
    check(send('GET', target, headers=tab)['name'] == 'customer', 'Child targeting')
    sql(f"UPDATE posthog_user SET current_team_id={child} WHERE id=1")
    check(send('GET', target, headers={'X-PostHog-Environment-Id': '1'})['name'] == 'customer', 'Tab switched')
    sql('UPDATE posthog_user SET current_team_id=1 WHERE id=1')

    # Exercise optional text[] adapters in this disposable installation when
    # the separate definition modules are absent, including startup backfill.
    app.service.stop()
    test_models = []
    for model in ['posthog_eventdefinition', 'posthog_propertydefinition']:
        if sql(f"SELECT to_regclass('{model}') IS NULL") == 't':
            sql(f"""CREATE TABLE {model}(id uuid PRIMARY KEY,team_id bigint,project_id bigint,tags text[]);
                INSERT INTO {model} VALUES('{orphan}',1,1,ARRAY[' Old ', 'old'])""")
            test_models.append(model)
    app.start()
    check(send('GET', target) == outcome['tag'], 'Restart changed IDs or counts')
    if test_models:
        old = send('GET', base + '?search=old')['results'][0]
        check(old['usage_count'] == len(test_models), 'Equal UUIDs across types')
        send('PATCH', base + old['id'] + '/', {'name': 'Renamed'})
        for model in test_models:
            check(sql(f"SELECT tags FROM {model} WHERE id='{orphan}'") == '{renamed}', 'UUID projection')
        send('POST', base + old['id'] + '/merge/', {'target_id': dest['id']})
        for model in test_models:
            check(sql(f"SELECT tags FROM {model} WHERE id='{orphan}'") == '{customer}', 'UUID merge')
    sibling = send('POST', '/api/projects/', {'name': 'Sibling'}, 201)['id']
    other = f'/api/projects/{sibling}/'
    sql(f'INSERT INTO tag_management VALUES ({sibling},true)')
    send('GET', base, headers={'X-PostHog-Environment-Id': str(sibling)}, expected=404)
    check(send('GET', other + 'tags/') == [], 'Tags leaked between projects')
    send('POST', other + 'dashboards/', {'name': 'Private', 'tags': ['customer', 'foreign']}, 201)
    foreign = send('GET', other + 'tag_definitions/?limit=1')
    check(foreign['next'].startswith(other) and foreign['results'][0]['id'] != dest['id'], 'Wrong scoped link')
    foreign_id = send('GET', foreign['next'])['results'][0]['id']
    send('GET', other + 'tag_definitions/' + dest['id'] + '/', expected=404)
    send('PATCH', base + foreign_id + '/', {'name': 'takeover'}, 404)
    send('DELETE', base + foreign_id + '/', expected=404)
    send('POST', target + 'merge/', {'target_id': foreign_id}, 404)
    check(send('GET', other + 'tags/') == ['customer', 'foreign'], 'Cross-project write')
    print('PASS  Session, CSRF, rollout, child environments, personal keys, restart, backfill and project boundaries')

    sql("""INSERT INTO posthog_tag(team_id,name) SELECT 1,'cap-'||n FROM generate_series(1,105) n;
        INSERT INTO posthog_taggeditem SELECT 1,id,'test',n::text FROM posthog_tag CROSS JOIN generate_series(1,10001) n
        WHERE team_id=1 AND name='cap-1'""")
    page = send('GET', base + '?search=cap-&ordering=-usage_count&limit=200')
    check(len(page['results']) == 100 and len(send('GET', page['next'])['results']) == 5, 'Page cap')
    large = base + page['results'][0]['id'] + '/'
    check(send('PATCH', large, {'name': ' CAP-1 '})['usage_count'] == 10001, 'No-op rename over limit')
    send('PATCH', large, {'name': 'big'}, 400)
    send('POST', large + 'merge/', {'target_id': dest['id']}, 400)
    for count, age in [(30, '1 second'), (300, '2 minutes')]:
        sql(f"""DELETE FROM tag_mutation WHERE team_id=1;
            INSERT INTO tag_mutation SELECT 1,1,now()-interval '{age}' FROM generate_series(1,{count})""")
        for method, url, payload in gated:
            send(method, url, payload, 429 if method != 'GET' else (200 if url == base else 404))
        check(send('GET', target)['name'] == 'customer', 'Rate limit blocked reads')
    app.service.stop()
    app.service.env['PERSISTED_FEATURE_FLAGS'] = 'another-flag, tag-management'
    sql('DELETE FROM tag_management; UPDATE posthog_user SET current_team_id=1 WHERE id=1')
    app.start()
    send('GET', target)
    send('GET', target, headers={'X-PostHog-Environment-Id': str(sibling)}, expected=404)
    # TestTagManagementTransactions.test_merge_waits_for_assignment_and_moves_the_committed_row.
    # Hold a real writer transaction open until the HTTP mutation is waiting on its lock.
    sql("DELETE FROM tag_mutation; INSERT INTO posthog_tag(team_id,name) VALUES (1,'racing')")
    race = send('GET', base + '?search=racing')['results'][0]
    before = send('GET', target)['usage_count']
    with ThreadPoolExecutor(max_workers=1) as pool, subprocess.Popen(
        [*stack.psql, '-q', '-d', stack.databases['alpha']], text=True,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
    ) as writer:
        writer.stdin.write('''BEGIN;
            INSERT INTO dashhog.posthog_dashboard(team_id,name,tags)
            VALUES(1,'Concurrent','["racing"]') RETURNING id;\n''')
        writer.stdin.flush()
        object_id = int(writer.stdout.readline())
        pending = pool.submit(send, 'POST', base + race['id'] + '/merge/', {'target_id': dest['id']})
        wait_for('Merge did not wait for assignment', lambda: sql('''SELECT EXISTS (
            SELECT FROM pg_locks WHERE database=(SELECT oid FROM pg_database WHERE datname=current_database())
                AND locktype='advisory' AND classid=5521735 AND objid=1 AND NOT granted)''') == 't', timeout=4)
        writer.stdin.write('COMMIT;\n')
        writer.stdin.flush()
        result = pending.result(timeout=5)
    check(result['moved_count'] == 1 and result['usage_count'] == before + 1, 'Merge used a stale snapshot')
    check(send('GET', project + f'dashboards/{object_id}/')['tags'] == ['customer'], 'Stale inline assignment')
    print('PASS  Concurrent assignment committed before merge')
    print('PASS  Assignment safety limit, bounded pages and independent session mutation limits')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-tags-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
