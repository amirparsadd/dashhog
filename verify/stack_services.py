"""Private, restartable loopback processes for stack.py. Never use live service URLs."""

import os
import secrets
import shutil
import signal
import socket
import subprocess
import time
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
HOST = '127.0.0.1'
ENV = {k: v for k, v in os.environ.items() if not k.startswith(('DASHHOG_', 'PG', 'REDIS_', 'KAFKA_'))}


def binary(name, local, override):
    paths = [os.environ[override]] if override in os.environ else [*ROOT.glob(local), name]
    for path in paths:
        found = shutil.which(str(path))
        if found:
            return Path(found).absolute()
    raise SystemExit(f'Missing {name}. Set {override} to its executable.')


def port():
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        return sock.getsockname()[1]


def http(number, path, body=None, headers=None, timeout=10):
    conn = HTTPConnection(HOST, number, timeout=timeout)
    try:
        conn.request('GET' if body is None else 'POST', path, body, headers or {})
        response = conn.getresponse()
        return response.status, response.read().decode()
    finally:
        conn.close()


def wait_for(description, check, timeout=15):
    deadline = time.monotonic() + timeout
    while True:
        try:
            if check():
                return
        except (ConnectionError, TimeoutError):
            pass
        if time.monotonic() >= deadline:
            raise TimeoutError(description)
        time.sleep(0.15)


class Service:
    def __init__(self, stack, name, args, env=None):
        self.home = stack.home / name
        self.home.mkdir()
        self.log = self.home / 'service.log'
        self.args = args
        self.env = {**ENV, **(env or {})}
        self.proc = None
        stack.services.append(self)

    def start(self):
        if self.proc is not None:
            raise RuntimeError(f'{self.home.name} already started')
        if shutil.disk_usage(self.home).free < 13 * 1024**3:
            raise RuntimeError('Insufficient disk space for a 12 GiB reserve')
        with self.log.open('ab') as log:
            self.proc = subprocess.Popen(self.args, cwd=self.home, env=self.env, stdout=log,
                                         stderr=subprocess.STDOUT, start_new_session=True)

    def ready(self, check, timeout=15):
        def probe():
            if self.proc.poll() is not None:
                raise RuntimeError(f'{self.home.name} exited with {self.proc.returncode}')
            return check()
        wait_for(f'{self.home.name} did not become ready', probe, timeout)

    def stop(self, sig=signal.SIGTERM):
        if self.proc is None:
            return
        if self.proc.poll() is None:
            os.killpg(self.proc.pid, sig)
            try:
                self.proc.wait(timeout=12)
            except subprocess.TimeoutExpired:
                os.killpg(self.proc.pid, signal.SIGKILL)
                self.proc.wait()
        self.proc = None


