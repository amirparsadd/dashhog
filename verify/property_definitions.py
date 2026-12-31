"""HTTP adaptations of posthog/api/test/test_property_definition.py at verify/posthog.rev."""
from http.client import HTTPConnection
from http.cookies import SimpleCookie
import json
import os
from pathlib import Path
import runpy
import secrets
import sys
import tempfile
from urllib.parse import urlencode
from uuid import UUID, uuid4

sys.dont_write_bytecode = True
from stack import App, ME, QUERY, Stack, check


def generate_taxonomy(reference):
    """Project the pinned taxonomy labels, exclusions and virtual rows into the standalone migration."""
    source = runpy.run_path(str(reference / 'posthog/taxonomy/taxonomy.py'))
    groups = source['CORE_FILTER_DEFINITIONS_BY_GROUP']
    hidden = {'distinct_id', '$initial_referrer', '$initial_referring_domain', '$groups', '$group_type',
              '$group_key', '$group_set', *(f'$group_{i}' for i in range(5)),
              *source['QUERY_DEPRECATED_EVENT_PROPERTIES'],
              *(key for key in groups['event_properties'] if key.startswith('$session_entry_'))}

    def literal(value):
        return "'" + value.replace("'", "''").replace('\\', '\\\\').replace('$', '$$') + "'"

    rows = []
    for kind, group in source['_PROP_TYPE_TO_TAXONOMY_GROUP'].items():
        definitions = groups[group]
        labels = source['PROPERTY_NAME_ALIASES_BY_TYPE'][kind]
        # Upstream adds some session keys by iterating a set. Keep only the
        # virtual ordering from that module and emit the SQL in a stable order.
        positions = [key for key, spec in definitions.items() if spec.get('virtual')]
        names = set(definitions)
        if kind == 'event':
            names.update(hidden)
        for name in sorted(names):
            spec = definitions.get(name, {})
            skip = 'true' if kind == 'event' and name in hidden else 'false'
            virtual = 'null,null,null'
            if spec.get('virtual') and kind != 'session':
                virtual = f"{positions.index(name)},{literal(spec['type'])},{literal(spec.get('description', ''))}"
            rows.append(f"        ('{kind}',{literal(name)},{literal(labels.get(name, ''))},{skip},{virtual})")
    target = Path(__file__).resolve().parents[1] / 'analytics/property_definition_taxonomy.blood'
    target.write_text('''namespace dashhog

// Generated from posthog/taxonomy/taxonomy.py at verify/posthog.rev.
// Regenerate with python3 verify/property_definitions.py --taxonomy .reference/posthog
priv fn property_definition_taxonomy() -> str {
    """
    CREATE TABLE IF NOT EXISTS property_taxonomy (
        kind text, name text, label text, hidden boolean, position integer, value_type text, description text,
        PRIMARY KEY(kind,name)
    );
    INSERT INTO property_taxonomy AS t VALUES
''' + ',\n'.join(rows) + '''
    ON CONFLICT (kind,name) DO UPDATE SET label=excluded.label,hidden=excluded.hidden,
        position=excluded.position,value_type=excluded.value_type,description=excluded.description
        WHERE t IS DISTINCT FROM excluded;
    """
}
''')


