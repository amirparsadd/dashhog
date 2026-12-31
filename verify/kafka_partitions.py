"""Private multi-project Kafka check. Use the same scratch PG environment as stack.py."""
import json
import secrets
import signal
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from uuid import uuid4

sys.dont_write_bytecode = True
from stack import App, Stack, check, http, wait_for


def verify(s, binary):
    s.postgres(('alpha',))
    s.clickhouse()
    s.redis()
    s.kafka()
    scripts = Path(s.broker.args[0]).parent
    def expand(partitions):
        subprocess.run([scripts / 'kafka-topics.sh', '--bootstrap-server', s.config['DASHHOG_KAFKA_BROKERS'],
                        '--alter', '--topic', 'events-alpha', '--partitions', str(partitions)],
                       env=s.broker.env, cwd=s.broker.home, check=True, timeout=30)

    expand(3)
    app = App(s, binary, 'alpha')
    app.start()
    project = str(uuid4())
    token = 'phc_' + secrets.token_hex(18)
    s.pg_query(s.databases['alpha'], f"""
        INSERT INTO dashhog.posthog_project(id,organization_id,name)
            SELECT 2,organization_id,'Second' FROM dashhog.posthog_team WHERE id=1;
        INSERT INTO dashhog.posthog_team(id,organization_id,project_id,uuid,name,api_token)
            SELECT 2,organization_id,2,'{project}','Second','{token}' FROM dashhog.posthog_team WHERE id=1
    """)
    expected = []
    def capture(team, key, count=32):
        batch = [{'distinct_id': f'user-{i}', 'event': 'testing', 'uuid': str(uuid4()),
                  '$set': {'plan': 'pro'}} for i in range(count)]
        app.request('/batch/', {'api_key': key, 'batch': batch}, auth='')
        expected.extend((team, e['uuid']) for e in batch)

    def verify_rows():
        rows = s.ch_query("""SELECT team_id, JSONExtractString(payload,'uuid')
                             FROM dashhog.events FORMAT TSV""")
        return sorted(tuple(line.split('\t')) for line in rows.splitlines()) == sorted(expected)

    def generation(team):
        return s.redis_cmd('GET', f'dashhog:v1:{team}:generation')

    capture(app.team, app.token)
    capture(project, token)
    app.worker.start()
    app.worker.ready(verify_rows)
    wait_for('cache generations', lambda: generation(project) and generation(app.team))
    check(s.ch_query('SELECT uniqExact(kafka_partition) FROM dashhog.events') == '3', 'not all partitions delivered')
    app.worker.stop(signal.SIGKILL)
    original = generation(app.team)
    second = generation(project)
    capture(project, token)
    app.worker.start()
    app.worker.ready(verify_rows)
    wait_for('secondary invalidation', lambda: generation(project) != second)
    time.sleep(1)
    check(generation(app.team) == original, 'unrelated project cache changed')
    check(verify_rows(), 'replayed or lost events')
    check(s.ch_query("""SELECT count() FROM (SELECT team_id, JSONExtractString(payload,'distinct_id'),
                       uniqExact(kafka_partition) AS n FROM dashhog.events GROUP BY 1,2 HAVING n != 1)""") == '0',
          'same identity changed partitions')
    print('PASS  three partitions, two projects, 96 exact events, scoped invalidation and restart')
    db = s.databases['alpha']
    profiles = s.pg_query(db, """
        SELECT team_id, count(*), count(*) FILTER (WHERE properties->>'plan'='pro')
        FROM dashhog.posthog_person GROUP BY team_id ORDER BY team_id
    """)
    check(profiles == '1|32|32\n2|32|32', 'incorrect per-team person writes')
    check(s.pg_query(db, 'SELECT count(*) FROM dashhog.person_processed_event') == '96',
          'unexpected person event count')

    def v1(did):
        event_id = str(uuid4())
        now = datetime.now().astimezone().isoformat()
        event = {'distinct_id': did, 'uuid': event_id, 'timestamp': now, 'event': 'v1',
                 'properties': {'$set': {'source': 'v1'}}}
        status, body = http(app.port, '/i/v1/analytics/events',
                            json.dumps({'created_at': now, 'batch': [event, event]}),
                            {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json',
                             'User-Agent': 'test/1', 'PostHog-Sdk-Info': 'test/1',
                             'PostHog-Attempt': '1', 'PostHog-Request-Id': str(uuid4()),
                             'PostHog-Request-Timestamp': now})
        check(status == 200 and json.loads(body)['results'][event_id] ==
              {'result': 'ok', 'duplicates_dropped': 1}, 'unexpected v1 result')
        return event_id

    # A worker must never reinterpret queued data using a token's new owner.
    app.worker.stop()
    skipped = v1('before-rotation')
    third = str(uuid4())
    s.pg_query(db, f"""
        UPDATE dashhog.posthog_team SET api_token='phc_{secrets.token_hex(18)}' WHERE id=2;
        INSERT INTO dashhog.posthog_project(id,organization_id,name)
            SELECT 3,organization_id,'Third' FROM dashhog.posthog_team WHERE id=1;
        INSERT INTO dashhog.posthog_team(id,organization_id,project_id,uuid,name,api_token)
            SELECT 3,organization_id,3,'{third}','Third','{token}' FROM dashhog.posthog_team WHERE id=1
    """)
    expected.append((third, v1('after-rotation')))
    app.worker.start()
    app.worker.ready(verify_rows)
    wait_for('skip checkpoint', lambda: s.ch_query('SELECT count() FROM dashhog.kafka_skips') == '1')
    check(s.pg_query(db, f"SELECT count(*) FROM dashhog.person_processed_event WHERE event_uuid='{skipped}'") == '0',
          'stale token updated a person')
    check(s.pg_query(db, "SELECT count(*) FROM dashhog.posthog_person WHERE team_id=3 AND properties->>'source'='v1'") == '1',
          'new owner did not receive v1 profile')
    app.worker.stop(signal.SIGKILL)
    expected.append((third, v1('after-rotation')))
    app.worker.start()
    app.worker.ready(verify_rows)
    check(s.ch_query('SELECT count() FROM dashhog.kafka_skips') == '1', 'skipped record replayed')
    check(s.pg_query(db, 'SELECT count(*) FROM dashhog.person_processed_event') == '98',
          'person event ledger differs from ClickHouse')
    print('PASS  person profiles, v1 duplicate handling and durable token reassignment isolation')

    # Add a partition to a running worker, after draining the old layout.
    expand(4)
    capture(third, token, 96)
    app.worker.ready(verify_rows)
    check(s.ch_query('SELECT uniqExact(kafka_partition) FROM dashhog.events') == '4',
          'worker did not discover the new partition')
    print('PASS  live partition discovery')

    # A PostgreSQL failure must not commit offsets or change the Redis generation.
    app.worker.stop()
    before = generation(third)
    original = generation(app.team)
    s.pg_query(db, """ALTER TABLE dashhog.person_processed_event ADD CONSTRAINT block_third
                     CHECK (team_id <> 3) NOT VALID""")
    events = [
        {'event': 'visit', 'uuid': str(uuid4()), 'distinct_id': 'same-person',
         'properties': {'$set': {'plan': 'nested', 'kept': 1}, 'utm_source': 'search'},
         '$set': {'plan': 'paid', 'old': True}, '$set_once': {'first': 'visit'}},
        {'event': 'return', 'uuid': str(uuid4()), 'distinct_id': 'same-person',
         'properties': {'utm_source': 'email'}, '$set_once': {'first': 'return'}, '$unset': ['old']},
    ]
    app.request('/batch/', {'api_key': token, 'batch': events}, auth='')
    app.worker.start()
    wait_for('failed worker', lambda: app.worker.proc.poll() is not None)
    check(app.worker.proc.returncode != 0, 'worker ignored a failed person write')
    app.worker.stop()
    check(verify_rows() and generation(third) == before, 'failed batch changed analytics state')
    s.pg_query(db, 'ALTER TABLE dashhog.person_processed_event DROP CONSTRAINT block_third')
    expected.extend((third, event['uuid']) for event in events)
    app.worker.start()
    app.worker.ready(verify_rows)
    wait_for('retried batch cache invalidation', lambda: generation(third) != before)
    check(generation(app.team) == original, 'worker invalidated an unrelated cache')
    app.worker.stop()
    print('PASS  failed profile transaction leaves batch pending for worker retry')

    # Send identical event UUIDs through direct ingestion under a different team.
    app.service.stop()
    for setting in ('DASHHOG_KAFKA_BROKERS', 'DASHHOG_KAFKA_TOPIC'):
        app.service.env.pop(setting)
    app.service.start()
    app.service.ready(lambda: http(app.port, '/_ready')[0] == 200)
    before = generation(third)
    app.request('/capture/', [dict(events[0], token=token), dict(events[1], token=app.token)], 401, auth='')
    app.request('/capture/', [events[0], dict(events[1], token=app.token)], auth='')
    expected.extend((app.team, event['uuid']) for event in events)
    check(verify_rows(), 'direct array routing changed the wrong team or lost an event')
    check(generation(app.team) != original and generation(third) == before, 'direct invalidation not scoped')
    profiles = s.pg_query(db, """
        SELECT p.team_id, p.properties->>'plan', p.properties->>'kept', p.properties->>'first',
               p.properties ? 'old', p.properties->>'utm_source', p.properties->>'$initial_utm_source'
        FROM dashhog.posthog_person p JOIN dashhog.posthog_persondistinctid d
            ON (d.team_id,d.person_id) = (p.team_id,p.id)
        WHERE d.distinct_id='same-person' ORDER BY p.team_id
    """)
    check(profiles.splitlines() == [f'{t}|paid|1|visit|f|email|search' for t in (1, 3)],
          'person updates differ across direct and queued delivery')
    values = s.ch_query("""SELECT payload FROM dashhog.events
                           WHERE JSONExtractString(payload, 'distinct_id')='same-person' FORMAT JSONEachRow""")
    for line in values.splitlines():
        event = json.loads(json.loads(line)['payload'])
        props = event['properties']
        if event['event'] == 'visit':
            check(props['$set']['plan'] == 'paid' and props['$set_once']['first'] == 'visit',
                  'normalized person fields missing on the event')
        else:
            check(props['$unset'] == ['old'], 'normalized unset missing on the event')
    print('PASS  direct and Kafka person updates, array token selection, UUID and cache isolation')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-kafka-') as scratch:
        stack = Stack(Path(scratch))
        try:
            verify(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