class Stack:
    def __init__(self, home):
        self.services = []
        self.home = home
        self.password = secrets.token_hex(20)
        self.config = {}

        self.databases = {}

    def postgres(self, labels=('alpha', 'beta')):
        # The operator supplies a scratch cluster. Only change databases created here.
        user, password, number = (os.environ[k] for k in ('PGUSER', 'PGPASSWORD', 'PGPORT'))
        host = os.environ.get('PGHOST', HOST)
        if host != HOST and not Path(host).is_absolute():
            raise SystemExit('PGHOST must be 127.0.0.1 or a local Unix socket directory')
        psql = binary('psql', 'build/pg-src/runtime/bin/psql', 'PSQL')
        self.psql = [psql, '-XAtw', '-h', host, '-p', str(int(number)), '-U', user, '-v', 'ON_ERROR_STOP=1']
        self.pg_url = f"postgres://{quote(user, safe='')}:{quote(password, safe='')}@{HOST}:{int(number)}"
        for label in labels:
            name = 'stack_' + secrets.token_hex(10)
            self.pg_query('postgres', 'CREATE DATABASE ' + name)
            self.databases[label] = name

    def pg_query(self, db, sql):
        result = subprocess.run([*self.psql, '-d', db, '-c', sql], env={**ENV, 'PGPASSWORD': os.environ['PGPASSWORD']},
                                capture_output=True, text=True, timeout=10)
        if result.returncode:
            raise RuntimeError(result.stderr)
        return result.stdout.strip()

    def clickhouse(self):
        ch = binary('clickhouse', 'build/native-ch/clickhouse', 'CLICKHOUSE')
        self.ch_port = port()
        self.ch = Service(self, 'ch', [ch, 'server', '--config-file=config.xml'], {'CLICKHOUSE_WATCHDOG_ENABLE': '0'})
        (self.ch.home / 'config.xml').write_text(f"""<clickhouse>
<logger><level>warning</level><console>true</console></logger>
<listen_host>{HOST}</listen_host><http_port>{self.ch_port}</http_port>
<path>./data/</path><tmp_path>./data/tmp/</tmp_path>
<users><default><password>{self.password}</password><networks><ip>{HOST}</ip></networks>
<profile>default</profile><quota>default</quota></default></users>
<profiles><default><max_threads>2</max_threads></default></profiles>
<quotas><default/></quotas>
<mark_cache_size>16777216</mark_cache_size><uncompressed_cache_size>8388608</uncompressed_cache_size>
<!-- Allow for Linux RSS accounting after ClickHouse samples its resident set during broker startup. -->
<max_server_memory_usage>2147483648</max_server_memory_usage>
</clickhouse>""")
        self.ch.start()
        self.ch.ready(lambda: http(self.ch_port, '/ping')[0] == 200)
        self.ch_query('CREATE DATABASE dashhog')
        self.config.update(DASHHOG_CLICKHOUSE_HOST=HOST, DASHHOG_CLICKHOUSE_PORT=str(self.ch_port),
                           DASHHOG_CLICKHOUSE_USER='default', DASHHOG_CLICKHOUSE_PASSWORD=self.password,
                           DASHHOG_CLICKHOUSE_DATABASE='dashhog')

    def ch_query(self, sql):
        status, body = http(self.ch_port, '/', sql, {'X-ClickHouse-User': 'default', 'X-ClickHouse-Key': self.password})
        if status != 200:
            raise RuntimeError(body)
        return body.strip()

    def redis(self):
        redis = binary('redis-server', 'build/redis-check/redis-*/src/redis-server', 'REDIS_SERVER')
        number = str(port())
        self.cache = Service(self, 'redis', [redis, '--bind', HOST, '--port', number, '--save', '',
                                             '--appendonly', 'no', '--maxmemory', '16mb', '--requirepass', self.password])
        self.cli = [redis.with_name('redis-cli'), '-h', HOST, '-p', number, '--raw']
        self.cache.start()
        self.cache.ready(lambda: self.redis_cmd('PING') == 'PONG')
        self.config['DASHHOG_REDIS_URL'] = f'redis://:{self.password}@{HOST}:{number}/0'

    def redis_cmd(self, *args):
        return subprocess.run([*self.cli, *args], env={**ENV, 'REDISCLI_AUTH': self.password},
                              text=True, capture_output=True, timeout=3).stdout.strip()

    def kafka(self):
        scripts = binary('kafka-server-start.sh', 'build/kafka/**/bin/kafka-server-start.sh',
                         'KAFKA_SERVER_START').parent
        self.broker_port = port()
        controller = port()
        broker = f'{HOST}:{self.broker_port}'
        self.broker = Service(self, 'kafka', [scripts / 'kafka-server-start.sh', 'server.properties'], {
            'KAFKA_HEAP_OPTS': '-Xms64m -Xmx192m -XX:ActiveProcessorCount=2',
            'LOG_DIR': str(self.home / 'kafka' / 'logs'),
        })
        home = self.broker.home
        (home / 'server.properties').write_text(f"""process.roles=broker,controller
node.id=1
controller.quorum.voters=1@{HOST}:{controller}
controller.listener.names=CONTROLLER
listeners=PLAINTEXT://{broker},CONTROLLER://{HOST}:{controller}
advertised.listeners=PLAINTEXT://{broker}
listener.security.protocol.map=CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT
inter.broker.listener.name=PLAINTEXT
log.dirs={home}/data
log.segment.bytes=8388608
log.cleaner.dedupe.buffer.size=16777216
num.partitions=1
offsets.topic.num.partitions=1
offsets.topic.replication.factor=1
transaction.state.log.replication.factor=1
transaction.state.log.min.isr=1
auto.create.topics.enable=false
group.initial.rebalance.delay.ms=0
""")
        def tool(name, *args):
            subprocess.run([scripts / name, *args], cwd=home, env=self.broker.env,
                           check=True, timeout=30, stdout=subprocess.DEVNULL)

        # A URL-safe Kafka cluster ID may start with '-' and look like another option.
        tool('kafka-storage.sh', 'format', '--cluster-id=' + secrets.token_urlsafe(16), '-c', 'server.properties')
        self.start_broker()
        for label in self.databases:
            tool('kafka-topics.sh', '--bootstrap-server', broker, '--create', '--topic', 'events-' + label,
                 '--partitions', '1', '--replication-factor', '1')
        self.config['DASHHOG_KAFKA_BROKERS'] = broker

    def start_broker(self):
        def listening():
            with socket.create_connection((HOST, self.broker_port), timeout=1):
                return True
        self.broker.start()
        self.broker.ready(listening, timeout=30)

    def close(self):
        for service in reversed(self.services):
            service.stop()
        for name in self.databases.values():
            self.pg_query('postgres', 'DROP DATABASE ' + name)