def bulk_checks(send, base, plan, legacy, foreign, reader, writer, wildcard):
    """Adapt TaggedItemViewSetMixin tests to UUID-backed property definitions."""
    bulk = base + 'bulk_update_tags/'
    missing = str(uuid4())
    data = {'ids': [plan, legacy, foreign, missing, plan], 'action': 'add', 'tags': [' Shared ', 'SHARED']}
    send('GET', bulk, status=405)
    for auth in [reader, writer, wildcard]:
        send('POST', bulk, data, 403, auth)
    for patch in [{'ids': []}, {'ids': [None]}, {'ids': [1]}, {'ids': [plan, 'bad']}, {'ids': [plan] * 501},
                  {'tags': ['t'] * 101}, {'tags': [None]}, {'tags': ['\t']}, {'tags': ['x' * 256]},
                  {'tags': []}, {'action': 'remove', 'tags': []}, {'action': 'rename'}]:
        send('POST', bulk, {**data, **patch}, 400)
    limit = {'ids': [legacy] * 500, 'action': 'set', 'tags': [f't{i}' for i in range(21)]}
    send('POST', bulk, limit, 400)
    check(send('GET', base + legacy)['tags'] == [], 'Rejected bulk update changed tags')
    limit['tags'] = [f'T{i % 20}' for i in range(100)]
    result = send('POST', bulk, limit)['updated']
    check(len(result) == 1 and len(result[0]['tags']) == 20, 'Count normalized names against operation limit')
    send('POST', bulk, {'ids': [legacy], 'action': 'set', 'tags': []})
    result = send('POST', bulk, data)
    check({r['id']: r['tags'] for r in result['updated']} ==
          {plan: ['billing', 'revenue', 'shared'], legacy: ['shared']}, 'Bulk add and project scope')
    check(result['skipped'] == [{'id': pk, 'reason': 'Not found or no edit access'} for pk in [foreign, missing]],
          'Foreign and missing properties should look identical')
    remove = {'ids': [plan, legacy], 'action': 'remove', 'tags': ['\tSHARED\n']}
    for _ in range(2):
        result = send('POST', '/api/environments/1/property_definitions/bulk_update_tags', remove)
        check({r['id']: r['tags'] for r in result['updated']} == {plan: ['billing', 'revenue'], legacy: []},
              'Canonical remove and repeated no-op')
    print('PASS  Bulk property tags, limits, canonical names, personal key denial and project scope')


