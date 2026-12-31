"""Compare stored properties with pinned PostHog. Requires Node 24, verify/reference.sh
and the disposable PostgreSQL environment from verify/stack.md.

Run python3 verify/capture_properties.py PATH_TO_DASHHOG from the repository root.
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
from stack import App, Stack, check
from stack_services import ROOT


def source(path):
    """Sparse reference checkouts may have the tree without the TypeScript blobs."""
    pin = (ROOT / 'verify/posthog.rev').read_text().strip()
    git = ['git', '-C', ROOT / '.reference/posthog']
    obj = subprocess.check_output([*git, 'rev-parse', f'{pin}:{path}']).strip()
    blob = subprocess.run([*git, 'cat-file', 'blob', obj], check=False, capture_output=True,
                          env={**os.environ, 'GIT_NO_LAZY_FETCH': '1'}, timeout=30)
    if blob.returncode == 0:
        return blob.stdout.decode()
    url = f'https://raw.githubusercontent.com/PostHog/posthog/{pin}/{path}'
    data = subprocess.check_output(['curl', '-fsSL', '--max-time', '30', '--retry', '2', url])
    check(subprocess.check_output([*git, 'hash-object', '--stdin'], input=data).strip() == obj,
          f'Unexpected upstream blob for {path}')
    return data.decode()


def comparisons(home):
    # Extract the pure functions without loading the Kafka and plugin services.
    event = source('nodejs/src/common/utils/event.ts')
    db = source('nodejs/src/common/utils/db/utils.ts')
    module = home / 'normalization.mts'
    module.write_text('\n'.join([
        source('nodejs/src/common/persons/person-property-utils.ts'),
        db[db.index('const INITIAL_KEY_MAP'):db.index('// Very useful')],
        db[db.index('export function sanitizeString'):db.index('// The pg driver')],
        event[event.index('export function normalizeProcessPerson'):],
        """
        const examples = []
        for (const key of eventToPersonProperties) {
            for (const value of ['mobile', null, 7, false]) {
                const properties = { [key]: value }
                examples.push(
                    { properties },
                    { properties: { ...properties, $is_server: true } },
                    { properties: { ...properties, $process_person_profile: false } },
                    { properties: { ...properties, $set: { [key]: 'nested', old: 1 } },
                      $set: { [key]: 'override' }, $set_once: { name: 'bob' } },
                )
            }
        }
        for (const os of ['Linux', null]) {
            for (const osName of ['iOS', null]) {
                examples.push({ properties: { $os: os, $os_name: osName } })
            }
        }
        console.log(JSON.stringify(examples.map((input, i) => {
            const raw = { event: 'view', distinct_id: 'd-' + i, uuid: crypto.randomUUID(), ...input }
            const processPerson = raw.properties.$process_person_profile !== false
            return [raw, normalizeProcessPerson(normalizeEvent(structuredClone(raw)), processPerson).properties]
        })))
        """,
    ]))
    return json.loads(subprocess.check_output(['node', module], timeout=15))


def verify(stack, binary):
    data = comparisons(stack.home)
    stack.postgres(('alpha',))
    stack.clickhouse()
    app = App(stack, binary, 'alpha')
    app.start()
    for i in range(0, len(data), 80):
        batch = [event for event, _ in data[i:i+80]]
        app.request('/batch/', {'api_key': app.token, 'batch': batch}, auth='')
    rows = stack.ch_query('SELECT payload FROM dashhog.events FORMAT JSONEachRow')
    expected = {event['uuid']: props for event, props in data}
    for line in rows.splitlines():
        event = json.loads(json.loads(line)['payload'])
        props = expected.pop(event['uuid'])
        check(event['properties'] == props, f'Expected {props}, received {event["properties"]}')
    check(data and not expected, 'Missing normalized events')
    print(f'PASS  {len(data)} capture property comparisons with pinned PostHog')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-capture-') as scratch:
        stack = Stack(Path(scratch))
        try:
            verify(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
