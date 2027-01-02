"""HTTP regressions for data_modeling_jobs from
products/data_warehouse/backend/tests/api/test_datamodelingjob.py at
verify/posthog.rev (91bf421c3992a75773e7b2a5194978f76b57fa22).

Upstream is a ReadOnlyModelViewSet (no create/update/delete), so job
rows — written by the execution engine upstream — are seeded directly
in PostgreSQL here, mirroring the upstream setUp fixtures.
"""
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
import tempfile
from uuid import uuid4

sys.dont_write_bytecode = True
from stack import App, Stack, check


def run(stack, binary):
    stack.postgres(('alpha',))
    stack.clickhouse()
    app = App(stack, binary, 'alpha')
    app.start()
    db = stack.databases['alpha']

    def send(method, path, data=None, status=200, auth=None):
        client = HTTPConnection('127.0.0.1', app.port, timeout=10)
        try:
            client.request(method, path, json.dumps(data) if data is not None else None, {
                'Authorization': 'Bearer ' + (auth if auth is not None else app.admin),
                'Content-Type': 'application/json'})
            response = client.getresponse()
            body = response.read()
            check(response.status == status, f'{method} {path}: {response.status}, expected {status} body={body!r}')
            return json.loads(body) if body else None
        finally:
            client.close()

    def q(sql):
        return stack.pg_query(db, sql)

    team_id = q("SELECT id FROM dashhog.posthog_team ORDER BY id LIMIT 1")
    user_id = q("SELECT id FROM dashhog.posthog_user ORDER BY id LIMIT 1")
    q("INSERT INTO dashhog.posthog_team(uuid,organization_id,project_id,name,api_token) "
      "SELECT gen_random_uuid(),organization_id,project_id,'other-team-dm','tok-'||gen_random_uuid() "
      "FROM dashhog.posthog_team ORDER BY id LIMIT 1")
    other_team_id = q("SELECT id FROM dashhog.posthog_team WHERE name='other-team-dm'")

    sq1, sq2, sq3 = str(uuid4()), str(uuid4()), str(uuid4())
    jobs = {}

    def job(key, team, sq, name, deleted, status, rows, error, created, last_run,
            engine='clickhouse', workflow=None, parent=None, manual=None,
            read_bytes=None, read_rows=None, cpu=None, qcount=None, usage=None, run_mode=None):
        jid = str(uuid4())
        jobs[key] = jid
        def lit(v):
            return 'NULL' if v is None else "'" + str(v).replace("'", "''") + "'"
        def num(v):
            return 'NULL' if v is None else str(v)
        q(f"INSERT INTO dashhog.posthog_datamodelingjob"
          f"(id,team_id,saved_query_id,saved_query_name,saved_query_deleted,status,engine,run_mode,"
          f"rows_materialized,error,workflow_id,parent_workflow_id,manually_triggered_by_id,"
          f"created_at,updated_at,last_run_at,read_bytes,read_rows,cpu_microseconds,query_count,usage_updated_at) VALUES "
          f"('{jid}',{team},{lit(sq)},{lit(name)},{'NULL' if deleted is None else str(deleted).lower()},"
          f"'{status}','{engine}',{lit(run_mode)},{rows},{lit(error)},{lit(workflow)},{lit(parent)},"
          f"{num(manual)},'{created}','{created}','{last_run}',{num(read_bytes)},{num(read_rows)},"
          f"{num(cpu)},{num(qcount)},{lit(usage)})")
        return jid

    # Mirrors TestDataModelingJob.setUp (test_datamodelingjob.py:18-55).
    job1 = job('job1', team_id, sq1, 'Test saved query', False, 'Completed', 100, None,
               '2026-01-01T00:00:01Z', '2026-01-01T00:00:01Z', workflow='materialize-view-1')
    job2 = job('job2', team_id, sq1, 'Test saved query', False, 'Running', 50, None,
               '2026-01-01T00:00:02Z', '2026-01-01T00:00:02Z', workflow='materialize-view-2')
    job3 = job('job3', team_id, sq1, 'Test saved query', False, 'Failed', 0, 'Something went wrong',
               '2026-01-01T00:00:03Z', '2026-01-01T00:00:03Z', workflow='materialize-view-3')
    other_job = job('other', other_team_id, str(uuid4()), 'Other team saved query', False, 'Completed', 200, None,
                    '2026-01-01T00:00:04Z', '2026-01-01T00:00:04Z')
    # test_excludes_managed_warehouse_jobs / test_all_engines_...
    job('managed', team_id, sq1, 'Test saved query', False, 'Completed', 7, None,
        '2026-01-01T00:00:05Z', '2026-01-01T00:00:05Z', engine='managed_warehouse',
        read_bytes=1024, read_rows=20, cpu=300, qcount=4, usage='2026-01-01T00:00:06Z')
    # test_unrestricted_list_hides_runs_of_a_hard_deleted_model_...
    job('orphan', team_id, None, None, None, 'Completed', 1, None,
        '2026-01-01T00:00:06Z', '2026-01-01T00:00:06Z')
    # test_list_reports_whether_a_run_was_scheduled_or_manual
    sched = job('sched', team_id, sq2, 'Triggered saved query', False, 'Completed', 3, None,
                '2026-01-01T00:00:07Z', '2026-01-01T00:00:07Z',
                parent='execute-dag-0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b:3600-2026-01-05T10:00:00Z')
    manual = job('manual', team_id, sq2, 'Triggered saved query', False, 'Completed', 4, None,
                 '2026-01-01T00:00:08Z', '2026-01-01T00:00:08Z', manual=user_id)
    # test_filters_by_saved_query_ids included/excluded + test_retrieve other query
    inc_job = job('inc', team_id, sq3, 'Included query', False, 'Completed', 5, None,
                  '2026-01-01T00:00:09Z', '2026-01-01T00:00:09Z')
    job('exc', team_id, str(uuid4()), 'Excluded query', False, 'Completed', 6, None,
        '2026-01-01T00:00:10Z', '2026-01-01T00:00:10Z')
    # test_job_keeps_name_for_an_endpoint_or_soft_deleted_model
    job('deleted_sq', team_id, str(uuid4()), 'Soft deleted query', True, 'Completed', 9, None,
        '2026-01-01T00:00:11Z', '2026-01-01T00:00:11Z')
    # test_recent_reports_a_skip_over_the_older_success
    sq_recent = str(uuid4())
    job('recent_old', team_id, sq_recent, 'Blocked saved query', False, 'Completed', 11, None,
        '2026-01-01T00:00:12Z', '2026-01-01T00:00:12Z', workflow='materialize-view-abc')
    skipped = job('skipped', team_id, sq_recent, 'Blocked saved query', False, 'Skipped', 0,
                  'Skipped because upstream view orders_daily is failing.',
                  '2026-01-01T00:00:13Z', '2026-01-01T00:00:13Z',
                  workflow='execute-dag-abc:900-2026-08-07T10:17:00Z')
    # test_filters_by_finished_date_range fixtures have distinct last_run_at;
    # job1..3 above use 00:00:01..03 — move them to the upstream dates.
    q("UPDATE dashhog.posthog_datamodelingjob SET last_run_at='2026-10-10T00:00:00Z' WHERE id='" + job1 + "'")
    q("UPDATE dashhog.posthog_datamodelingjob SET last_run_at='2026-10-11T00:00:00Z' WHERE id='" + job2 + "'")
    q("UPDATE dashhog.posthog_datamodelingjob SET last_run_at='2026-10-12T00:00:00Z' WHERE id='" + job3 + "'")

    base = '/api/projects/1/data_modeling_jobs/'
    app.request(base, auth='', expected=401)

    # test_list_data_modeling_jobs (adapted: extra seeded queries are
    # filtered by saved_query_id=sq1, as upstream has only sq1 jobs and
    # the orphan/managed rows it hides).
    listing = send('GET', f'{base}?saved_query_id={sq1}')
    check(listing['count'] == 3, f'count sq1 (orphan+managed hidden): {listing}')
    results = listing['results']
    ids = [j['id'] for j in results]
    check(ids[:3] == [job3, job2, job1], f'order -created_at: {ids}')
    first = results[0]
    check(first['status'] == 'Failed' and first['saved_query_id'] == sq1
          and first['saved_query_name'] == 'Test saved query'
          and first['saved_query_deleted'] is False
          and first['rows_materialized'] == 0 and first['error'] == 'Something went wrong'
          and first['updated_at'], f'first job fields: {first}')
    check('trigger' in first and first['trigger'] is None, f'trigger null: {first}')
    check(listing['count_is_capped'] is False, f'count_is_capped: {listing}')

    # Default list hides the managed-warehouse and orphan jobs (count
    # excludes them) and the other team's job.
    everything = send('GET', base + '?limit=100')
    all_ids = {j['id'] for j in everything['results']}
    check(jobs['managed'] not in all_ids and jobs['orphan'] not in all_ids
          and other_job not in all_ids, f'hidden rows leaked: {all_ids}')
    check(everything['count'] == len(all_ids), f'count matches visible rows: {everything["count"]} vs {all_ids}')

    # test_retrieve_data_modeling_job + test_cannot_access_other_teams_jobs
    detail = send('GET', f"{base}{job1}/")
    check(detail['id'] == job1 and detail['status'] == 'Completed'
          and detail['rows_materialized'] == 100, f'detail: {detail}')
    send('GET', f"{base}{other_job}/", status=404)
    gone = send('GET', f"{base}{other_job}/", status=404)
    check(gone == {'detail': 'Not found.'}, f'404 shape: {gone}')
    send('GET', f"{base}{jobs['managed']}/", status=404)  # engine gate applies to detail
    managed_detail = send('GET', f"{base}{jobs['managed']}/?all_engines=true")
    check(managed_detail['engine'] == 'managed_warehouse' and managed_detail['read_bytes'] == 1024
          and managed_detail['read_rows'] == 20 and managed_detail['cpu_microseconds'] == 300
          and managed_detail['query_count'] == 4 and managed_detail['usage_updated_at'],
          f'managed detail: {managed_detail}')
    send('GET', base + 'not-a-uuid/', status=404)

    # test_list_reports_whether_a_run_was_scheduled_or_manual
    trig = send('GET', f'{base}?saved_query_id={sq2}')
    triggers = {j['id']: j['trigger'] for j in trig['results']}
    check(triggers == {sched: 'scheduled', manual: 'manual'}, f'triggers: {triggers}')

    # test_filters_by_status / saved_query_id / saved_query_ids
    failed = send('GET', base + '?status=Failed')
    check([j['id'] for j in failed['results']] == [job3], f'status filter: {failed}')
    by_ids = send('GET', f'{base}?saved_query_ids={sq1},{sq3}')
    by_ids_set = {j['id'] for j in by_ids['results']}
    check({job1, job2, job3, inc_job} <= by_ids_set and jobs['exc'] not in by_ids_set,
          f'saved_query_ids filter: {by_ids_set}')
    one = send('GET', f'{base}?saved_query_id={sq3}')
    check([j['id'] for j in one['results']] == [inc_job], f'saved_query_id filter: {one}')

    # test_filters_by_finished_date_range
    ranged = send('GET', base + '?after=2026-10-11T00:00:00Z&before=2026-10-12T00:00:00Z')
    check([j['id'] for j in ranged['results']] == [job2], f'after/before: {ranged}')
    send('GET', base + '?after=banana', status=400)
    send('GET', base + '?all_engines=banana', status=400)

    # test_excludes_managed_warehouse_jobs / all_engines + engine filter
    default_list = send('GET', base + '?limit=100')
    check(jobs['managed'] not in {j['id'] for j in default_list['results']}, 'managed excluded by default')
    all_eng = send('GET', base + '?all_engines=true&limit=100')
    check(jobs['managed'] in {j['id'] for j in all_eng['results']}, 'managed included with all_engines')
    managed_only = send('GET', base + '?all_engines=true&engine=managed_warehouse')
    check([j['id'] for j in managed_only['results']] == [jobs['managed']], f'engine filter: {managed_only}')

    # test_job_keeps_name_for_an_endpoint_or_soft_deleted_model
    deleted_detail = send('GET', f"{base}{jobs['deleted_sq']}/")
    check(deleted_detail['saved_query_name'] == 'Soft deleted query'
          and deleted_detail['saved_query_deleted'] is True, f'deleted sq: {deleted_detail}')

    # Pagination: default limit 10 / max 100 / capped count behaviour
    # (test_pagination_honors_offset_and_returns_count).
    sq_paged = str(uuid4())
    for i in range(12):
        job(f'paged{i}', team_id, sq_paged, 'Paged saved query', False, 'Completed', i, None,
            f'2026-01-01T00:01:{i:02d}Z', f'2026-01-01T00:01:{i:02d}Z')
    page1 = send('GET', f'{base}?saved_query_id={sq_paged}&limit=10&offset=0')
    check(page1['count'] == 12 and page1['count_is_capped'] is False and len(page1['results']) == 10
          and page1['next'], f'page1: count={page1["count"]} next={page1["next"]}')
    page2 = send('GET', f'{base}?saved_query_id={sq_paged}&limit=10&offset=10')
    check(page2['count'] == 12 and len(page2['results']) == 2 and page2['next'] is None
          and page2['previous'], f'page2: count={page2["count"]} prev={page2["previous"]}')
    check(not ({j['id'] for j in page1['results']} & {j['id'] for j in page2['results']}), 'pages disjoint')
    default_page = send('GET', f'{base}?saved_query_id={sq_paged}')
    check(len(default_page['results']) == 10, f'default limit 10: {len(default_page["results"])}')
    big_page = send('GET', f'{base}?saved_query_id={sq_paged}&limit=500')
    check(len(big_page['results']) == 12, f'limit capped at 100 (12 rows): {len(big_page["results"])}')
    asc = send('GET', f'{base}?saved_query_id={sq_paged}&ordering=created_at&limit=3')
    check([j['id'] for j in asc['results']] == [jobs['paged0'], jobs['paged1'], jobs['paged2']],
          f'ordering=created_at: {asc["results"][:1]}')

    # test_recent_reports_a_skip_over_the_older_success
    recent = send('GET', base + 'recent/')
    check(isinstance(recent, list), f'recent is a bare list: {recent}')
    for_query = [j for j in recent if j['saved_query_id'] == sq_recent]
    check([j['id'] for j in for_query] == [skipped], f'recent skip wins: {for_query}')
    check(all(j['status'] != 'Running' for j in recent), 'recent excludes running')
    check(not any(j['id'] == other_job for j in recent), 'recent team-scoped')

    # running action: Running + workflow_id startswith materialize.
    running = send('GET', base + 'running/')
    check(isinstance(running, list) and [j['id'] for j in running] == [job2], f'running: {running}')

    # Read-only viewset: writes are 405, never 503.
    send('POST', base, {'status': 'Completed'}, status=405)
    send('PATCH', f'{base}{job1}/', {'status': 'Failed'}, status=405)
    send('PUT', f'{base}{job1}/', {'status': 'Failed'}, status=405)
    send('DELETE', f'{base}{job1}/', status=405)
    send('POST', base + 'running/', {}, status=405)
    send('GET', base + 'running/extra/', status=404)
    # environments twin + trailing-slash-less detail
    send('GET', f'/api/environments/1/data_modeling_jobs/{job1}', status=200)
    print('PASS  data_modeling parity-v1 (list/detail/filters/pagination/running/recent/actions)')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='dashhog-data_modeling-') as tmp:
        stack = Stack(Path(tmp))
        try:
            run(stack, Path(sys.argv[1]).resolve(strict=True))
        finally:
            stack.close()