def catalog_checks(stack, send, capture, sibling, prop_id, foreign_id):
    """Exercise the actual UUID resource tables and tag triggers through all three HTTP APIs."""
    project = '/api/projects/1/'
    other = f'/api/projects/{sibling}/'
    catalog = project + 'tag_definitions/'
    event_base = project + 'event_definitions/'
    prop_base = project + 'property_definitions/'
    prop = prop_base + prop_id + '/'
    foreign_prop = other + 'property_definitions/' + foreign_id + '/'
    event_id = send('GET', event_base + 'by_name/?name=other')['id']
    foreign_event_id = send('GET', other + 'event_definitions/by_name/?name=other')['id']
    event = event_base + event_id + '/'
    foreign_event = other + 'event_definitions/' + foreign_event_id + '/'

    def records(prefix):
        return {r['name']: r for r in send('GET', prefix + 'tag_definitions/', session=True)['results']}

    check(send('GET', foreign_prop)['tags'] == [], 'Foreign property changed in bulk')
    check(send('GET', project + 'tags/') == ['billing', 'revenue'], 'Bulk orphan cleanup')
    db = stack.databases['alpha']
    child, token = stack.pg_query(db, """
        INSERT INTO dashhog.posthog_team(uuid,project_id,organization_id,parent_team_id,name,api_token)
        SELECT gen_random_uuid(),1,organization_id,1,'Child','phc_'||replace(gen_random_uuid()::text,'-','')
        FROM dashhog.posthog_team WHERE id=1 RETURNING id,api_token
    """).splitlines()[0].split('|')
    capture({'event': 'child', 'distinct_id': 'example', 'properties': {'staging': True}}, token=token)
    child_base = f'/api/environments/{child}/property_definitions/'
    staged = send('GET', prop_base + '?properties=staging')['results'][0]
    send('POST', child_base + 'bulk_update_tags/', {
        'ids': [prop_id, staged['id']], 'action': 'add', 'tags': ['child']}, session=True)
    check(records(project)['child']['usage_count'] == 2, 'Child environment did not use root catalog')
    send('POST', prop_base + 'bulk_update_tags/', {
        'ids': [prop_id, staged['id']], 'action': 'remove', 'tags': ['CHILD']}, session=True)
    check('child' not in records(project) and send('GET', child_base + staged['id'])['tags'] == [],
          'Shared environment orphan cleanup')
    for path in [foreign_prop, foreign_event]:
        send('PATCH', path, {'tags': ['source']})
    private = records(other)['source']
    check(private['usage_count'] == 2, 'Sibling typed assignments')
    send('PATCH', prop, {'tags': [' Source ', 'merged']})
    result = send('POST', event_base + 'bulk_update_tags/',
                  {'ids': [event_id, foreign_event_id], 'action': 'set', 'tags': [' SOURCE ']})
    check([item['id'] for item in result['skipped']] == [foreign_event_id], 'Foreign event edited in bulk')
    # A tag present on both types counts twice, while a property carrying
    # both merge endpoints contributes a single overlap.
    before = records(project)
    src, dest = before['source'], before['merged']
    check(src['usage_count'] == 2 and dest['usage_count'] == 1 and src['id'] != private['id'], 'Catalog counts')
    detail = catalog + src['id'] + '/'
    send('POST', detail + 'merge/', {'target_id': private['id']}, 404, session=True)
    send('PATCH', catalog + private['id'] + '/', {'name': 'forbidden'}, 404, session=True)
    renamed = send('PATCH', detail, {'name': ' Renamed '}, session=True)
    check(renamed == {**src, 'name': 'renamed'}, 'Rename changed identity or count')
    check(send('GET', event)['tags'] == ['renamed'] and send('GET', prop)['tags'] == ['merged', 'renamed'],
          'Rename did not propagate to both definition arrays')
    query = '?' + urlencode({'tags': '["renamed"]'})
    for path, pk in [(prop_base, prop_id), (event_base, event_id)]:
        check([r['id'] for r in send('GET', path + query)['results']] == [pk], 'Rename list filter')
    check(send('GET', detail + 'merge_preview/?target_id=' + dest['id'], session=True) ==
          dict(source_count=2, target_count=1, overlap_count=1, result_count=2, tag=dest), 'Merge preview')

    # A failure on the second table must roll back event and catalog writes too.
    stack.pg_query(db, f"""ALTER TABLE dashhog.posthog_propertydefinition ADD CONSTRAINT tag_rollback
        CHECK (id <> '{UUID(prop_id)}' OR 'renamed'=ANY(tags)) NOT VALID""")
    send('POST', detail + 'merge/', {'target_id': dest['id']}, 503, session=True)
    stack.pg_query(db, 'ALTER TABLE dashhog.posthog_propertydefinition DROP CONSTRAINT tag_rollback')
    check(records(project)['renamed'] == renamed and send('GET', event)['tags'] == ['renamed'], 'Partial merge')
    outcome = send('POST', detail + 'merge/', {'target_id': dest['id']}, session=True)
    check(outcome == dict(moved_count=1, overlap_count=1, usage_count=2, tag={**dest, 'usage_count': 2}), 'Merge')
    check(send('GET', event)['tags'] == send('GET', prop)['tags'] == ['merged'], 'Merge did not deduplicate')
    check(records(other) == {'source': private} and send('GET', foreign_prop)['tags'] ==
          send('GET', foreign_event)['tags'] == ['source'], 'Cross-project rename or merge')
    send('GET', detail, status=404, session=True)
    send('POST', prop_base + 'bulk_update_tags/', {'ids': [prop_id], 'action': 'set', 'tags': []}, session=True)
    check(records(project)['merged']['usage_count'] == 1, 'Clearing property removed an event assignment')
    send('POST', prop_base + 'bulk_update_tags/', {'ids': [prop_id], 'action': 'add', 'tags': ['MERGED']}, session=True)
    send('DELETE', event, status=204)
    check(records(project)['merged']['usage_count'] == 1 and send('GET', prop)['tags'] == ['merged'],
          'Deleting event removed a property assignment')
    print('PASS  Event and property catalog rename, merge, rollback, cleanup and sibling isolation')


