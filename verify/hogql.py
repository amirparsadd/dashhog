"""Run verify/hogql.mjs against isolated PG databases sharing one ClickHouse."""
from pathlib import Path
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
from stack import App, Stack, ROOT, QUERY, check


def run(stack, binary):
    stack.postgres(['hogql_a', 'hogql_b'])
    stack.clickhouse()
    a, b = [App(stack, binary, db) for db in ('hogql_a', 'hogql_b')]
    a.start()
    b.start()
    b.capture()
    subprocess.run(['node', '--input-type=module', '-e', """
        import { verifyHogQL } from './verify/hogql.mjs'
        const [port, admin, token] = process.argv.slice(1)
        await verifyHogQL((path,payload) => fetch('http://127.0.0.1:' + port + path, {
            method:'POST', headers:{authorization:'Bearer ' + admin,'content-type':'application/json'},
            body:JSON.stringify(payload)
        }), token)
    """, str(a.port), a.admin, a.token], cwd=ROOT, check=True)
    query = {'kind':'HogQLQuery', 'query':"select count() from events where event='stack' or 1=1"}
    for app, total in ((a,10), (b,1)):
        app.request(QUERY, {'query':query}, auth='', expected=401)
        check(app.request(QUERY, {'query':query})['results'] == [[total]], 'Tenant boundary')
    print('PASS  HogQL tenant filter and authentication')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as temp:
        stack = Stack(Path(temp))
        try:
            run(stack, Path(sys.argv[1]).resolve())
        finally:
            stack.close()
