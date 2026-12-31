"""Run verify/groups.py PATH_TO_DASHHOG with the PG environment from verify/stack.md."""
import json
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

sys.dont_write_bytecode = True
from stack import App, Stack, check, http


def verify(s, binary):
    s.postgres(('alpha',))
    s.clickhouse()
    s.redis()
    app = App(s, binary, 'alpha')
    app.start()
    base = '/api/projects/1/'
    types = base + 'groups_types/'
    groups = base + 'groups/'
    find = groups + 'find/?group_type_index=0&group_key=org:5'

    def event(did, name, **props):
        return dict(event=name, distinct_id=did, timestamp='2021-05-01T00:00:00Z', uuid=str(uuid4()), properties=props)

    def capture(*batch, key=app.token):
        app.request('/batch/', {'api_key': key, 'batch': batch}, auth='')

    def group(props):
        return event('group', '$groupidentify', **{'$group_type': 'org', '$group_key': 'org:5', '$group_set': props})

    def counts(project=base):
        query = {'kind': 'TrendsQuery', 'dateRange': {'date_from': '2021-05-01', 'date_to': '2021-05-01'},
                 'series': [{'kind': 'EventsNode', 'event': 'visit', 'math': 'dau'},
                            {'kind': 'EventsNode', 'event': 'visit', 'math': 'unique_group', 'math_group_type_index': 0}]}
        return [r['count'] for r in app.request(project + 'query/', {'query': query})['results']]

    original = group({'name': 'Mr. Krabs', 'industry': 'finance', 'nested': [1, {'active': True}]})
    capture(original, group({'name': 'Acme'}), original)
    app.request(groups, expected=400)
    check(app.request(find)['group_properties'] == {'name': 'Acme', 'industry': 'finance', 'nested': [1, {'active': True}]},
          'replaying the original group update mutated current properties')
    check(len(app.request(groups + '?group_type_index=0&search=ACME')['results']) == 1, 'case-insensitive search')
    app.request(groups, {'group_type_index': 0, 'group_key': 'org:6'}, 201)
    app.request(groups, {'group_type_index': 0, 'group_key': 'org:6'}, 400)
    suffix = '/?group_type_index=0&group_key=org:5'
    app.request(groups + 'update_property' + suffix, {'key': 'plan', 'value': 'pro'})
    check(app.request(find)['group_properties']['plan'] == 'pro', 'property update')
    app.request(groups + 'delete_property' + suffix, {'$unset': 'plan'})
    check('plan' not in app.request(find)['group_properties'], 'property deletion')
    app.request(groups + 'delete_property' + suffix, {'$unset': 'plan'}, 400)
    visit = lambda did: event(did, 'visit', **{'$groups': {'org': 'org:5', 'project': 'web'}})
    capture(visit('anonymous-first'), visit('signed-in'))
    check(counts() == [2, 1], 'group enrichment or baseline active users')
    capture(event('another', 'view', **{'$groups': {'a': 'a', 'b': 'b', 'c': 'c', 'd': 'd'}}))
    check([m['group_type'] for m in app.request(types)] == ['org', 'project', 'a', 'b', 'c'], 'type index allocation')
    print('PASS  groupidentify, replay, group API, type limit, enrichment and unique groups')
    status, result = http(app.port, '/api/projects/', json.dumps({'name': 'Other'}),
                          {'Authorization': 'Bearer ' + app.admin, 'Content-Type': 'application/json'})
    check(status == 201, 'project creation failed')
    other = json.loads(result)
    other_base = f"/api/environments/{other['id']}/"
    check(app.request(other_base + 'groups_types/') == [], 'tenant group type leak')
    app.request(find.replace(base, other_base), expected=404)
    capture(visit('anonymous-first'), visit('signed-in'), key=other['api_token'])
    capture(event('signed-in', '$identify', **{'$anon_distinct_id': 'anonymous-first'}))
    check(counts() == [1, 1], 'historical IDs did not merge')
    check(counts(other_base) == [2, 1], 'identity change leaked across teams')
    check(s.ch_query("SELECT count() FROM dashhog.events WHERE JSONExtractString(payload,'event')='visit'") == '4',
          'merge rewrote historical events')
    app.service.stop()
    app.service.start()
    app.service.ready(lambda: http(app.port, '/_ready')[0] == 200)
    check(counts() == [1, 1], 'restart lost historical merge')
    print('PASS  pre-identify events resolve to one actor, with tenant isolation and restart durability')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-groups-') as scratch:
        stack = Stack(Path(scratch))
        try:
            verify(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
