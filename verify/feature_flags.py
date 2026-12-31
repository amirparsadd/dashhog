"""Run with the same scratch PostgreSQL credentials as stack.py and a compiled binary."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
from stack import App, Stack, check


def run(stack, binary):
    stack.postgres()
    stack.clickhouse()
    app = App(stack, binary, 'alpha')
    app.start()
    # rust/feature-flags/src/flags/test_flag_matching.rs and V1 pinned variant.
    conditions = {'groups': [{'properties': [{'key': 'email', 'value': 'a@b.com', 'type': 'person'}],
                              'rollout_percentage': 100}]}
    variants = {'groups': [{'variant': 'test'}], 'multivariate': {'variants': [
        {'key': 'control', 'rollout_percentage': 100}, {'key': 'test', 'rollout_percentage': 0}]},
        'payloads': {'test': {'count': 5}}}
    for key, filters in [('flag1', conditions), ('variant', variants), ('extra', {'groups': [{}]})]:
        stack.pg_query(stack.databases['alpha'], f"""
            INSERT INTO dashhog.posthog_featureflag (team_id, key, filters)
            VALUES (1, '{key}', '{json.dumps(filters)}'::jsonb)
        """)
    payload = {'token': app.token, 'distinct_id': 'matching_distinct_id', 'person_properties': {'email': 'a@b.com'}}
    app.request('/flags/', {**payload, 'token': 'bad'}, 401, auth='')
    app.request('/flags/', {'token': app.token}, 400, auth='')
    app.request('/flags/', {**payload, 'flag_keys': [0]}, 400, auth='')
    for version in ('', '?v=2&config=true', '?v=4'):
        result = app.request('/flags/' + version, payload, auth='')
        check(not result['errorsWhileComputingFlags'], 'Flag evaluation failed')
        if not version:
            check(result['featureFlags']['flag1'] is True, 'Legacy boolean mismatch')
            check(result['featureFlagPayloads']['variant'] == {'count': 5}, 'Legacy payload mismatch')
        else:
            flag = result['flags']['variant']
            check(flag['reason']['condition_index'] == 0, 'Expected first condition to match')
            check(flag.get('value', flag.get('variant')) == 'test', 'Pinned variant mismatch')
    env = {**os.environ, 'DASHHOG_FLAGS_TEST_HOST': f'http://127.0.0.1:{app.port}', 'DASHHOG_TOKEN': app.token}
    subprocess.run(['node', Path(__file__).with_name('feature-flags.mjs')], env=env, check=True, timeout=30)
    app.service.stop()
    app.start()
    check(app.request('/flags/', payload, auth='')['featureFlags']['flag1'] is True, 'Flags lost on restart')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-flags-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