def run(stack, binary):
    stack.postgres(('alpha',))
    stack.clickhouse()
    if os.environ.get('REDIS_SERVER'):
        stack.redis()
    if os.environ.get('KAFKA_SERVER_START'):
        stack.kafka()
    app = App(stack, binary, 'alpha')
    password = secrets.token_hex(18)
    app.service.env['DASHHOG_ADMIN_PASSWORD'] = password
    app.service.env['PERSISTED_FEATURE_FLAGS'] = 'tag-management'
    if app.worker:
        app.worker.env['PERSISTED_FEATURE_FLAGS'] = 'tag-management'
    app.start()
    if app.worker:
        app.worker.start()
    base = '/api/projects/1/property_definitions/'
    cookies = SimpleCookie()

    def send(method, path, data=None, status=200, auth=None, *, session=False):
        client = HTTPConnection('127.0.0.1', app.port, timeout=12)
        try:
            headers = {'Content-Type': 'application/json'}
            if session:
                headers['Cookie'] = cookies.output(header='', sep=';').strip()
                headers['X-CSRFToken'] = cookies['posthog_csrftoken'].value
            elif path != '/api/login':
                headers['Authorization'] = 'Bearer ' + (auth or app.admin)
            client.request(method, path, json.dumps(data) if data is not None else None, headers)
            response = client.getresponse()
            for name, value in response.getheaders():
                if name.lower() == 'set-cookie':
                    cookies.load(value)
            body = response.read()
            check(response.status == status, f'{method} {path}: {response.status}, expected {status}, {body[:200]}')
            return json.loads(body) if body else None
        finally:
            client.close()

    def page(**filters):
        return send('GET', base + '?' + urlencode(filters))

    def names(**filters):
        return [r['name'] for r in page(**filters)['results'] if not r.get('virtual')]

    def capture(*events, token=None):
        app.request('/batch/', {'api_key': token or app.token, 'batch': list(events)}, auth='')
        app.events.extend(events)
        if app.worker:
            app.worker.ready(lambda: int(stack.ch_query('SELECT count() FROM dashhog.events')) == len(app.events))

    def event(name, **props):
        return {'event': name, 'distinct_id': 'example', 'properties': props}

    app.request(base, auth='', expected=401)
    send('POST', base, {}, 405)
    send('GET', base + 'undefined/', status=404)
    check(all(r['virtual'] for r in page()['results']), 'Unexpected stored definitions')
    first = event('$pageview', **{'$browser': 'Chrome', 'first_visit': 'true'})
    other = event('other', **{'$current_url': 'https://example.test', '$lib': 'js', '$browser_version': '7',
                            'is_first_movie': False, 'app_rating': 4.5, 'plan': 'pro', 'purchase_value': 12,
                            'purchase': 2, '$initial_referrer': 'hidden', '$session_entry_utm_source': 'hidden'})
    capture(first, other, event('another_event', first_visit=False))
    expected = ['$browser', '$browser_version', '$current_url', '$lib', 'app_rating', 'first_visit',
                'is_first_movie', 'plan', 'purchase', 'purchase_value']
    check(names() == expected, f'List and omissions: {names()}')
    check(names(search='   ') == expected, 'Blank search')
    check(names(exclude_core_properties=True) == expected[4:], 'Core filter')
    check(names(excluded_properties='["first_visit"]') == [x for x in expected if x != 'first_visit'], 'Exclusion')
    check(names(is_numerical=True) == ['app_rating', 'purchase', 'purchase_value'], 'Numerical filter')
    for search, matches in [('firs', ['first_visit', 'is_first_movie']), ('p ting', ['app_rating']),
                            ('ary', ['$lib']), ('brow ver', ['$browser_version']), ('$cur', ['$current_url']),
                            ('hase ', ['purchase', 'purchase_value']), ('brow', ['$browser', '$browser_version'])]:
        check(names(search=search) == matches, f'Search {search}')
    scoped = dict(event_names='["$pageview"]')
    rows = page(**scoped)['results']
    check([(r['name'], r['is_seen_on_filtered_events']) for r in rows[:3]] ==
          [('$browser', True), ('first_visit', True), ('$browser_version', False)], 'Seen ordering')
    check(names(**scoped, filter_by_event_names=True) == ['$browser', 'first_visit'], 'Scope')
    check(all(r['is_seen_on_filtered_events'] for r in page(**scoped, filter_by_event_names=True)['results']),
          'Scoped virtual properties')
    seen = 'seen_together/?event_names=other&event_names=%24pageview&property_name=%24browser'
    check(send('GET', base + seen) == {'other': False, '$pageview': True}, 'Repeated event_names')
    check(names(event_names='[1]') == expected, 'Integer names')
    print('PASS  Capture, list, search, numeric and core filters, event association and seen_together')

    for params in [dict(type='invalid'), dict(type='group'), dict(type='group', group_type_index=-1),
                   dict(type='group', group_type_index=5), dict(group_type_index=0), dict(group_type_index='x'),
                   dict(type='person', event_names='["foo"]'), dict(event_names='null'), dict(event_names='abc'),
                   dict(excluded_properties='{}'), dict(excluded_properties='[["foo"]]'), dict(tags='[null]'),
                   dict(tags=json.dumps(['t'] * 101)), dict(tags=json.dumps(['t' * 256])), dict(ordering='name'),
                   dict(is_feature_flag='oops')]:
        send('GET', base + '?' + urlencode(params), status=400)
    send('GET', base + 'seen_together/?property_name=plan', status=400)
    send('GET', base + 'seen_together/?event_names=foo', status=400)

    # Pinned pagination checkpoints and virtual items appended only on the last page.
    virtual = [r for r in page()['results'] if r.get('virtual')]
    check({'$virt_bot_name', '$virt_is_bot', '$virt_traffic_type', '$virt_traffic_category'} <=
          {r['name'] for r in virtual}, 'Virtual bot properties')
    capture(event('wide', **{f'z_property_{i}': 1 for i in range(1, 301)}))
    part = page()
    check(len(part['results']) == 100 and part['count'] == 310 + len(virtual), 'Default page')
    for checkpoint in [180, 270, 90]:
        part = send('GET', part['next'])
        check(part['results'][0]['name'] == f'z_property_{checkpoint}', 'Pagination order')
    check(part['next'] is None and part['results'][10:] == virtual, 'Virtual last page')
    check(send('GET', part['previous'])['results'][0]['name'] == 'z_property_270', 'Previous')
    check(page(limit=9000, offset=311)['results'] == virtual, 'Offset past last page')
    check(page(verified=False, properties='$virt_is_bot')['count'] == 0, 'Unverified virtual')
    capture(event('typed', **{'$feature/plan': False, 'utm_source': 13, 'at_time': '2026-04-04',
                              'object': {}, 'numstr': '12', '$mcp_tool_name': 'a', '$mcpXtoolXname': 'b',
                              '$set': {'email': 'a@example.test', '$device_push_subscription_bad': 'hidden'},
                              '$set_once': {'cohort': 2}}),
            event('$groupidentify', **{'$group_type': 'org', '$group_key': '1', '$group_set': {'industry': 'SaaS'}}),
            event('$groupidentify', **{'$group_type': 'team', '$group_key': '1', '$group_set': {'size': 1}}))
    check(names(search='$mcp_tool_name') == ['$mcp_tool_name'], 'Literal underscores')
    check(names(search='plan', is_feature_flag=False) == ['plan'], 'Exclude flags')
    flag = page(is_feature_flag=True, filter_by_event_names=True, **scoped)['results']
    check(len(flag) == 1 and flag[0]['name'] == '$feature/plan' and flag[0]['is_seen_on_filtered_events'] is None
          and flag[0]['property_type'] == 'String', 'Global flags')
    check(names(type='person', search='latest browser', properties='$browser,$initial_browser') == ['$browser'], 'Latest label')
    check(names(type='person', search='email address') == ['email'], 'Email label')
    check('cohort' in names(type='person') and not names(type='person', search='push_subscription'), 'Set once')
    check(not names(type='session'), 'Session filter')
    check(names(type='group', group_type_index=0) == ['industry'], 'Group 0')
    check(names(type='group', group_type_index=1) == ['size'], 'Group 1')
    group = page(type='group', group_type_index=0)['results']
    check([r['name'] for r in group] == ['industry', '$group_key', '$virt_revenue', '$virt_mrr'], 'Group virtuals')
    check(send('GET', base + group[0]['id'])['group_type_index'] == 0, 'Group detail')
    check(page(type='person', search='initial_channel')['results'][0]['name'] == '$virt_initial_channel_type',
          'Virtual name search')
    types = {r['name']: r['property_type'] for r in page(properties='utm_source,at_time,object,numstr')['results']}
    check(types == {'utm_source': 'String', 'at_time': 'DateTime', 'object': None, 'numstr': 'String'}, 'Inference')
    capture(event('typed', object='filled'))
    check(page(properties='object')['results'][0]['property_type'] == 'String', 'Resolve unknown type')
    print('PASS  Validation, pagination, virtuals, aliases, feature flags, group, person and type inference')

    def key(*scopes):
        return send('POST', '/api/personal_api_keys/', {
            'label': scopes[0], 'scopes': scopes, 'scoped_teams': [1]}, 201)['value']

    reader = key('property_definition:read')
    writer = key('property_definition:write')
    query_reader = key('property_definition:read', 'query:read')
    send('GET', base, auth=key('query:read'), status=403)
    send('GET', base, auth=writer, status=403)
    send('GET', base + seen, auth=reader)
    send('GET', base + '?include=query_usage&include=unknown%2C+example_values', auth=reader, status=403)
    plan = page(properties='plan')['results'][0]
    target = base + str(UUID(plan['id'])) + '/'
    check(send('GET', target, auth=reader) == plan, 'Detail format')
    send('PATCH', target, {'property_type': 'Numeric'}, 403, reader)
    edited = send('PATCH', target, {'property_type': 'Numeric'}, auth=writer)
    check(edited['is_numerical'] and edited['property_type'] == 'Numeric', 'Property type change')
    edited = send('PATCH', target, {'tags': [' Revenue ', 'revenue', 'billing']}, auth=writer)
    check(edited['tags'] == ['billing', 'revenue'] and names(tags='["billing","revenue"]') == ['plan'], 'Tags')
    send('PUT', target, {'tags': []}, 400)
    send('PATCH', target, {'property_type': 'Invalid'}, 400)
    send('PATCH', target, {'name': 'purchase'}, 400)
    send('PATCH', target, {'tags': [None]}, 400)
    # Retry a whole normalized batch, including duplicates in a single insert.
    other['uuid'] = str(uuid4())
    capture(other, other)
    capture(other, other)
    check(page(properties='plan')['results'] == [edited], 'Retry clobbered an edit, UUID or tags')
    capture(*(event('offers', plan=v) for v in ['free', 'enterprise', 'basic', 'basic']))
    examples = send('GET', base + '?properties=plan&include=query_usage&include=example_values', auth=query_reader)
    check(examples['results'][0]['example_values'] == ['basic', 'enterprise', 'free'], 'Sorted distinct examples')
    check(send('GET', target + '?include=example_values', auth=reader)['example_values'] is None, 'Detail examples')
    check(page(type='person', properties='email', include='example_values')['results'][0]['example_values'] is None,
          'Person examples')
    print('PASS  Key scopes, UUID reads, edits, conflict handling, duplicate delivery, tags and ClickHouse examples')

    # Legacy project_id=NULL rows and usage fixtures mirror the Django ORM and
    # app_metrics2 setup in TestPropertyDefinitionQueryUsage.
    stack.pg_query(stack.databases['alpha'], """
        INSERT INTO dashhog.posthog_propertydefinition(team_id,name,type,warehouse_origin)
        VALUES (1,'plan_tier',2,'{"source_id":"s1","table_name":"github.issues","column":"plan_tier"}'),
            (1,'legacy',1,NULL),(1,'duration',4,NULL),(1,'b',2,NULL);
        INSERT INTO dashhog.property_query_usage(team_id,kind,idx,name,day,views)
        VALUES (1,'event',-1,'b',(now() AT TIME ZONE 'UTC')::date,5),
            (1,'event',-1,'c',(now() AT TIME ZONE 'UTC')::date,1),
            (1,'event',-1,'e',(now() AT TIME ZONE 'UTC')::date,5),
            (1,'person',-1,'b',(now() AT TIME ZONE 'UTC')::date,50),
            (1,'group',1,'industry',(now() AT TIME ZONE 'UTC')::date,7),
            (1,'event',-1,'a',(now() AT TIME ZONE 'UTC')::date-30,10)
    """)
    origin = page(type='person', properties='plan_tier')['results'][0]
    check(send('GET', base + origin['id'])['warehouse_origin']['source_id'] == 's1', 'Warehouse provenance')
    check(names(type='session') == ['duration'], 'Session fixture')
    legacy = page(properties='legacy')['results'][0]
    capture(event('ordered', a=1, b=2, c=3, d=4, e=5, legacy=0))
    check(page(properties='legacy')['results'][0]['id'] == legacy['id'], 'Coalesced identity')
    for ordering, expected_order in [('-query_usage', 'becad'), ('query_usage', 'adcbe')]:
        ordered = [r for offset in (0, 2, 4)
                   for r in page(properties='a,b,c,d,e', ordering=ordering, offset=offset, limit=2)['results']]
        check(''.join(r['name'] for r in ordered) == expected_order, 'Usage pagination')
        check({r['name']: r['query_usage']['total'] for r in ordered} == dict(a=0, b=5, c=1, d=0, e=5),
              'Usage by property')
    person = page(type='person', properties='b')['results'][0]
    check(send('GET', base + person['id'] + '?include=query_usage')['query_usage']['total'] == 50, 'Typed usage')
    check(send('GET', target + '?ordering=-query_usage')['query_usage'] is None, 'Detail ignores sort')
    metrics = base + 'usage_metrics/'
    for props in [[], [{}], [{'name': 'x'}] * 101, [{'name': 'x', 'type': 'group'}],
                  [{'type': 'group', 'group_type_index': 5, 'name': 'x'}], [{'type': 'other', 'name': 'x'}],
                  [{'name': 'x', 'group_type_index': 0}], [{'name': 'z' * 401}]]:
        send('POST', metrics, {'properties': props}, 400)
    query = {'query': {'kind': 'EventsQuery', 'after': 'all', 'select': ['properties.plan', 'properties.plan']}}
    app.request(QUERY, query)
    if 'DASHHOG_REDIS_URL' in stack.config:
        check(stack.redis_cmd('KEYS', f'dashhog:v1:{app.team}:query:*'), 'Missing cached query')
    app.request(QUERY, query)
    usage = send('GET', target + '?include=query_usage')['query_usage']
    check(usage['total'] == 2 and len(usage['daily']) == 30 and usage['daily'][-1]['count'] == 2,
          f'Query tracking: {usage}')
    entries = [{'name': 'plan'}, {'name': ' plan '}, {'name': 'plan'},
               *[{'type': 'group', 'name': 'industry', 'group_type_index': i} for i in [0, 1]]]
    result = send('POST', metrics, {'properties': entries}, auth=reader)['results']
    check([r['query_usage_30_day'] for r in result] == [2, 0, 2, 0, 7] and result[1]['name'] == ' plan ',
          'Usage metrics ordering, duplicates, group index, whitespace and zero fill')
    send('POST', metrics, {'properties': entries}, 403, writer)
    app.request(QUERY, {'query': {'kind': 'HogQLQuery', 'query': 'SELECT properties.plan FROM events LIMIT 1'}})
    check(send('GET', target + '?include=query_usage')['query_usage']['total'] == 3, 'HogQL reference')
    check(send('POST', metrics, {'properties': entries})['results'] == result, 'Cached usage changed')
    stack.pg_query(stack.databases['alpha'], "UPDATE dashhog.property_metrics_cache SET expires=now() WHERE team_id=1")
    check(send('POST', metrics, {'properties': entries})['results'][0]['query_usage_30_day'] == 3, 'Cache expiry')
    app.service.stop()
    app.start()
    check(send('GET', target) == edited and send('GET', base + seen)['$pageview'], 'Restart durability')
    print('PASS  Legacy project IDs, warehouse origin, session, usage ordering, live query counts and restart')

    org = app.request(ME)['organization']['id']
    sibling = send('POST', f'/api/organizations/{org}/projects/', {'name': 'Sibling'}, 201)
    root = f"/api/environments/{sibling['id']}/property_definitions/"
    send('GET', root, status=404, auth=reader)
    send('GET', root + plan['id'], status=404)
    send('DELETE', root + plan['id'], status=404)
    send('PATCH', root + plan['id'], {'tags': []}, 404)
    check(send('GET', root + seen) == {'other': False, '$pageview': False}, 'Association leak')
    check(send('POST', root + 'usage_metrics/', {'properties': entries})['results'][0]['query_usage_30_day'] == 0,
          'Usage leak')
    private = event('other', plan='private', sibling_only=123)
    private['uuid'] = other['uuid']
    capture(private, private, token=sibling['api_token'])
    other_plan = send('GET', root + '?properties=plan&include=example_values')['results'][0]
    check(other_plan['id'] != edited['id'] and other_plan['tags'] == [] and other_plan['example_values'] == ['private']
          and other_plan['property_type'] == 'String', 'Sibling identity and values')
    check(not names(properties='sibling_only') and send('GET', target) == edited, 'Sibling capture leaked')
    check(send('GET', '/api/projects/@current/property_definitions/?properties=plan')['results'][0]['id'] ==
          other_plan['id'], 'Current project alias')
    check(send('GET', root + '?limit=1')['next'].startswith(root), 'Pagination lost environment')
    bulk_checks(send, base, plan['id'], legacy['id'], other_plan['id'], reader, writer, key('*'))
    integrated = stack.pg_query(stack.databases['alpha'], """
        SELECT to_regclass('dashhog.posthog_tag') IS NOT NULL AND
               to_regclass('dashhog.posthog_eventdefinition') IS NOT NULL
    """) == 't'
    if integrated:
        send('POST', '/api/login', {'email': app.request(ME)['email'], 'password': password})
        catalog_checks(stack, send, capture, sibling['id'], plan['id'], other_plan['id'])
    elif '--tag-catalog' in sys.argv:
        raise AssertionError('Expected the integrated event and tag migrations')
    send('DELETE', target, status=403, auth=reader)
    send('DELETE', target, status=204, auth=writer)
    send('GET', target, status=404)
    check(not names(properties='plan') and send('GET', root + other_plan['id'])['name'] == 'plan', 'Scoped deletion')
    if integrated:
        check('merged' not in send('GET', '/api/projects/1/tags/'), 'Deletion left an orphan tag')
    stack.ch.stop()
    check(send('GET', root + '?properties=plan&include=example_values')['results'][0]['example_values'] is None,
          'Example lookup outage should leave list available')
    print('PASS  Cross-project retries, environment pagination, scoped edits, deletion and examples outage')


if __name__ == '__main__':
    if sys.argv[1] == '--taxonomy':
        generate_taxonomy(Path(sys.argv[2]))
        sys.exit(0)
    with tempfile.TemporaryDirectory(prefix='dashhog-property-definitions-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
