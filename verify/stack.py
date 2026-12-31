"""Run real backend checks. See stack.md for dependencies and profile selection."""

import argparse
import json
import secrets
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID, uuid4

sys.dont_write_bytecode = True
from stack_services import ENV, HOST, ROOT, Service, Stack, binary, http, port, wait_for

ME = '/api/users/@me/'
QUERY = '/api/projects/1/query/'
EVENTS = {'query': {'kind': 'EventsQuery', 'after': 'all', 'select': ['uuid', 'distinct_id']}}


def check(condition, message):
    if not condition:
        raise AssertionError(message)


class App:
    def __init__(self, stack, executable, db):
        self.stack = stack
        self.db = db
        self.port = port()
        self.token = 'phc_' + secrets.token_hex(18)
        self.admin = secrets.token_hex(32)
        self.events = []
        self.team = None
        url = f'{stack.pg_url}/{stack.databases[db]}'
        env = dict(stack.config, DASHHOG_POSTGRES_URL=url, DASHHOG_TOKEN=self.token,
                   DASHHOG_ADMIN_TOKEN=self.admin, DASHHOG_BIND=HOST, DASHHOG_PORT=str(self.port))
        self.worker = None
        if 'DASHHOG_KAFKA_BROKERS' in env:
            env['DASHHOG_KAFKA_TOPIC'] = 'events-' + db
            self.worker = Service(stack, db + '-worker', [executable, 'start'], dict(env, DASHHOG_KAFKA_WORKER='1'))
        self.service = Service(stack, db, [executable, 'start'], env)

    def check_credentials(self):
        env = self.service.env.copy()
        url = env['DASHHOG_POSTGRES_URL']
        parsed = urlsplit(url)
        bad_url = parsed._replace(netloc=f'{parsed.username}:wrong@{HOST}:{parsed.port}').geturl()
        for setting, value in [('DASHHOG_POSTGRES_URL', ''), ('DASHHOG_POSTGRES_URL', bad_url),
                               ('DASHHOG_CLICKHOUSE_PASSWORD', 'wrong')]:
            result = subprocess.run(self.service.args, env={**env, setting: value}, cwd=self.service.home,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
            check(result.returncode > 0, f'Expected startup rejection for invalid {setting}')
        print('PASS  Missing PostgreSQL URL and invalid PostgreSQL or ClickHouse credentials rejected')

    def start(self):
        self.service.start()
        self.service.ready(lambda: http(self.port, '/_ready', timeout=2)[0] == 200)
        me = self.request(ME)
        identity = tuple(str(UUID(v)) for v in (me['uuid'], me['organization']['id'], me['team']['uuid']))
        if self.team is None:
            self.identity = identity
            self.team = identity[2]
        check(self.identity == identity, 'Workspace identity changed after restart')
        saved = self.stack.pg_query(self.stack.databases[self.db], """
            SELECT u.uuid, t.organization_id, t.uuid FROM dashhog.posthog_team t
            JOIN dashhog.posthog_user u ON (u.current_team_id, u.current_organization_id) = (t.id, t.organization_id)
        """)
        check(saved == '|'.join(identity), 'PostgreSQL and API workspace identities differ')
        check(me['team']['ingested_event'] == bool(self.events), 'Wrong project ingestion state')

    def request(self, path, payload=None, expected=200, auth=None):
        headers = {'Content-Type': 'application/json'}
        if auth is None:
            auth = self.admin
        if auth:
            headers['Authorization'] = 'Bearer ' + auth
        status, body = http(self.port, path, None if payload is None else json.dumps(payload), headers)
        check(status == expected, f'{self.db} {path} expected {expected}, received {status}')
        if expected == 200:
            return json.loads(body)

    def capture(self, expected=200, token=None):
        event = {'api_key': token or self.token, 'event': 'stack', 'uuid': str(uuid4()),
                 'distinct_id': f'{self.db}-{len(self.events)}'}
        result = self.request('/capture/', event, expected, auth='')
        if expected == 200:
            check(result.get('status') == 1, 'Missing capture acknowledgment')
            self.events.append([event['uuid'], event['distinct_id']])

    def stored(self):
        sql = f"""SELECT JSONExtractString(payload, 'uuid'), JSONExtractString(payload, 'distinct_id')
                  FROM dashhog.events WHERE team_id = '{self.team}' ORDER BY 1 FORMAT TSV"""
        return sorted(line.split('\t') for line in self.stack.ch_query(sql).splitlines())

    def verify(self):
        expected = sorted(self.events)
        if self.worker:
            self.worker.ready(lambda: self.stored() == expected)
            # The worker may still be invalidating Redis when the INSERT becomes visible.
            wait_for(f'Query stayed stale for {self.db}',
                     lambda: sorted(self.request(QUERY, EVENTS)['results']) == expected, timeout=5)
        rows = self.stored()
        check(rows == expected, f'ClickHouse rows {rows} differ from {expected}')
        actual = sorted(self.request(QUERY, EVENTS)['results'])
        check(actual == expected, f'{self.db} query returned {actual}, expected {expected}')

    def generation(self):
        generation = self.stack.redis_cmd('GET', f'dashhog:v1:{self.team}:generation')
        return str(UUID(generation))


def kafka_checks(stack, a, b):
    a.capture()
    check(a.stored() == [], 'Capture bypassed the stopped Kafka worker')
    check(a.request(QUERY, EVENTS)['results'] == [], 'Queued event visible before delivery')
    a.service.stop(signal.SIGKILL)
    stack.broker.stop()
    stack.start_broker()
    b.service.ready(lambda: http(b.port, '/_ready')[0] == 200)
    a.worker.start()
    a.worker.ready(lambda: a.stored() == a.events)
    a.start()
    a.verify()
    a.worker.stop()
    stack.broker.stop()
    a.request('/_health')
    a.request('/_ready', expected=503)
    a.capture(503)
    stack.start_broker()
    a.service.ready(lambda: http(a.port, '/_ready')[0] == 200)
    b.worker.start()
    a.worker.start()
    a.capture()
    a.verify()
    print('PASS  Kafka backlog survives broker and API restart, failed produce and worker recovery')


def isolation(a, b):
    check(set(a.identity).isdisjoint(b.identity), 'Separate installations share identity')
    a.request(ME, expected=401, auth='')
    a.request(QUERY, EVENTS, 401, auth=b.admin)
    a.capture(401, token=b.token)
    a.request('/api/projects/2/query/', EVENTS, 404)
    a.request('/batch/', {'api_key': a.token, 'batch': [{'event': 'stack', 'distinct_id': 'bad'}, {}]}, 400, auth='')
    a.verify()
    b.verify()
    a.capture()
    a.verify()
    b.verify()
    b.capture()
    b.verify()
    a.verify()
    print('PASS  Separate PostgreSQL databases, shared ClickHouse, identical queries and rejected credentials')


def cache_checks(stack, a, b):
    before = a.generation()
    other = b.generation()
    key = stack.redis_cmd('KEYS', f'dashhog:v1:{a.team}:query:{before}:*')
    check(0 < int(stack.redis_cmd('PTTL', key)) <= 30000, 'Missing query cache or unexpected TTL')
    a.capture()
    a.verify()
    check(a.generation() != before, 'Successful ingestion failed to invalidate cached query')
    check(b.generation() == other, 'Ingestion invalidated another team')
    b.verify()
    stack.cache.stop()
    a.request('/_ready')
    a.capture()
    a.verify()
    stack.cache.start()
    stack.cache.ready(lambda: stack.redis_cmd('PING') == 'PONG')
    a.verify()
    a.generation()
    print('PASS  Per-team invalidation, Redis outage, uncached writes and cache recovery')


def outage_checks(stack, a):
    database = stack.databases[a.db]
    stack.pg_query('postgres', f'ALTER DATABASE {database} ALLOW_CONNECTIONS false')
    try:
        a.request('/_health')
        a.request('/_ready', expected=503)
        a.request(ME, expected=503)
    finally:
        stack.pg_query('postgres', f'ALTER DATABASE {database} ALLOW_CONNECTIONS true')
    a.request('/_ready')
    a.request(ME)
    print('PASS  PostgreSQL outage and recovery')

    a.verify()
    stack.ch.stop()
    a.request('/_health')
    a.request('/_ready', expected=503)
    a.request(QUERY, {**EVENTS, 'refresh': 'force_blocking'}, 503)
    if 'DASHHOG_REDIS_URL' in stack.config:
        # A warm read during a real database outage proves this is a cache hit.
        check(sorted(a.request(QUERY, EVENTS)['results']) == sorted(a.events), 'Warm read failed')
        a.request(QUERY, EVENTS, 401, auth='')
    if 'DASHHOG_KAFKA_BROKERS' not in stack.config:
        a.capture(503)
    stack.ch.start()
    stack.ch.ready(lambda: http(stack.ch_port, '/ping')[0] == 200)
    a.request('/_ready')
    a.verify()
    print('PASS  ClickHouse outage, forced refresh, recovery and no unacknowledged writes')


def exercise(stack, executable, profile):
    print(f'Running {profile}', flush=True)
    if profile == 'release':
        stack.postgres(('primary', 'stickiness', 'v1', 'smoke'))
        stack.clickhouse()
        urls = {key: f'{stack.pg_url}/{name}' for key, name in stack.databases.items()}
        env = dict(ENV, **stack.config, DASHHOG_POSTGRES_URL=urls['smoke'], DASHHOG_PORT=str(port()))
        subprocess.run(['sh', 'tooling/release/smoke.sh', executable], cwd=ROOT, env=env, check=True)
        env.update(DASHHOG_POSTGRES_URL=urls['primary'], DASHHOG_TEST_STICKINESS_URL=urls['stickiness'],
                   DASHHOG_TEST_V1_URL=urls['v1'])
        subprocess.run(['node', 'verify/restart.mjs', executable], cwd=ROOT, env=env, check=True)
        return
    stack.postgres()
    stack.clickhouse()
    if profile in ('redis', 'scaled'):
        stack.redis()
    if profile in ('kafka', 'scaled'):
        stack.kafka()
    a, b = [App(stack, executable, name) for name in ('alpha', 'beta')]
    if profile == 'base':
        a.check_credentials()
    a.start()
    b.start()
    if a.worker:
        kafka_checks(stack, a, b)
    isolation(a, b)
    if 'DASHHOG_REDIS_URL' in stack.config:
        cache_checks(stack, a, b)
    b.service.stop()
    if a.worker:
        b.worker.stop()
        a.worker.stop()
    a.service.stop(signal.SIGKILL)
    if 'DASHHOG_REDIS_URL' in stack.config:
        stack.cache.stop()
        stack.cache.start()
        stack.cache.ready(lambda: stack.redis_cmd('PING') == 'PONG')
    a.start()
    if a.worker:
        a.worker.start()
        a.capture()
    a.verify()
    print('PASS  Forced DashHog restart preserves identity and exact stored events')
    outage_checks(stack, a)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', choices=('base', 'redis', 'kafka', 'scaled', 'release', 'both'), default='both')
    parser.add_argument('--binary', type=Path, help='Use an already-built DashHog executable')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='dashhog-stack-') as tmp:
        home = Path(tmp)
        if args.binary:
            executable = args.binary.resolve(strict=True)
        else:
            executable = home / 'dashhog'
            compiler = binary('blood', '.reference/toolchain/blood', 'BLOOD')
            subprocess.run([compiler, 'build', '-o', executable], cwd=ROOT / 'analytics', env=ENV, check=True)
        for profile in (('base', 'scaled') if args.profile == 'both' else (args.profile,)):
            stack = Stack(home / profile)
            stack.home.mkdir()
            try:
                exercise(stack, executable, profile)
            except Exception:
                for service in stack.services:
                    if service.log.exists():
                        log = service.log.read_text(errors='replace')
                        tail = log[-1000:]
                        if service is getattr(stack, 'ch', None):
                            # A single ClickHouse backtrace can push the exception out of the tail.
                            errors = [line for line in log.splitlines() if '<Error>' in line]
                            if errors:
                                tail = errors[-1][:500] + '\n' + tail
                        for key, value in service.env.items():
                            if key.startswith('DASHHOG_') and key.endswith(('TOKEN', 'PASSWORD', 'URL')):
                                tail = tail.replace(value, '***')
                        print(service.home.name, tail.replace(stack.password, '***'), file=sys.stderr)
                raise
            finally:
                stack.close()


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    main()
